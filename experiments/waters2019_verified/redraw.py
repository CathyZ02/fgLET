#!/usr/bin/env python3
"""Draw WATERS figures from the all_results.csv file of a completed run."""
import argparse
import csv
from pathlib import Path
import plot


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data-dir',type=Path,required=True)
    p.add_argument('--out-dir',type=Path,required=True)
    args=p.parse_args()
    with (args.data_dir/'all_results.csv').open() as f:rows=list(csv.DictReader(f))
    for r in rows:
        for key in ('valid','timed_out','first_stage_timed_out'):
            if r[key] not in ('True','False',''):raise ValueError('Invalid boolean: '+key)
            r[key]=r[key]=='True'
        for key in ('td_reduction_pct','mda_reduction_pct'):
            if r[key]!='':r[key]=float(r[key])
    plot.plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.spines.top':False,'pdf.fonttype':42,'ps.fonttype':42})
    # Existing plot functions accept a run root and create root/figures.
    import tempfile
    import shutil
    with tempfile.TemporaryDirectory(prefix='waters-render-') as tmp:
        root=Path(tmp);(root/'figures').mkdir();generated=[]
        plot.plot_main(rows,root,generated);plot.plot_lambda(rows,root,generated)
        args.out_dir.mkdir(parents=True,exist_ok=True)
        for f in generated:shutil.copy2(f,args.out_dir/f.name)
    print(f'Redrawn four files in {args.out_dir}')

if __name__=='__main__':main()
