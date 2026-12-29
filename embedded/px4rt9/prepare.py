"""Build the nine-task package outside the source tree. Requires Python 3 and PyYAML."""
from bisect import bisect_right
import argparse
import csv
import hashlib
from pathlib import Path
import shutil
import struct
from urllib.parse import quote
from urllib.request import urlopen
import yaml

HERE = Path(__file__).resolve().parent
START, H, CYCLES = 23250000, 150, 106
# Little-endian ULog CSV fields. FNV is only a copy checksum.
FORMATS = {
    'sensor_combined': 'QfffIifffIB',
    'vehicle_local_position': 'QQQdd' + 28*'f' + 13*'B',
    'vehicle_global_position': 'QQddffffffBBBB',
    'position_setpoint_triplet': 'Q' + 3*('Qdd' + 10*'f' + 16*'B'),
    'trajectory_setpoint': 'Q' + 17*'f',
    'vehicle_attitude_setpoint': 'Q' + 11*'f' + 5*'B',
    'actuator_controls_0': 'QQ' + 8*'f',
    'vehicle_rates_setpoint': 'Qffffff',
    'hover_thrust_estimate': 'QQffffffB',
    'home_position': 'QddfffffBBBB',
}
TOPICS = [(0,), (1,2), (3,), (4,), (5,), (6,), (7,), (8,), (9,)]
COLUMNS = 'snsr ekf2 navr fmgr pctl rctl actl hte cmdr'.split()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fnv(data):
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xffffffff
    return h


def pack(fmt, row):
    if len(row) != len(fmt):
        raise ValueError((fmt, len(row)))
    vals = [float(x) if code in 'df' else int(x) % 256 if code == 'B' else int(x)
            for x, code in zip(row, fmt)]
    return struct.pack('<'+fmt, *vals)


def prepare(raw, out, fetch, reads):
    cfg = yaml.safe_load((HERE/'t1.yaml').read_text())
    G = cfg['graph']
    if not reads.is_file():
        raise SystemExit(f"Missing {reads}. Generate the read table with methods/board.py first.")
    if out.exists():
        raise SystemExit(f"{out} already exists. Choose a new board directory.")
    raw.mkdir(parents=True, exist_ok=True, mode=0o700)
    for line in (HERE/'public.sha256').read_text().splitlines():
        pin, name = line.split()
        src = raw/name
        if fetch and not src.exists():
            url = ('https://gitlab.inria.fr/api/v4/projects/56503/repository/files/'
                   + quote(G['scenario']+'/'+name, safe='') + '/raw?ref='+G['data_commit'])
            with urlopen(url, timeout=90) as response:
                blob = response.read(2000000)
            if hashlib.sha256(blob).hexdigest() != pin:
                raise ValueError(name)
            src.write_bytes(blob)
        if not src.is_file():
            raise SystemExit(f"Missing {src}. Supply the pinned inputs or use --fetch.")
        if digest(src) != pin:
            raise ValueError(name)
    info = (raw/'info.txt').read_text()
    if G['code_commit'] not in info:
        raise ValueError('Wrong PX4 version')
    groups, stamps = [], []
    for name, fmt in FORMATS.items():
        with (raw/('ulog_'+name+'_0.csv')).open() as f:
            header, *rows = csv.reader(f)
        if name == 'position_setpoint_triplet':
            valid = header.index('current.valid')
        ts = [int(r[0]) for r in rows]
        if ts != sorted(set(ts)) or ts[0] > START or f'{name} (0, {struct.calcsize("<"+fmt)})' not in info:
            raise ValueError(name)
        groups.append(rows)
        stamps.append(ts)
    if [r[1] for r in groups[1]] != [r[1] for r in groups[2]]:
        raise ValueError('Mismatched EKF sample timestamps')
    stamps[1] = stamps[2] = list(map(max, stamps[1], stamps[2]))
    with (raw/'Execution_times.csv').open() as f:
        costs = list(csv.DictReader(f))
    out.mkdir(parents=True, mode=0o700)
    shutil.copyfile(reads,out/'reads.csv')
    for filename in ('t1.yaml','main.cpp','run.sh','kdb_kernel.hpp'):
        shutil.copyfile(HERE/filename, out/filename)
    with (out/'frames.txt').open('x') as frames, (out/'index.csv').open('x') as idx, (out/'demands.csv').open('x') as demands:
        print(CYCLES, file=frames)
        writer = csv.writer(idx, lineterminator='\n')
        writer.writerow('task job stamp_us other_us sample_us new_rows other_rows bytes fnv first_fnv other_fnv'.split())
        print('task,job,demand_us', file=demands)
        for i, node in enumerate(cfg['nodes']):
            samples = [float(r[COLUMNS[i]]) for r in costs if r[COLUMNS[i]].strip()]
            if not samples or not all(x.is_integer() and 0 <= x < 10000 for x in samples):
                raise ValueError(COLUMNS[i])
            period = node['period']
            topics = TOPICS[i]
            for j in range(CYCLES*H//period):
                when = START+j*period*1000
                parts, new, rows = [], [0,0], []
                for k, topic in enumerate(topics):
                    n = bisect_right(stamps[topic], when)
                    new[k] = n-bisect_right(stamps[topic], when-period*1000)
                    row = groups[topic][n-1]
                    if not n or (topic == 3 and row[valid]!='1'):
                        raise ValueError((topic,j))
                    parts.append(pack(list(FORMATS.values())[topic],row))
                    rows.append(row)
                payload = b''.join(parts)
                if len(payload)!=node['payload']:
                    raise ValueError(node['name'])
                # A hover-thrust sample is eligible only when its recorded flag is set.
                # Earlier (unscored) jobs can run, but must not publish invalid samples.
                if i == 7 and int(rows[0][-1]) == 0:
                    new[0] = -1
                writer.writerow([i,j,rows[0][0],rows[1][0] if len(rows)>1 else 0,
                                 rows[0][1] if i==1 else 0,*new,len(payload),fnv(payload),
                                 fnv(parts[0]),fnv(parts[1]) if len(parts)>1 else 0])
                print(i, j, new[0], payload.hex(), file=frames)
                print(f'{i},{j},{int(samples[j%len(samples)])}', file=demands)
    with (out/'inputs.sha256').open('x') as f:
        for path in sorted(out.iterdir()):
            if path.name != 'inputs.sha256':
                print(digest(path), ' '+path.name, file=f)


if __name__ == '__main__':
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument('raw', type=Path)
    arg.add_argument('out', type=Path)
    arg.add_argument('--fetch', action='store_true')
    arg.add_argument('--reads', type=Path, required=True, help='read table produced by methods/board.py or methods/compare.py')
    a = arg.parse_args()
    prepare(a.raw, a.out, a.fetch, a.reads)
    print("Prepared", a.out)
