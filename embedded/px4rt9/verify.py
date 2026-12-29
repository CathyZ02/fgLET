"""Verify 36 nine-task traces against an independent, unbounded history.
Only score 90 disjoint hyperperiods and use all prior jobs for lineage.
The checker does not simulate the C++ store (it retains every past output).
"""
import argparse
import yaml
import csv
import gzip
import hashlib
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
PIN = 'c23cc5d254432e6c828ab66c844ea98fdc76594cca79ad5ba1134e057ef7e033'
H, NS = 150, 1_000_000
T = (10,10,25,15,15,15,15,15,50)
ORDER = (0,1,5,6,4,3,7,2,8)
CUTS = ((16,46),(46,76),(76,106))
METHODS = ('defLET', '1L-EdgeJob', 'Lyr-EdgeJob')
MODES = ('periodic', 'gated')
COSTS = ('idle', 'load')
CHAINS = ('direct', 'via_F', 'via_NF', 'via_CNF', 'via_H')
JOBS = 'task job cpu new_rows ready changed emit visible slot s0 s1 s2 s3 s4 fnv'.split()
READS = 'reader job producer offset_ms requested resolved slot changed bytes fnv'.split()
JTIMES = 'start_ns staged_ns commit_ns finish_ns'.split()
RTIMES = 'begin_ns lookup_ns copy_ns done_ns'.split()
WORK = 'demand_us work_cpu_ns work_begin_ns work_end_ns'.split()
MEMORY = 'stores_B private_B pending_B offsets_B'.split()


def require(ok, *info):
    if not ok:
        raise ValueError(info)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(folder, filename):
    hashes = {}
    for line in (folder / filename).read_text().splitlines():
        digest, name = line.split()
        require(name == Path(name).name and name not in hashes, filename, name)
        hashes[name] = digest
    return hashes


def records(path, fields=None):
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', newline='') as f:
        rows = csv.DictReader(f)
        if fields:
            require(rows.fieldnames == fields, path, rows.fieldnames)
        for r in rows:
            yield {k: v if k == 'prefix' else int(v) for k, v in r.items()}


def inputs(folder, reads):
    files = manifest(folder,'SHA256SUMS')
    expected = {'environment.txt', 'runs.csv', 'index.csv', 'demands.csv', 'inputs.sha256'}
    expected.update(f'b{b}-{load}-{mode}-{method}-{kind}.csv.gz'
                    for b, load, mode, method, kind in
                    product(range(3), COSTS, MODES, METHODS, ('jobs', 'reads')))
    require(set(files)==expected, 'trace set', set(files) ^ expected)
    for name, digest in files.items():
        require(sha(folder/name)==digest, name, 'hash')
    used = manifest(folder, 'inputs.sha256')
    require(used['reads.csv']==sha(reads), 'wrong read table')
    for name in ('main.cpp','run.sh','t1.yaml','kdb_kernel.hpp'):
        require(used[name]==sha(HERE/name), 'different local source', name)
    require(sha(folder / 'demands.csv') == PIN == used['demands.csv'], 'demand sequence')
    require(sha(folder / 'index.csv') == used['index.csv'] ==
            '5522bbdc8f45d8fc0c0f24d9266fb76187218e047be66e4c6508833cefcc539c', 'index')
    env = dict(line.split('=', 1) for line in (folder / 'environment.txt').read_text().splitlines()
               if '=' in line)
    require(env['arch'] == 'aarch64' and env['target'] == 'orin'
            and 'Orin NX' in env['model'] and env['timing'] == 'paced', 'environment')
    index = {(r['task'], r['job']): r for r in records(folder / 'index.csv')}
    demands = {(r['task'], r['job']): r['demand_us'] for r in records(folder / 'demands.csv')}
    runs = {}
    previous_end = 0
    for r in records(folder / 'runs.csv'):
        prefix = r.pop('prefix')
        require(prefix.startswith('result/b') and prefix not in runs, prefix)
        b = int(prefix.split('-')[0][-1])
        a, z = CUTS[b]
        require(r['policy'] == 0 and min(r['peak_rss_kib'], r['run_cpu_ns']) > 0, prefix)
        # The virtual origin itself predates the paced part in batches 1 and 2.
        require(r['origin_ns'] + (a - 4)*H*NS > previous_end, 'run order', prefix)
        previous_end = r['origin_ns'] + z*H*NS
        runs[prefix] = r
    require(len(runs) == 36, 'runs')
    return index, demands, runs, int(env['cpu'])


def trace(folder, prefix, ref, end, cpu):
    result = []
    for kind, logical, timestamps, extra, count in (
        ('jobs', JOBS, JTIMES, WORK, 89), ('reads', READS, RTIMES, [], 110)
    ):
        path = folder / f'{prefix}-{kind}.csv.gz'
        rows = list(records(path, logical + timestamps + extra))
        require(len(rows) == end * count, path, 'count')
        for i, (row, frozen) in enumerate(zip(rows, ref[kind])):
            for key in logical:
                target = cpu if key == 'cpu' else frozen[key]
                require(row[key] == target, path, i, key, row[key], target)
        result.append(rows)
    return result


def lineage(jobs, j, index):
    v = jobs[5, j]['visible']
    r = jobs[5, v]
    sources = [r[f's{i}'] for i in range(5)]
    require(0 <= v <= j and r['emit'] and min(sources) >= 0, 'invalid sink state', j)
    stamps = [k*T[0] for k in sources]
    logs = [index[0, k]['stamp_us'] for k in sources]
    # Hold through the NEXT nominal boundary, even at the end of the trace.
    ages = [(j + 2)*T[5] - stamp for stamp in stamps]
    return dict(visible=v, direct_S=sources[0], F_S=sources[1], NF_S=sources[2], CNF_S=sources[3], H_S=sources[4],
                td_ms=max(stamps)-min(stamps), log_td_us=max(logs)-min(logs),
                **{f'{k}_age_ms': age for k, age in zip(CHAINS, ages)})


class Stats:
    def __init__(self):
        self.count = Counter()
        self.samples = defaultdict(list)
        self.sinks = []
        self.runs = []

    def add(self, part):
        self.count.update(part.count)
        for k, vs in part.samples.items():
            self.samples[k].extend(vs)
        self.sinks.extend(part.sinks)
        self.runs.extend(part.runs)


def inspect(folder, ref, index, demands, runs, cpu, label):
    b, load, mode, method = (label[k] for k in ('batch', 'load', 'mode', 'method'))
    a, z = CUTS[b]
    start, stop, warm = a*H, z*H, (a-4)*H
    prefix = f'b{b}-{load}-{mode}-{method}'
    rows, reads = trace(folder, prefix, ref, z, cpu)
    jobs = {(r['task'], r['job']): r for r in rows}
    stats = Stats()
    stats.runs.append(runs['result/' + prefix])
    counts, samples = stats.count, stats.samples
    counts.update(checked_jobs=len(rows), checked_reads=len(reads),
                  scored_ms=stop-start, paced_ms=stop-warm)
    for r in rows:
        p, j = r['task'], r['job']
        target = demands[p, j] if load == 'load' and j*T[p] >= warm else 0
        require(r['demand_us'] == target, prefix, p, j, 'CPU target')
        if start <= j*T[p] < stop:
            require(r['work_cpu_ns'] >= target*1000 and (target or not r['work_cpu_ns']),
                    prefix, p, j, 'simulated CPU time')
    by_reader = defaultdict(list)
    for rd in reads:
        by_reader[rd['reader'], rd['job']].append(rd)
    last = 0
    for t in range(start, stop+1, 5):
        for p in ORDER:
            if t == start or t % T[p]:
                continue
            j = t//T[p] - 1
            r = jobs[p, j]
            at, done = r['commit_ns'], r['finish_ns']
            require(max(last, t*NS) <= at <= done, prefix, p, j, 'commit order')
            last = done
            lag = done - t*NS
            counts['publications'] += r['emit']
            counts['late_publication'] += r['emit'] and lag > 0
            samples[p, 'commit_lag'].append(lag)
            if r['emit']:
                samples[p, 'publish'].append(done-at)
                samples[p, 'publication_lag'].append(lag)
                if p == 1:
                    counts['ekf_emitted'] += 1
                    counts['ekf_sample_matches'] += index[0, r['s0']]['stamp_us'] == index[p, j]['sample_us']
            else:
                samples[p, 'skip'].append(done-at)
        for p in ORDER:
            if t == stop or t % T[p]:
                continue
            j = t//T[p]
            r = jobs[p, j]
            begin, staged = r['start_ns'], r['staged_ns']
            require(max(last, t*NS) <= begin, prefix, p, j, 'dispatch order')
            last = begin
            counts['jobs'] += 1
            counts['late_stage'] += staged > (t+T[p])*NS
            samples[p, 'dispatch_lag'].append(begin - t*NS)
            samples[p, 'staging_slack'].append((t+T[p])*NS - staged)
            samples[p, 'stage'].append(staged - begin)
            samples[p, 'release_to_stage'].append(staged - t*NS)
            for rd in by_reader[p, j]:
                x, y, w, u = (rd[k] for k in RTIMES)
                require(last <= x <= y <= w <= u, prefix, p, j, 'read order')
                last = u
                counts['reads'] += 1
                counts['missing'] += rd['resolved'] == -2
                counts['held'] += rd['resolved'] != -2 and rd['requested'] != rd['resolved']
                counts['reused'] += rd['resolved'] != -2 and not rd['changed']
                samples[p, 'lookup'].append(y-x)
                samples[p, 'copy'].append(w-y)
                samples[p, 'read'].append(w-x)
                samples[p, 'read_hash'].append(u-w)
            x, y = r['work_begin_ns'], r['work_end_ns']
            require(last <= x <= y <= staged, prefix, p, j, 'work order')
            last = staged
            counts['demand_us'] += r['demand_us']
            counts['work_cpu_ns'] += r['work_cpu_ns']
            samples[p, 'work_cpu'].append(r['work_cpu_ns'])
            samples[p, 'work_cpu_overshoot'].append(r['work_cpu_ns'] - r['demand_us']*1000)
            samples[p, 'work_wall'].append(y-x)
            samples[p, 'stage_excluding_work'].append((staged-begin) - (y-x))
            samples[p, 'stage_tail'].append(staged-y)
    require(counts['jobs'] == (z-a)*89 and counts['reads'] == (z-a)*110
            and counts['missing'] == 0, prefix, 'incomplete scored interval')
    require(stats.runs[0]['run_cpu_ns'] >= counts['work_cpu_ns'], prefix, 'run CPU')
    sink_rows(jobs, ref['by_id'], index, start, stop, stats, label)
    return stats


def sink_rows(jobs, frozen, index, start, stop, stats, label):
    """Physical ages use actual publication completion and nominal source releases.

    Replayed history can refer to Sensors samples in the accelerated prefix.
    Do not extend a physical hold beyond its process or fabricate its first
    publication. For each observed emission with a following emission in the
    same scored batch, measure the end of its hold at that next completion.
    """
    previous = None
    for j in range(start//T[5], stop//T[5]):
        r = jobs[5, j]
        state = lineage(jobs, j, index)
        require(state == lineage(frozen, j, index), label, j, 'logical TD/ages')
        record = dict(label, job=j, emit=r['emit'], **state)
        record.update(published_ns='', next_published_ns='', published_td_ms='',
                      source_before_batch='', left_inherited=int(previous is None and not r['emit']))
        for chain in CHAINS:
            record[chain+'_at_publish_ns'] = ''
            record[chain+'_hold_end_ns'] = ''
        if r['emit']:
            finish = r['finish_ns']
            record.update(published_ns=finish, published_td_ms=state['td_ms'],
                          source_before_batch=int(min(r[f's{x}'] for x in range(5))*T[0] < start))
            for i, chain in enumerate(CHAINS):
                age = finish - r[f's{i}']*T[0]*NS
                record[chain+'_at_publish_ns'] = age
                stats.samples[5, chain+'_at_publish'].append(age)
                if previous is not None:
                    previous['next_published_ns'] = finish
                    age = previous[chain+'_at_publish_ns'] + finish - previous['published_ns']
                    previous[chain+'_hold_end_ns'] = age
                    stats.samples[5, chain+'_hold_end'].append(age)
            stats.samples[5, 'published_td'].append(record['published_td_ms']*NS)
            previous = record
        stats.sinks.append(record)


def emit(tables, label, stats):
    """Pool individual samples for each condition. Never average quantiles."""
    all_times = defaultdict(list)
    for (task, phase), values in stats.samples.items():
        all_times['all', phase].extend(values)
    for (task, phase), values in list(stats.samples.items()) + list(all_times.items()):
        v = sorted(values)
        n = len(v)
        tables['timing'].append(dict(label, task=task, phase=phase, n=n,
                                      min_ns=v[0], p50_ns=v[(n-1)//2],
                                      p99_ns=v[(99*n-1)//100], max_ns=v[-1]))
    s = stats.sinks
    c = stats.count
    cpu = sum(r['run_cpu_ns'] for r in stats.runs)
    row = dict(label, **c, run_cpu_ns=cpu,
               min_staging_slack_ns=min(all_times['all', 'staging_slack']),
               run_cpu_pct_with_warmup=round(cpu*100/(c['paced_ms']*NS), 6),
               demand_pct=round(c['demand_us']/(c['scored_ms']*10), 6),
               work_cpu_pct=round(c['work_cpu_ns']*100/(c['scored_ms']*NS), 6),
               peak_rss_kib=max(r['peak_rss_kib'] for r in stats.runs),
               **{k: max(r[k] for r in stats.runs) for k in MEMORY},
               sink_jobs=len(s), sink_published=sum(r['emit'] for r in s),
               max_td_ms=max(r['td_ms'] for r in s),
               max_log_td_us=max(r['log_td_us'] for r in s),
               **{k+'_age_ms': max(r[k+'_age_ms'] for r in s) for k in CHAINS},
               left_inherited_jobs=sum(r['left_inherited'] for r in s),
               earlier_source_publications=sum(r['source_before_batch'] or 0 for r in s),
               closed_holds=sum(r['next_published_ns'] != '' for r in s),
               right_censored=sum(r['emit'] and r['next_published_ns'] == '' for r in s),
               max_published_td_ms=max((r['td_ms'] for r in s if r['emit']), default=''))
    for phase in ['dispatch_lag', 'publication_lag', 'commit_lag'] + [
            k+suffix for suffix in ('_at_publish', '_hold_end') for k in CHAINS]:
        row['max_'+phase+'_ns'] = max(all_times['all', phase], default='')
    tables['summary' if label['batch'] == 'all' else 'batches'].append(row)


def simulate(index, method, mode, reads_path):
    """Follow every chain via its input edges. The last visible job can predate the request."""
    graph = yaml.safe_load((HERE/'t1.yaml').read_text())
    edges = {(e['source'],e['target']):e['bytes'] for e in graph['links']}
    parents = {c:[p for p,d in edges if d==c] for c in ORDER}
    chains = graph['ECs']
    require(len(chains)==5 and set(edges)=={e for p in chains for e in zip(p,p[1:])}, 'paths')
    def paths(i):
        return [(0,)] if i==0 else [p+(i,) for u in parents[i] for p in paths(u)]
    require([list(p) for p in paths(5)]==chains, 'incomplete path set')
    with reads_path.open() as f:
        offsets = {(int(r['producer']),int(r['reader']),int(r['reader_job'])):int(r['offset_ms'])
                   for r in csv.DictReader(f) if r['method']==method}
    require(len(offsets)==110, 'read table')
    by_id, prev, slots = {}, {}, Counter()
    jobs, reads = [], []
    for t in range(0,106*H,5):
        for c in ORDER:
            if t % T[c]:
                continue
            j = t//T[c]
            frame = index[c,j]
            ready, trigger = True, True
            tags = [j] if c==0 else []
            for p in parents[c]:
                offset = offsets[p,c,j%(H//T[c])]
                k = (t+offset)//T[p]-1
                require(offset<=0 and k>=t//T[p]-16, 'lookback')
                state = by_id.get((p,k),{})
                v = state.get('visible',-2)
                slot = state.get('slot',-2)
                changed = v!=-2 and prev.get((p,c))!=v
                prev[p,c] = v
                if p==parents[c][0] and c!=2:
                    trigger = changed
                size, h = 0, 0
                if v<0:
                    ready = False
                else:
                    source = by_id[p,v]
                    tags.extend(source[f's{x}'] for x in range(len(paths(p))))
                    size = edges[p,c]
                    h = index[p,v]['fnv' if size==index[p,v]['bytes'] else 'first_fnv']
                reads.append(dict(zip(READS,[c,j,p,offset,k,v,slot,int(changed),size,h])))
            n = frame['new_rows']
            emit = ready and n>=0 and (mode=='periodic' or (n>0 and trigger))
            last = by_id.get((c,j-1),{})
            v = j if emit else last.get('visible',-2)
            slot = slots[c]%16 if emit else last.get('slot',-2)
            slots[c] += int(emit)
            tags = tags if emit else []
            row = dict(zip(JOBS,[c,j,0,n,int(ready),int(trigger),int(emit),v,slot,
                                 *tags,*([-2]*(5-len(tags))),frame['fnv'] if emit else 0]))
            by_id[c,j] = row
            jobs.append(row)
    require(len(jobs)==106*89 and len(reads)==106*110, 'reference totals')
    return dict(jobs=jobs,reads=reads,by_id=by_id)


def analyze(folder, reads_path):
    index, demands, runs, cpu = inputs(folder, reads_path)
    tables = defaultdict(list)
    for mode, method in product(MODES, METHODS):
        frozen = simulate(index,method,mode,reads_path)
        for load in COSTS:
            pooled = Stats()
            for b in range(3):
                label = dict(batch=b, load=load, mode=mode, method=method)
                part = inspect(folder, frozen, index, demands, runs, cpu, label)
                pooled.add(part)
                tables['sink'].extend(part.sinks)
                emit(tables, label, part)
            emit(tables, dict(label, batch='all'), pooled)
    return tables


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--reads', type=Path, required=True, help='same read table passed to prepare.py')
    args = parser.parse_args()
    result = analyze(args.folder, args.reads)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, rows in result.items():
        with (args.output / (name+'.csv')).open('x', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    print('Verified 36 process traces against independent nine-task model. Wrote', {k: len(v) for k, v in result.items()})
