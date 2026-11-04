from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd


def load_bench():
    path = Path(__file__).resolve().parents[1] / "scripts" / "bench_p1b.py"
    spec = importlib.util.spec_from_file_location("bench_p1b_for_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def frame(rows: list[tuple[int, str, str, str]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["_rid", "cat", "x", "y"]).astype({"_rid": "int64"})


def test_ceiling_counts_only_rows_the_current_detectors_can_identify() -> None:
    bench = load_bench()
    clean = frame([(1, "a", "1", "2"), (2, "b", "3", "4")])
    dirty = frame(
        [
            (1, "a", "1", "2"),
            (2, "b", "3", "4"),
            (3, "a", "1", "2"),
            (4, "a", "40", "80"),
            (5, "b", "999", "888"),
        ]
    )
    result = frame([(1, "a", "1", "2"), (2, "b", "3", "4"), (5, "b", "999", "888")])

    report = bench.grade(clean, dirty, result)

    assert report["appended"] == 3
    assert report["identifiability"]["exact_duplicate_appended"] == 1
    assert report["identifiability"]["scaled_duplicate_appended"] == 1
    assert report["identifiability"]["identifiable_appended"] == 2
    assert report["identifiability"]["unidentifiable_appended"] == 1
    assert report["identifiability"]["ceiling_recall"] == 0.666667
    assert report["removed_identifiable"] == 2
    assert report["recall_vs_ceiling"] == 1.0
    assert report["over_deleted"] == 0