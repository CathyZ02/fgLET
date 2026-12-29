"""Apply the authors' baseline additions to a local copy of the upstream sources."""
from pathlib import Path
import hashlib
import json
import argparse
import shutil
import tempfile

HERE=Path(__file__).resolve().parent


def prepare(source, sdk, dst):
    if dst.exists():
        raise FileExistsError(f'Choose an unused destination: {dst}')
    if not (sdk/'cplex/include/ilcplex/ilocplex.h').is_file():
        raise FileNotFoundError('Provide a CPLEX Studio installation with C++ headers')
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        work=Path(tmp)/'LET_OPT'
        work.mkdir()
        for name in ('sources','cmake','RunSingleFile','tests'):
            shutil.copytree(source/name, work/name,
                            ignore=shutil.ignore_patterns('__pycache__','*.o','*.run','.git'))
        shutil.copyfile(source/'CMakeLists.txt',work/'CMakeLists.txt')
        (work/'TaskData').mkdir()
        path='TaskData/test_PaperExample2Chain_v2.csv'
        shutil.copyfile(source/path,work/path)
        for path,delta in json.loads((HERE/'changes.json').read_text()).items():
            target=work/path
            original=target.read_text(encoding='utf-8')
            if hashlib.sha256(original.encode()).hexdigest()!=delta['before']:
                raise ValueError('Upstream source changed, refusing line edits: '+path)
            lines=original.splitlines(keepends=True)
            for start,end,replacement in reversed(delta['changes']):
                lines[start:end]=[replacement]
            data=''.join(lines).encode()
            if hashlib.sha256(data).hexdigest()!=delta['after']:
                raise ValueError('Unexpected output: '+path)
            target.write_bytes(data)
        shutil.copytree(HERE/'extensions',work,dirs_exist_ok=True)
        (work/'CPLEX').symlink_to(sdk.resolve(),target_is_directory=True)
        work.rename(dst)
    print('Prepared',dst)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('upstream',type=Path)
    p.add_argument('sdk',type=Path)
    p.add_argument('--out',type=Path,default=HERE.parent/'LET_OPT')
    a=p.parse_args()
    try:
        prepare(a.upstream.expanduser().resolve(),a.sdk.expanduser().resolve(),a.out.expanduser().resolve())
    except (OSError, ValueError) as exc:
        p.error(f'{exc}. See baselines/README.md for the exact upstream revision and SDK layout.')
