"""Recombine verified records from measured hyperperiods only. Run after verify.py."""
import csv
import gzip
from pathlib import Path
import sys

TIMES=(10,10,25,15,15,15,15,15,50)
CUT=(16,46,76,106)
COLUMNS=['batch','load','mode','method','task','job','start_ns','staged_ns','commit_ns','finish_ns',
         'nominal_release_ns','deadline_ns','cpu','emit','slot','s0','s1','s2','s3','s4','work_cpu_ns','demand_us',
         'staging_slack_ns','commit_lag_ns','lookup_ns','copy_ns','publish_ns','edges']


def reader(path):
    with gzip.open(path,'rt') as f:
        yield from csv.DictReader(f)


def export(raw,out):
    with (out/'trace.csv').open('x') as f, (raw/'runs.csv').open() as runs:
        w=csv.DictWriter(f, COLUMNS,lineterminator='\n')
        w.writeheader()
        jobs=edges=0
        for run in csv.DictReader(runs):
            stem=Path(run['prefix']).name
            label,load,mode,method=stem.split('-',3)
            b=int(label[1:])
            links={}
            for row in reader(raw/(stem+'-reads.csv.gz')):
                links.setdefault((row['reader'],row['job']),[]).append(row)
            for j in reader(raw/(stem+'-jobs.csv.gz')):
                t=j['task']
                release=TIMES[int(t)]*int(j['job'])*1000000
                if not CUT[b]*150000000<=release<CUT[b+1]*150000000: continue
                end=release+TIMES[int(t)]*1000000
                kids=links.get((t,j['job']),[])
                w.writerow(dict(batch=b,load=load,mode=mode,method=method,
                    **{k:j[k] for k in COLUMNS if k in j},
                    nominal_release_ns=release,deadline_ns=end,
                    staging_slack_ns=end-int(j['staged_ns']),commit_lag_ns=int(j['finish_ns'])-end,
                    lookup_ns=sum(int(r['lookup_ns'])-int(r['begin_ns']) for r in kids),
                    copy_ns=sum(int(r['copy_ns'])-int(r['lookup_ns']) for r in kids),
                    publish_ns=int(j['finish_ns'])-int(j['commit_ns']),
                    edges='|'.join('/'.join(r[k] for k in ('producer','requested','resolved','slot','bytes')) for r in kids)))
                jobs+=1
                edges+=len(kids)
    if jobs!=90*89*12 or edges!=90*110*12: raise ValueError('incomplete sample')
    print(jobs,'jobs',edges,'reads')


if __name__=='__main__':
    export(Path(sys.argv[1]),Path(sys.argv[2]))
