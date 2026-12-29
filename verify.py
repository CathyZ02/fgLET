#!/usr/bin/env python3
"""Run local checks on code and task models without a native solver or hardware."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def main():
    checks = [
        ('Core and generator', '-m', 'unittest', 'test_fglet_effect_chain', 'test_numbered_inputs'),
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
                print(proc.stdout, file=sys.stderr)
                return proc.returncode
    print('Local checks passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
