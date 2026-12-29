"""Shared synthetic plotting styles and plot geometry checks."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("MPLCONFIGDIR", str(Path(__file__).resolve().parents[1] / ".mplconfig"))


import matplotlib as mpl
from matplotlib.text import Text

ROOT = Path(__file__).resolve().parent.parent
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
ALIASES = {
    "flet_local": "fLET-LocalTD", "flet_global": "fLET-GlobalTD",
    "flet_dart": "fLET-DART", "default_edge": "fgLET-Lyr-Edge",
    "default_edgejob": "fgLET-Lyr-EdgeJob", "joint": "fgLET-Joint-EdgeJob",
    "lyr": "fgLET-Lyr-EdgeJob", "LET": "defLET", "Default LET": "defLET",
    "fLET-localTD": "fLET-LocalTD", "fLET-globalTD": "fLET-GlobalTD",
    "1L-Edge": "fgLET-1L-Edge", "1L-EdgeJob": "fgLET-1L-EdgeJob",
    "Layered-Edge": "fgLET-Lyr-Edge", "Layered-EdgeJob": "fgLET-Lyr-EdgeJob",
    "fLET-DART → fgLET-Lyr-Edge": "dart_edge",
    "fLET-DART → fgLET-Lyr-EdgeJob": "dart_edgejob",
    "DART+Layered-Edge": "dart_edge", "DART+Layered-EdgeJob": "dart_edgejob",
}


def method_style(key):
    color, marker, label = METHODS[ALIASES.get(key, key)]
    return {"color": color, "marker": marker, "label": label}


def configure():
    mpl.rcParams.update({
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


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(fig, outstem):
    """Export without cropping; record visible text sizes and page-bound checks."""
    outstem = Path(outstem)
    outstem.parent.mkdir(parents=True, exist_ok=True)
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    width, height = fig.bbox.width, fig.bbox.height
    text_records, overflow = [], []
    for item in fig.findobj(Text):
        if not item.get_visible() or not item.get_text().strip():
            continue
        box = item.get_window_extent(renderer)
        record = {"text": item.get_text(), "size_pt": item.get_fontsize()}
        text_records.append(record)
        if box.x0 < -1 or box.y0 < -1 or box.x1 > width+1 or box.y1 > height+1:
            overflow.append({**record, "bbox_px": list(box.bounds)})
    if overflow:
        raise ValueError(f"Text outside figure canvas for {outstem.name}: {overflow}")
    with mpl.rc_context({"savefig.bbox": None}):
        fig.savefig(outstem.with_suffix(".pdf"), metadata={
            "CreationDate": None, "ModDate": None,
            "Creator": "JSA figure style revision 2026-10-04 / Matplotlib",
        })
        fig.savefig(outstem.with_suffix(".png"), dpi=300)
    record = {
        "figure": outstem.name, "figure_size_in": list(fig.get_size_inches()),
        "column_width_in": COLUMN_IN, "font_family": "DejaVu Sans",
        "pdf_fonttype": 42, "outside_canvas_text": overflow,
        "axes_bounds_pt": [
            {"bounds": [float(v * 72) for v in (
                ax.get_position().x0 * fig.get_figwidth(),
                ax.get_position().y0 * fig.get_figheight(),
                ax.get_position().width * fig.get_figwidth(),
                ax.get_position().height * fig.get_figheight())],
             "xlabel": ax.get_xlabel(), "ylabel": ax.get_ylabel(),
             "zorder": ax.get_zorder(), "axisbelow": ax.get_axisbelow()}
            for ax in fig.axes],
        "visible_text": text_records,
        "outputs_sha256": {ext: sha(outstem.with_suffix(ext)) for ext in (".pdf", ".png")},
    }
    outstem.with_suffix(".rendering.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2)+"\n")
    return record
