#!/usr/bin/env python3
"""Build opt-in binaries in a new run directory, never replace old solvers."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import run as w


def build(out, jobs=4):
    out=Path(out).resolve(); out.mkdir(parents=True,exist_ok=True)
    build_dir=out/'build'; solver=out/'solver'; solver.mkdir(exist_ok=True)
    commands=[['cmake','-S',str(w.ROOT/'LET_OPT'),'-B',str(build_dir),'-DCMAKE_BUILD_TYPE=Release', '-DCPLEX_ROOT_DIR='+str(w.ROOT/'LET_OPT/CPLEX')],
              ['cmake','--build',str(build_dir),'--parallel',str(jobs),'--target',
               'RunFLETDART.run','RunFLETGlobalTD.run','RunPaperExampleRTDA.run']]
    cplex=w.ROOT/'LET_OPT/CPLEX'
    commands.append(['g++','-std=c++11','-O2','-m64','-DIL_STD',
        '-I'+str(cplex/'cplex/include'),'-I'+str(cplex/'concert/include'),
        str(w.ROOT/'cp_milp_cplex_solver.cpp'),'-o',str(solver/'cp_milp_cplex_solver'),
        '-L'+str(cplex/'cplex/lib/x86-64_linux/static_pic'),
        '-L'+str(cplex/'concert/lib/x86-64_linux/static_pic'),
        '-lilocplex','-lcplex','-lconcert','-lpthread','-ldl','-lm'])
    commands.append(['g++','-std=c++17','-O1','-I'+str(w.ROOT/'LET_OPT'),
        '-I'+str(Path(sys.prefix)/'include'),'-I/usr/include/eigen3',
        '-I'+str(cplex/'cplex/include'),'-I'+str(cplex/'concert/include'),
        str(w.HERE/'fixed_wcrt_probe.cpp'),'-L'+str(build_dir),'-Wl,-rpath,'+str(build_dir),
        '-lLET_OPT','-o',str(solver/'fixed_wcrt_probe')])
    for index,cmd in enumerate(commands):
        log=out/f'build_{index}.log'
        print(f'Build step {index+1}/{len(commands)}. Log at {log}',flush=True)
        with log.open('w') as stream:
            result=subprocess.run(cmd,stdout=stream,stderr=subprocess.STDOUT)
        if result.returncode:
            raise SystemExit(f'Native build failed. Inspect {log} for compiler diagnostics.')
    paths={name:str(build_dir/'RunSingleFile'/name) for name in
           ['RunFLETDART.run','RunFLETGlobalTD.run','RunPaperExampleRTDA.run']}
    paths.update({name:str(solver/name) for name in ['cp_milp_cplex_solver','fixed_wcrt_probe']})
    sources=[*sorted((w.ROOT/'LET_OPT/sources').rglob('*.cpp')),
             *sorted((w.ROOT/'LET_OPT/sources').rglob('*.h')),
             *sorted((w.ROOT/'LET_OPT/RunSingleFile').glob('*.cpp')),
             w.ROOT/'LET_OPT/RunSingleFile/FixedWCRTInput.h',w.ROOT/'cp_milp_cplex_solver.cpp',
             w.HERE/'fixed_wcrt_probe.cpp',w.HERE/'build.py']
    w.write_json(out/'build_manifest.json',{'commands':commands,'paths':paths,
        'binary_sha256':{k:w.sha(v) for k,v in paths.items()},
        'library_sha256':w.sha(build_dir/'libLET_OPT.so'),
        'source_sha256':{str(p.relative_to(w.ROOT)):w.sha(p) for p in sources}})
    return paths

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-dir',required=True,type=Path)
    p.add_argument('--jobs',type=int,default=4);a=p.parse_args();build(a.run_dir,a.jobs)
