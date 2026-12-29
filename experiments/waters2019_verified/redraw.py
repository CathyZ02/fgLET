#!/usr/bin/env python3
"""Render Figures 12 and 13 from WATERS CSV results without a solver."""
import argparse
import csv
from pathlib import Path
import shutil
import tempfile
import plot


def read_rows(path):
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        for key in ("valid", "timed_out", "first_stage_timed_out"):
            if row[key] not in ("True", "False", ""):
                raise ValueError(f"Invalid boolean in {path} for {key}")
            row[key] = row[key] == "True"
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--data-dir", type=Path, help="Run directory containing all_results.csv")
    inputs.add_argument("--main-csv", type=Path, help="Separate Figure 12 comparison table")
    parser.add_argument("--lambda-csv", type=Path, help="Separate Figure 13 guard sweep table")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.main_csv) != bool(args.lambda_csv):
        parser.error("Use --main-csv and --lambda-csv together")
    if args.data_dir:
        main_rows = guard_rows = read_rows(args.data_dir / "all_results.csv")
    else:
        main_rows = read_rows(args.main_csv)
        guard_rows = read_rows(args.lambda_csv)
    with tempfile.TemporaryDirectory(prefix="waters-render-") as tmp:
        root = Path(tmp)
        (root / "figures").mkdir()
        generated = []
        plot.plot_main(main_rows, root, generated)
        plot.plot_lambda(guard_rows, root, generated)
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for path in generated:
            shutil.copy2(path, args.out_dir / path.name)
    print(f"Figures 12 and 13 written to {args.out_dir}")


if __name__ == "__main__":
    main()
