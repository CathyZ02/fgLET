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


COLUMN_IN = 237.36 / 72
TD_COLOR = "#EE7733"
MDA_COLOR = "#0077BB"

METHODS = {
    "defLET": ("#888888", "o", "defLET"),
    "fLET-LocalTD": ("#BBBBBB", "v", "fLET-LocalTD"),
    "fLET-GlobalTD": ("#666666", "^", "fLET-GlobalTD"),
    "fLET-DART": ("#888888", "s", "fLET-DART"),
    "fgLET-1L-Edge": ("#0077BB", "s", "fgLET-1L-Edge"),
    "fgLET-1L-EdgeJob": ("#33BBEE", "o", "fgLET-1L-EdgeJob"),
    "fgLET-Lyr-Edge": ("#009988", "P", "fgLET-Lyr-Edge"),
    "fgLET-Lyr-EdgeJob": ("#EE7733", "*", "fgLET-Lyr-EdgeJob"),
    "fgLET-Joint-EdgeJob": ("#AA4499", "X", "fgLET-Joint-EdgeJob"),
    "dart_edge": ("#006B61", "<", "fLET-DART → fgLET-Lyr-Edge"),
    "dart_edgejob": ("#B74D0D", ">", "fLET-DART → fgLET-Lyr-EdgeJob"),
}
def method_style(key):
    color, marker, label = METHODS[key]
    return {"color": color, "marker": marker, "label": label}


def configure():
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "mathtext.fontset": "dejavusans",
        "font.size": 7.5, "axes.labelsize": 7.5, "axes.titlesize": 7.5,
        "xtick.labelsize": 7, "ytick.labelsize": 7, "legend.fontsize": 7,
        "axes.linewidth": .65, "xtick.major.width": .65, "ytick.major.width": .65,
        "xtick.major.size": 2.5, "ytick.major.size": 2.5,
        "xtick.minor.size": 1.5, "ytick.minor.size": 1.5,
        "xtick.major.pad": 2, "ytick.major.pad": 2,
        "axes.labelpad": 2, "axes.titlepad": 3,
        "axes.spines.top": False, "axes.spines.right": False,
        "grid.color": "#DDDDDD", "grid.linewidth": .35,
        "lines.linewidth": .95, "lines.markersize": 2.5,
        "legend.frameon": False, "legend.borderaxespad": .25,
        "legend.handlelength": 1.15, "legend.handletextpad": .35,
        "legend.columnspacing": .65, "legend.labelspacing": .25,
        "pdf.fonttype": 42, "ps.fonttype": 42,
        "savefig.bbox": None, "savefig.facecolor": "white",
        "figure.facecolor": "white", "axes.facecolor": "white",
    })


METHOD_ORDER = [
    "defLET", "fLET-LocalTD", "fLET-GlobalTD", "fLET-DART",
    "fgLET-1L-Edge", "fgLET-1L-EdgeJob", "fgLET-Lyr-Edge",
    "fgLET-Lyr-EdgeJob", "fgLET-Joint-EdgeJob", "dart_edge", "dart_edgejob",
]
MAIN_ASPECT = 252.421 / 318.071
LAMBDA_ASPECT = 0.42
# Nest coincident hollow markers, keeping their centers at the observed values.
COINCIDENT_MARKER_AREAS = {
    "fgLET-1L-Edge": 49,
    "fgLET-Lyr-Edge": 16,
    "fgLET-1L-EdgeJob": 100,
    "fgLET-Lyr-EdgeJob": 64,
    "fgLET-Joint-EdgeJob": 12.25,
}


def save_figure(fig, out, name, generated):
    for suffix in ("pdf", "png"):
        path = out / "figures" / f"{name}.{suffix}"
        options = ({"metadata": {"CreationDate": None, "ModDate": None,
                    "Creator": "JSA figure style revision 2026-10-04 / Matplotlib"}}
                   if suffix == "pdf" else {"dpi": 300})
        fig.savefig(path, **options)
        generated.append(path)
    plt.close(fig)


def key_of(row):
    if " → " in row["method"]:
        return "dart_edgejob" if row["method"].endswith("-EdgeJob") else "dart_edge"
    return row["id"]


def legend_label(row, number):
    key = key_of(row)
    title = method_style(key)["label"]
    if key.startswith("dart_"):
        first, second = title.split(" → ")
        if row.get("first_stage_timed_out"):
            first += " †"
        title = first + " → " + second
    elif row.get("timed_out") or row["status"] == "construction-exceeds-1000s-budget":
        title += " †"
    if not row["valid"]:
        title += " ×"
    return f"{number}. {title}"


def plot_main(rows, out, generated):
    """Figure 12. Mark missing methods in the legend and omit their points."""
    configure()
    selected = [row for row in rows if row["lambda"] == "" or float(row["lambda"]) == 0]
    by_key = {key_of(row): row for row in selected}
    if len(selected) != len(METHOD_ORDER) or set(by_key) != set(METHOD_ORDER):
        raise ValueError("Expected one comparison row per WATERS method, including both λ=0 rows.")

    fig, ax = plt.subplots(figsize=(COLUMN_IN, COLUMN_IN * MAIN_ASPECT))
    fig.subplots_adjust(left=.14, right=.985, bottom=.385, top=.975)
    handles, groups = [], {}
    dagger_offsets = {"fLET-LocalTD": (3, 4), "fLET-GlobalTD": (-7, 7), "fLET-DART": (7, -5)}
    for number, key in enumerate(METHOD_ORDER, start=1):
        row = by_key[key]
        style = method_style(key)
        handles.append(Line2D(
            [], [], linestyle="", marker=style["marker"], color=style["color"],
            markerfacecolor="none", markeredgewidth=.8, markersize=3.8,
            label=legend_label(row, number),
        ))
        if not row["valid"]:
            continue
        x, y = float(row["mda_reduction_pct"]), float(row["td_reduction_pct"])
        groups.setdefault((round(x, 6), round(y, 6)), []).append(number)
        marker_size = COINCIDENT_MARKER_AREAS.get(
            key, 28 if style["marker"] == "*" else 21,
        )
        ax.scatter(
            [x], [y], edgecolors=style["color"], facecolors="none",
            marker=style["marker"], s=marker_size, linewidths=.85, zorder=3+number/10,
        )
        if key in dagger_offsets and row.get("timed_out"):
            ax.annotate("†", (x, y), xytext=dagger_offsets[key],
                        textcoords="offset points", fontsize=7, ha="center")
    for (x, y), ids in groups.items():
        if len(ids) > 1:
            ax.annotate(" / ".join(map(str, ids)), (x, y), xytext=(7, -10),
                        textcoords="offset points", fontsize=7)
    ax.set(xlabel="MDA reduction (%)", ylabel="TD reduction (%)")
    ax.xaxis.label.set_size(8)
    ax.yaxis.label.set_size(8)
    ax.tick_params(labelsize=7.5)
    ax.set_xticks([0, 2.5, 5, 7.5, 10, 12.5, 15], labels=["0", "2.5", "5", "7.5", "10", "12.5", "15"])
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.grid(True)
    ax.set_axisbelow(True)
    ax.margins(.12)

    # Matplotlib fills legend columns; transpose the handle sequence so the
    # visible rows follow the common baseline/1L/Lyr/Joint method order.
    order = (0, 3, 6, 1, 4, 7, 2, 5, 8)
    top = fig.legend(
        handles=[handles[index] for index in order], loc="upper center",
        bbox_to_anchor=(.5, .238), ncol=3, fontsize=6.5, frameon=False,
        handlelength=.75, handletextpad=.3, columnspacing=.35,
        borderpad=0, borderaxespad=0, labelspacing=.25,
    )
    fig.canvas.draw()
    top_bounds = top.get_window_extent(fig.canvas.get_renderer()).transformed(fig.transFigure.inverted())
    # The complete two-stage names occupy separate rows at readable size.
    fig.legend(
        handles=handles[9:], loc="upper center", bbox_to_anchor=(.5, top_bounds.y0-.012),
        ncol=1, fontsize=7, frameon=False, handlelength=.75, handletextpad=.3,
        borderpad=0, borderaxespad=0, labelspacing=.25,
    )
    save_figure(fig, out, "waters2019_main_td_mda", generated)


def plot_lambda(rows, out, generated):
    """Figure 13. Keep all measured guard settings and leave gaps for failed runs."""
    configure()
    rows = [r for r in rows if r["lambda"] != ""]
    td_bounds = [70, 100]
    mda_bounds = [0, 30]
    for r in rows:
        if r["valid"]:
            for metric, bounds in (("td_reduction_pct", td_bounds), ("mda_reduction_pct", mda_bounds)):
                value = float(r[metric])
                bounds[0] = min(bounds[0], 10 * math.floor(value / 10))
                bounds[1] = max(bounds[1], 10 * math.ceil(value / 10))
    span = max(y-x for x, y in (td_bounds, mda_bounds))
    td_bounds[1], mda_bounds[1] = td_bounds[0]+span, mda_bounds[0]+span
    fig, axes = plt.subplots(1, 2, figsize=(COLUMN_IN, COLUMN_IN * LAMBDA_ASPECT), sharey=True)
    # Use the compact 0.42 canvas ratio while reserving room for both
    # panels' inner TD/MDA tick columns. Complete names remain in the caption.
    fig.subplots_adjust(left=.13, right=.9, bottom=.205, top=.80, wspace=.46)
    for index, (ax, granularity) in enumerate(zip(axes, ("Edge", "EdgeJob"))):
        selected = sorted(
            (row for row in rows if row["method"].endswith("-"+granularity)),
            key=lambda row: float(row["lambda"]),
        )
        x = [float(row["lambda"]) for row in selected]
        if not x or len(set(x)) != len(x) or any(not 0 <= v <= 1 for v in x):
            raise ValueError(f"Invalid guard grid for {granularity}")
        td = [float(r["td_reduction_pct"]) if r["valid"] else math.nan for r in selected]
        mda = [float(r["mda_reduction_pct"]) if r["valid"] else math.nan for r in selected]
        right = ax.twinx()
        right.set_zorder(0)
        ax.set_zorder(1)
        ax.patch.set_visible(False)
        blue, = right.plot(
            x, mda, color=MDA_COLOR, linestyle="-", marker="o",
            linewidth=.7, markersize=1.5, markeredgewidth=.45,
            markerfacecolor=MDA_COLOR, label="MDA reduction", zorder=2,
        )
        orange, = ax.plot(
            x, td, color=TD_COLOR, linestyle="-", marker="s",
            linewidth=.7, markersize=1.5, markeredgewidth=.45,
            label="TD reduction", zorder=3,
        )
        ax.set_ylim(*td_bounds)
        ax.set_yticks(range(td_bounds[0], td_bounds[1]+1, 10))
        right.set_ylim(*mda_bounds)
        right.set_yticks(range(mda_bounds[0], mda_bounds[1]+1, 10))
        ax.set_xticks([0, .25, .5, .75, 1], labels=["0", "0.25", "0.5", "0.75", "1"])
        ax.tick_params(labelsize=7, pad=1.4, length=2)
        right.tick_params(labelsize=7, pad=1.4, length=2)
        ax.tick_params(axis="y", colors=TD_COLOR, left=True, labelleft=True,
                       right=False, labelright=False)
        right.tick_params(axis="y", colors=MDA_COLOR, right=True, labelright=True,
                          left=False, labelleft=False)
        ax.set_title(f"({'ab'[index]}) {granularity}", fontsize=7.5, pad=3)
        # Grids belong to the lower MDA axes. axisbelow on the upper TD axes
        # alone cannot put their grid behind a line on an earlier drawn twin.
        ax.grid(False)
        ax.set_axisbelow(True)
        right.xaxis.set_visible(True)
        right.tick_params(axis="x", bottom=False, top=False, labelbottom=False, labeltop=False)
        right.grid(True)
        right.set_axisbelow(True)
        right.spines["left"].set_visible(False)
        right.spines["right"].set_visible(True)
        right.spines["bottom"].set_visible(False)
        if index == 0:
            ax.set_ylabel("TD reduction (%)", fontsize=7.5, labelpad=2, color=TD_COLOR)
        else:
            right.set_ylabel("MDA reduction (%)", fontsize=7.5, labelpad=1, color=MDA_COLOR)
        metric_handles = [orange, blue]
        for j, row in enumerate(selected):
            if row["valid"] and row.get("timed_out"):
                ax.scatter(x[j], td[j], marker="x", color="black", s=12, zorder=10)
    fig.text(.5, .045, "MDA-guard relaxation λ", ha="center", va="center", fontsize=8)
    fig.legend(
        handles=metric_handles, loc="upper center", bbox_to_anchor=(.5, .98),
        ncol=2, fontsize=7, frameon=False, handlelength=2, columnspacing=1.2,
        borderaxespad=0, borderpad=0,
    )
    save_figure(fig, out, "waters2019_lambda_td_mda", generated)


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
    text+='A dagger in the comparison plot indicates a timeout at either stage. A cross next to a method indicates no valid result. Crosses in the guard sweep indicate stage-two timeouts. Missing values leave gaps in the curves.\n'
    (out/'WATERS2019_verified_rerun_report.md').write_text(text);generated.append(out/'WATERS2019_verified_rerun_report.md')
    w.write_json(out/'FIGURE_PROVENANCE.json',dict(config_hash=config['config_hash'],input_sha256=config['input_sha256'],
        records={r['id']:r.get('record_sha256') for r in rows},
        script=str(Path(__file__).resolve()),script_sha256=w.sha(__file__),
        files={str(p.relative_to(out)):w.sha(p) for p in generated}))
    return dict(terminal=terminal,expected=len(records),valid=valid,memory_valid=memory_valid,
                all_valid=terminal==valid==memory_valid==len(records) and not audit,
                validation_errors=audit,plots_generated=True)
