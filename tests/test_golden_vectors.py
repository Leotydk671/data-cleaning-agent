from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bench_p1a as B  # noqa: E402

from dq_core.ops import extract_number, impute  # noqa: E402

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
HEADER = json.loads((GOLDEN / "header.json").read_text(encoding="utf-8"))
TEAM = ROOT.parent / "数据污染与清理实验" / "数据污染与清理实验"


def load(name: str) -> pd.DataFrame:
    return pd.read_parquet(GOLDEN / HEADER["vectors"][name]["file"])


def whole(frame: pd.DataFrame) -> pd.Series:
    return pd.Series([True] * len(frame), index=frame.index)


def test_header_records_versions_and_hashes() -> None:
    assert HEADER["rows"] == 200
    assert HEADER["seed"] == 0
    assert HEADER["python"] and HEADER["pandas"] and HEADER["numpy"]
    for name, meta in HEADER["vectors"].items():
        path = GOLDEN / meta["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == meta["sha256"], name


def test_format_numeric_vector_matches_the_operator() -> None:
    vector = load("format_numeric")
    assert len(vector) == 200
    cell = pd.DataFrame({"value": vector["input"].tolist()}, dtype=object)
    extract_number(cell, {}, {"columns": ["value"]}, whole(cell))
    assert cell["value"].tolist() == vector["our_expected"].tolist()

    for row in vector.itertuples(index=False):
        if row.deviation:
            assert row.our_expected == row.input
        else:
            assert abs(float(row.our_expected) - float(row.team_expected)) < 1e-9


def test_format_categorical_vector_matches_the_host_pipeline(tmp_path: Path) -> None:
    vector = load("format_categorical")
    source = tmp_path / "vector.csv"
    pd.DataFrame({"value": vector["input"].tolist()}).to_csv(source, index=False, encoding="utf-8")
    result, _, _ = B.run_agent(source, tmp_path / "ws")
    assert result["value"].tolist() == vector["our_expected"].tolist()
    for row in vector.itertuples(index=False):
        if not row.deviation:
            assert row.our_expected == row.team_expected


def test_missing_numeric_vector_matches_the_operator() -> None:
    vector = load("missing_numeric")
    cell = pd.DataFrame({"value": vector["input"].tolist()}, dtype=object)
    impute(cell, {}, {"columns": ["value"], "method": "median"}, whole(cell))
    for row, got in zip(vector.itertuples(index=False), cell["value"].tolist()):
        assert abs(float(got) - float(row.team_expected)) < 1e-9


def test_missing_categorical_vector_matches_the_operator() -> None:
    vector = load("missing_categorical")
    cell = pd.DataFrame({"value": vector["input"].tolist()}, dtype=object)
    impute(cell, {}, {"columns": ["value"], "method": "mode"}, whole(cell))
    for row, got in zip(vector.itertuples(index=False), cell["value"].tolist()):
        if not row.deviation:
            assert got == row.team_expected


def _load_team_module():
    clean_path = TEAM / "scripts" / "clean.py"
    spec = importlib.util.spec_from_file_location("data_team_clean_full", clean_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(
    not (TEAM / "scripts" / "clean.py").exists() or not (TEAM / "data" / "adult" / "adult.data").exists(),
    reason="data-team package is not present in this checkout",
)
def test_full_adult_kernels_match_on_unambiguous_cases() -> None:
    sys.path.insert(0, str(TEAM / "scripts"))
    import load_data  # noqa: F401

    team = _load_team_module()
    full, _ = load_data.load_adult_split()
    numeric = ["age", "fnlwgt", "education-num", "capital-gain", "capital-loss", "hours-per-week"]
    categorical = ["workclass", "education", "sex"]

    polluted = full.copy()
    for column in numeric:
        polluted[column] = polluted[column].astype(str) + " 单位"
    expected = team.recover_numeric_text(polluted, numeric)
    for column in numeric:
        cell = pd.DataFrame({"value": polluted[column].tolist()}, dtype=object)
        extract_number(cell, {}, {"columns": ["value"]}, whole(cell))
        left = pd.to_numeric(cell["value"], errors="coerce").to_numpy(dtype=float)
        right = pd.to_numeric(expected[column], errors="coerce").to_numpy(dtype=float)
        assert np.allclose(left, right, rtol=1e-9, atol=1e-12, equal_nan=True), column

    missing_numeric = full.copy()
    rng = np.random.default_rng(0)
    for column in ["age", "hours-per-week"]:
        missing_numeric.loc[rng.choice(len(missing_numeric), size=200, replace=False), column] = np.nan
    expected_fill = team._fill_numeric(missing_numeric, ["age", "hours-per-week"])[0]
    for column in ["age", "hours-per-week"]:
        cell = pd.DataFrame({"value": missing_numeric[column].astype(object).tolist()}, dtype=object)
        impute(cell, {}, {"columns": ["value"], "method": "median"}, whole(cell))
        left = pd.to_numeric(cell["value"], errors="coerce").to_numpy(dtype=float)
        right = pd.to_numeric(expected_fill[column], errors="coerce").to_numpy(dtype=float)
        assert np.allclose(left, right, rtol=1e-9, atol=1e-12, equal_nan=True), column

    missing_categorical = full.copy()
    for column in categorical:
        missing_categorical.loc[rng.choice(len(missing_categorical), size=200, replace=False), column] = np.nan
    expected_cat = team._fill_categorical(missing_categorical, categorical)
    for column in categorical:
        cell = pd.DataFrame({"value": missing_categorical[column].astype(object).tolist()}, dtype=object)
        impute(cell, {}, {"columns": ["value"], "method": "mode"}, whole(cell))
        assert cell["value"].tolist() == expected_cat[column].tolist(), column