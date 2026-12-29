#!/usr/bin/env python3
"""Run local checks on code and task models without a native solver or hardware."""
from pathlib import Path
from importlib.util import find_spec
import os
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def check_python():
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13):
        raise ValueError("Use standard CPython 3.13 with the GIL on x86-64 Linux for this SDK.")
    modules = ("yaml", "networkx", "matplotlib", "numpy", "pandas", "scipy", "seaborn", "tqdm")
    missing = [module for module in modules if find_spec(module) is None]
    if missing:
        raise ValueError(f"Missing Python modules: {', '.join(missing)}. "
                         "Run python3 -m pip install -r requirements.txt from the project root.")


def main():
    try:
        check_python()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    checks = [
        ('Native libraries', '-c', 'import FgLET; from scripts import jsa_candidate_global_model'),
        ('Core, generator and figure commands', '-m', 'unittest', 'test_fglet_effect_chain',
         'test_numbered_inputs', 'test_reproduce'),
        ('WATERS interfaces', '-m', 'unittest', 'discover', '-s', 'experiments/waters2019_verified'),
        ('WATERS response times', 'experiments/waters2019_verified/run.py', 'validate'),
        ('Two-stage dataflow', 'scripts/check_jsa_tradeoff_runner.py'),
        ('Candidate-edge example', 'studies/small/check_proposition.py'),
        ('Small graph enumeration', 'studies/small/enumerate.py'),
        ('Memory-constrained example', 'waters/capacity/optimizer.py'),
    ]
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, MPLCONFIGDIR=temp, PYTHONDONTWRITEBYTECODE='1')
        for title, *command in checks:
            print(f'Checking {title}', flush=True)
            proc = subprocess.run([sys.executable, '-B', *command], cwd=ROOT, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if proc.returncode:
                print(f"Failed: {title}. Rerun with python3 {shlex.join(command)}", file=sys.stderr)
                print(proc.stdout, file=sys.stderr)
                return proc.returncode
    print('Local checks passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
