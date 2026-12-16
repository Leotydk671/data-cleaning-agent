#!/usr/bin/env python3
"""Build a fixed behaviour-only shadow table from the data team's pollution code.

This script does not clean, evaluate, or write anything into the dq workspace.
It only constructs a deterministic CSV and a manifest that records the exact
inputs and versions used to build it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_data_team_root(explicit: str | None) -> Path:
    repo = Path(__file__).resolve().parents[1]
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend([
        repo.parent / "数据污染与清理实验" / "数据污染与清理实验",
        repo / "数据污染与清理实验" / "数据污染与清理实验",
    ])
    for candidate in candidates:
        root = candidate.expanduser().resolve()
        if (root / "scripts" / "load_data.py").is_file() and (root / "scripts" / "pollute.py").is_file():
            return root
    raise SystemExit(
        "data-team root not found. Pass --data-team-root pointing at the folder "
        "that contains scripts/load_data.py and scripts/pollute.py."
    )


def suite_methods(pollute_module, suite_name: str) -> tuple[str, ...]:
    for name, methods in pollute_module.SUITES:
        if name == suite_name:
            return tuple(methods)
    available = ", ".join(name for name, _methods in pollute_module.SUITES)
    raise SystemExit(f"suite not found: {suite_name}. Available: {available}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-team-root", help="folder containing scripts/load_data.py and pollute.py")
    parser.add_argument("--out-dir", default=".tmp/shadow-adult-01", help="output directory")
    parser.add_argument("--suite", default="四种不放大", help="pollution suite name")
    parser.add_argument("--sample-rows", type=int, default=None, help="optional clean-row sample before pollution")
    args = parser.parse_args()

    data_team_root = find_data_team_root(args.data_team_root)
    scripts = data_team_root / "scripts"
    sys.path.insert(0, str(scripts))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        import load_data
        import pollute

    if load_data.RANDOM_STATE != 0:
        raise SystemExit(f"data-team RANDOM_STATE is {load_data.RANDOM_STATE}, expected 0")

    spec = load_data.DATASETS["adult"]
    train, test = load_data.load_adult_split()
    if args.sample_rows is not None:
        if args.sample_rows < 1 or args.sample_rows > len(train):
            raise SystemExit(f"--sample-rows must be between 1 and {len(train)}")
        source = train.sample(n=args.sample_rows, random_state=load_data.RANDOM_STATE).reset_index(drop=True)
    else:
        source = train

    methods = suite_methods(pollute, args.suite)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        polluted = pollute.apply_configured(source, spec, methods)

    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = (Path(__file__).resolve().parents[1] / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "input.csv"
    csv_path.write_text("", encoding="utf-8")
    polluted.to_csv(csv_path, index=False, encoding="utf-8", na_rep="", lineterminator="\n")

    numeric_unparseable = {
        column: int(pd.to_numeric(polluted[column], errors="coerce").isna().sum())
        for column in spec["numeric"]
    }
    input_summary = {
        "null_cells": int(polluted.isna().sum().sum()),
        "exact_duplicate_rows": int(polluted.duplicated().sum()),
        "numeric_unparseable_cells": numeric_unparseable,
        "nulls_by_column": {column: int(polluted[column].isna().sum()) for column in polluted.columns},
        "income_counts": {str(key): int(value) for key, value in polluted["income"].value_counts(dropna=False).items()},
    }

    manifest = {
        "schema_version": 1,
        "purpose": "behaviour-only shadow; not a quality evaluation",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": "adult",
        "split": "train",
        "data_team_root": str(data_team_root),
        "suite": args.suite,
        "methods": list(methods),
        "seed": load_data.RANDOM_STATE,
        "source_rows": int(len(source)),
        "source_columns": list(source.columns),
        "polluted_rows": int(len(polluted)),
        "polluted_columns": list(polluted.columns),
        "sample_rows": args.sample_rows,
        "protected_columns": ["income"],
        "input_summary": input_summary,
        "output_csv": str(csv_path),
        "output_sha256": sha256_file(csv_path),
        "source_files": {
            "load_data.py": sha256_file(scripts / "load_data.py"),
            "pollute.py": sha256_file(scripts / "pollute.py"),
            "adult.data": sha256_file(data_team_root / "data" / "adult" / "adult.data"),
            "adult.test": sha256_file(data_team_root / "data" / "adult" / "adult.test"),
        },
        "versions": {
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "numpy": np.__version__,
        },
        "known_limits": [
            "no external _rid or origin_id is present",
            "noise and relabel are not treated as repair targets",
            "behaviour can be observed; cleaning quality cannot be scored from this table alone",
        ],
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "csv": str(csv_path),
        "manifest": str(manifest_path),
        "source_rows": len(source),
        "polluted_rows": len(polluted),
        "columns": len(polluted.columns),
        "output_sha256": manifest["output_sha256"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())