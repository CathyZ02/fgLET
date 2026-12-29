#!/usr/bin/env python3
"""Revalidate saved configurations and generate run-local WATERS artifacts."""
import csv
import json
import math
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

COLORS=['#6b7280','#9467bd','#999999','#444444','#1677b8','#42b5e5','#11998e','#f47a2a','#216e39','#c84630','#ad5389']
MARKERS=['o','D','v','^','s','o','P','*','<','>','X']
FIELDS=['id','method','lambda','status','valid','timed_out','first_stage_timed_out','td_certified_optimal','secondary_timed_out',
        'td_ms','mda_ms','td_reduction_pct','mda_reduction_pct','guard_ms','optimization_time_sec','total_pipeline_time_sec',
        'memory_status','payload_slots','mean_payload_slots_per_producer','max_payload_slots_per_producer','writer_slot_table_bytes',
        'record_file','record_sha256','validation_error']
MEMORY=['payload_slots','mean_payload_slots_per_producer','max_payload_slots_per_producer','writer_slot_table_bytes']


def write_csv(path,rows,fields=FIELDS):
    with Path(path).open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(rows)


def rows_from_records(out,config,records):
    import bridge as b
    w=b.w
    fg,_=w.load_fg(out/'benchmark_input.yaml');default=b.evaluate(fg);rows=[];audit=[]
    for spec,record in zip(config['matrix'],records):
        row=dict(id=spec['id'],method=spec['method'],lambda_value=spec.get('lambda_value'),status='missing',valid=False)
        row['lambda']=spec.get('lambda_value','')
        if record:
            row.update({k:record.get(k,'') for k in ('status','valid','timed_out','first_stage_timed_out','td_certified_optimal',
                'secondary_timed_out','guard_ms','optimization_time_sec','total_pipeline_time_sec','memory_status')})
            path=out/'records'/f'{spec["id"]}.json';row.update(record_file=str(path.relative_to(out)),record_sha256=w.sha(path))
            if record.get('valid'):
                try:
                    current=w.restore(out/'benchmark_input.yaml',record['configuration']);metrics=b.evaluate(current)
                    if metrics!=record['metrics']:raise ValueError('Saved metrics disagree with independent reevaluation')
                    if spec['kind'] in ('fglet','joint','two-stage') and metrics['mda_ticks']>record['guard_ticks']:
                        raise ValueError('MDA guard violated')
                    row.update(td_ms=metrics['td_ms'],mda_ms=metrics['mda_ms'],
                        td_reduction_pct=100*(1-metrics['td_ms']/default['td_ms']),
                        mda_reduction_pct=100*(1-metrics['mda_ms']/default['mda_ms']))
                    row.update({k:record.get('memory',{}).get(k,'') for k in MEMORY})
                except Exception as exc:
                    row.update(valid=False,validation_error=str(exc));audit.append(dict(id=spec['id'],error=str(exc)))
        rows.append(row)
    return rows,audit


def save_figure(fig,out,name,generated):
    for suffix in ('pdf','png'):
        path=out/'figures'/f'{name}.{suffix}';fig.savefig(path,bbox_inches='tight',dpi=220, **({'metadata':{'CreationDate':None,'ModDate':None}} if suffix=='pdf' else {}));generated.append(path)
    plt.close(fig)


def plot_main(rows,out,generated):
    fig,ax=plt.subplots(figsize=(6.9,4.0));handles=[];groups={}
    selected=[r for r in rows if r['lambda'] in ('','0')]
    for index,row in enumerate(selected):
        color=COLORS[index%len(COLORS)];marker=MARKERS[index%len(MARKERS)]
        label=row['method'];limited=row.get('timed_out') or row.get('first_stage_timed_out')
        if not row['valid']:label+=' [model-size limit]' if row['status']=='skipped-model-too-large' else ' [no valid result]'
        elif limited:label+=' †'
        handles.append(Line2D([],[],linestyle='',marker=marker,color=color,label=label,markerfacecolor='none',markersize=6))
        if not row['valid']:continue
        x,y=row['mda_reduction_pct'],row['td_reduction_pct'];groups.setdefault((round(x,6),round(y,6)),[]).append(index+1)
        ax.scatter(x,y,color=color,marker=marker,s=65+index*4,linewidths=1.1,facecolors='none',zorder=3+index/10)
        if limited:ax.annotate('†',(x,y),xytext=(5,5),textcoords='offset points',fontsize=9)
    for (x,y),ids in groups.items():
        if len(ids)>1:ax.annotate(' / '.join(map(str,ids)),(x,y),xytext=(6,-12),textcoords='offset points',fontsize=7)
    for i,h in enumerate(handles):h.set_label(f'{i+1}. '+h.get_label())
    ax.set(xlabel='MDA reduction relative to defLET (%)',ylabel='TD reduction relative to defLET (%)')
    ax.grid(alpha=.22);ax.margins(.12);ax.set_title('WATERS 2019 verified LET deployment',fontsize=11)
    fig.legend(handles=handles,loc='upper center',bbox_to_anchor=(.52,.03),ncol=2,fontsize=8,frameon=False)
    fig.text(.13,-.31,'† Time limit reached in this method or its first stage. Overlapping points retain all method labels.',fontsize=7)
    save_figure(fig,out,'waters2019_main_td_mda',generated)


def plot_lambda(rows,out,generated):
    fig,axes=plt.subplots(1,2,figsize=(8,3.0));line_handles=[]
    for ax,gran in zip(axes,('Edge','EdgeJob')):
        selected=[r for r in rows if r['lambda']!='' and r['method'].endswith('-'+gran)]
        selected.sort(key=lambda r:float(r['lambda']))
        x=[float(r['lambda']) for r in selected]
        td=[r.get('td_reduction_pct',math.nan) if r['valid'] else math.nan for r in selected]
        mda=[r.get('mda_reduction_pct',math.nan) if r['valid'] else math.nan for r in selected]
        right=ax.twinx();right.set_zorder(0);ax.set_zorder(1);ax.patch.set_visible(False)
        blue,=right.plot(x,mda,color='#1677b8',linestyle='--',marker='s',ms=3,label='MDA reduction')
        orange,=ax.plot(x,td,color='#f47a2a',linestyle='-',marker='o',ms=3,label='TD reduction')
        finite_td=[v for v in td if math.isfinite(v)];finite_mda=[v for v in mda if math.isfinite(v)]
        if finite_td and finite_mda:
            span=max(5,max(finite_td)-min(finite_td),max(finite_mda)-min(finite_mda))*1.3
            center_td=(max(finite_td)+min(finite_td))/2;center_mda=(max(finite_mda)+min(finite_mda))/2
            ax.set_ylim(center_td-span/2,center_td+span/2);right.set_ylim(center_mda-span/2,center_mda+span/2)
        for j,r in enumerate(selected):
            if r['valid'] and r.get('timed_out'):ax.scatter(x[j],td[j],marker='x',color='black',s=36,zorder=10)
        ax.set(xlabel=r'$\lambda$',ylabel='TD reduction (%)');right.set_ylabel('MDA reduction (%)')
        ax.set_title(f'fLET-DART → fgLET-Lyr-{gran}',fontsize=10);ax.grid(alpha=.2)
        line_handles=[orange,blue]
    if any(r.get('timed_out') for r in rows if r['lambda']!=''):
        line_handles.append(Line2D([],[],marker='x',color='black',linestyle='',label='Stage 2 timed out'))
    fig.legend(handles=line_handles,loc='upper center',bbox_to_anchor=(.5,1.09),ncol=3,frameon=False,fontsize=9)
    fig.tight_layout()
    if any(r.get('first_stage_timed_out') for r in rows if r['lambda']!=''):
        fig.text(.5,-.05,'Both methods start from the same time-limited fLET-DART result.',ha='center',fontsize=8)
    save_figure(fig,out,'waters2019_lambda_td_mda',generated)


def finalize(out,config,records):
    import bridge as b
    w=b.w
    out=Path(out);(out/'figures').mkdir(exist_ok=True);rows,audit=rows_from_records(out,config,records);generated=[]
    subsets={'all_results.csv':rows,'main_results.csv':[r for r in rows if r['lambda'] in ('','0')],
        'two_stage_results.csv':[r for r in rows if r['lambda']=='0'],
        'lambda_results.csv':[r for r in rows if r['lambda']!=''],
        'joint_vs_layered.csv':[r for r in rows if r['id'] in ('fgLET-Joint-EdgeJob','fgLET-Lyr-EdgeJob')],
        'buffer_results.csv':rows}
    for name,data in subsets.items():write_csv(out/name,data);generated.append(out/name)
    w.write_json(out/'assignment_validation.json',dict(checked=sum(bool(r and r.get('valid')) for r in records),errors=audit))
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.spines.top':False,'pdf.fonttype':42,'ps.fonttype':42})
    plot_main(rows,out,generated);plot_lambda(rows,out,generated)
    text='# WATERS 2019 results\n\nThe model has nine tasks, eleven edges and eight chains. TD uses source read times. MDA extends to the next sink publication.\n\n'
    terminal=sum(r is not None for r in records);valid=sum(bool(r['valid']) for r in rows);memory_valid=sum(r.get('memory_status')=='valid' for r in rows)
    text+=f'Processed {terminal}/{len(rows)} configurations. Valid metrics cover {valid} configurations and memory counts cover {memory_valid}. The CSV files retain missing entries and failed attempts.\n\n'
    text+='| Method | λ | Status | TD (ms) | MDA (ms) | Time (s) |\n|---|---:|---|---:|---:|---:|\n'
    for r in rows:
        text+=f"| {r['method']} | {r['lambda']} | {r['status']} | {r.get('td_ms','—')} | {r.get('mda_ms','—')} | {r.get('optimization_time_sec','—')} |\n"
    memory='| Method | λ | Payload slots | Slots/producer | Max slots | Writer metadata (bytes) | Status |\n|---|---:|---:|---:|---:|---:|---|\n'
    for r in rows:
        memory+=f"| {r['method']} | {r['lambda']} | "+' | '.join(str(r.get(k,'—')) for k in MEMORY)+f" | {r.get('memory_status','missing')} |\n"
    (out/'memory_table.md').write_text(memory);generated.append(out/'memory_table.md')
    text+='\nSee [buffer usage](memory_table.md). For two-stage runs, optimization_time_sec covers stage two. total_pipeline_time_sec includes the DART solve.\n\n'
    text+='The records and attempts directories contain solver status, bounds and model sizes. GlobalTD uses source write times internally, so its solver status does not certify optimal TD at source read times.\n\n'
    text+='A dagger in the comparison plot indicates a timeout at either stage. Crosses in the guard sweep indicate stage-two timeouts. Missing values leave gaps in the curves.\n'
    (out/'WATERS2019_verified_rerun_report.md').write_text(text);generated.append(out/'WATERS2019_verified_rerun_report.md')
    w.write_json(out/'FIGURE_PROVENANCE.json',dict(config_hash=config['config_hash'],input_sha256=config['input_sha256'],
        records={r['id']:r.get('record_sha256') for r in rows},
        script=str(Path(__file__).resolve()),script_sha256=w.sha(__file__),
        files={str(p.relative_to(out)):w.sha(p) for p in generated}))
    return dict(terminal=terminal,expected=35,valid=valid,memory_valid=memory_valid,
                all_valid=terminal==35 and valid==35 and memory_valid==35 and not audit,
                validation_errors=audit,plots_generated=True)
