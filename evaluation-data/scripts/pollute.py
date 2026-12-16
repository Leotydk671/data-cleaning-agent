"""给四份数据施加污染。不训练模型，也不改 data/ 里的原始文件。

    conda activate ml
    python scripts/pollute.py

分类和聚类脚本会导入本文件。随机种子是 0。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from load_data import DATA, DATASETS, RANDOM_STATE, ROOT

OUT = ROOT / "outputs" / "v3"

METHOD_ORDER = ("magnify", "noise", "duplicate", "relabel", "missing", "format")
METHOD_NAMES = {
    "magnify": "放大行",
    "noise": "加噪声",
    "duplicate": "重复行",
    "relabel": "改标签",
    "missing": "缺失值",
    "format": "格式不一致",
}
METHOD_DEFAULTS = {
    "magnify": {"ratio": 0.02, "factor": 40.0},
    "noise": {"ratio": 1.0, "scale": 1.0},
    "duplicate": {"ratio": 0.30},
    "relabel": {"ratio": 0.10},
    "missing": {"ratio": 0.05},
    "format": {"ratio": 0.05},
}
SUITES = (
    ("只放大行", ("magnify",)),
    ("只加噪声", ("noise",)),
    ("只重复行", ("duplicate",)),
    ("只改标签", ("relabel",)),
    ("只缺失值", ("missing",)),
    ("只格式不一致", ("format",)),
    ("放大行+噪声", ("magnify", "noise")),
    ("重复行+改标签", ("duplicate", "relabel")),
    ("缺失值+格式不一致", ("missing", "format")),
    ("噪声+改标签", ("noise", "relabel")),
    ("四种改数值", ("magnify", "noise", "missing", "format")),
    ("四种不放大", ("duplicate", "relabel", "missing", "format")),
    ("六种都加", METHOD_ORDER),
)

def pollution_count(n_rows: int, ratio: float) -> int:
    return max(1, int(round(n_rows * ratio)))


def add_magnified_rows(df: pd.DataFrame, numeric: list[str], n_rows: int, factor: float) -> pd.DataFrame:
    rng = np.random.default_rng(RANDOM_STATE)
    picked = rng.choice(len(df), size=n_rows, replace=False)
    extra = df.iloc[picked].copy()
    extra[numeric] = extra[numeric].astype(float) * factor
    return pd.concat([df, extra], ignore_index=True)


def add_noise_rows(
    df: pd.DataFrame,
    numeric: list[str],
    n_rows: int,
    reference_std: dict[str, float],
    scale: float = 1.0,
) -> pd.DataFrame:
    rng = np.random.default_rng(RANDOM_STATE)
    out = df.copy()
    positions = rng.choice(len(out), size=min(n_rows, len(out)), replace=False)
    for column in numeric:
        column_scale = reference_std[column]
        if column_scale < 1e-12:
            continue
        values = pd.to_numeric(out[column], errors="coerce").to_numpy(dtype=float)
        values[positions] = values[positions] + rng.normal(0, scale * column_scale, size=len(positions))
        out[column] = values
    return out


def _cell_indices(n_rows: int, n_columns: int, ratio: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    total = n_rows * n_columns
    n_cells = min(total, max(1, int(round(total * ratio))))
    chosen = rng.choice(total, size=n_cells, replace=False)
    return chosen // n_columns, chosen % n_columns


def add_missing_cells(df: pd.DataFrame, columns: list[str], ratio: float) -> pd.DataFrame:
    if not columns:
        return df.copy()
    rng = np.random.default_rng(RANDOM_STATE)
    out = df.copy()
    row_index, column_index = _cell_indices(len(out), len(columns), ratio, rng)
    positions = [out.columns.get_loc(column) for column in columns]
    for row, column in zip(row_index, column_index):
        out.iat[int(row), positions[int(column)]] = np.nan
    return out


def add_format_cells(df: pd.DataFrame, numeric: list[str], categorical: list[str], ratio: float) -> pd.DataFrame:
    rng = np.random.default_rng(RANDOM_STATE)
    out = df.copy()
    if numeric:
        row_index, column_index = _cell_indices(len(out), len(numeric), ratio, rng)
        positions = [out.columns.get_loc(column) for column in numeric]
        for row, column in zip(row_index, column_index):
            value = out.iat[int(row), positions[int(column)]]
            out.iat[int(row), positions[int(column)]] = f"{value} 单位"
    if categorical:
        row_index, column_index = _cell_indices(len(out), len(categorical), ratio, rng)
        positions = [out.columns.get_loc(column) for column in categorical]
        for row, column in zip(row_index, column_index):
            text = str(out.iat[int(row), positions[int(column)]]).strip()
            out.iat[int(row), positions[int(column)]] = (text[:1].lower() + text[1:] + " ") if text else "?"
    return out


def add_duplicate_rows(df: pd.DataFrame, n_rows: int) -> pd.DataFrame:
    rng = np.random.default_rng(RANDOM_STATE)
    picked = rng.choice(len(df), size=min(n_rows, len(df)), replace=False)
    return pd.concat([df, df.iloc[picked]], ignore_index=True)


def corrupt_labels(df: pd.DataFrame, label: str, n_rows: int) -> pd.DataFrame:
    out = df.reset_index(drop=True).copy()
    out[label] = out[label].astype(str)
    classes = out[label].unique().tolist()
    rng = np.random.default_rng(RANDOM_STATE)
    positions = rng.choice(len(out), size=min(n_rows, len(out)), replace=False)
    for pos in positions:
        current = out.at[pos, label]
        options = [item for item in classes if item != current]
        out.at[pos, label] = str(rng.choice(options))
    return out


def apply_configured(df: pd.DataFrame, spec: dict, methods: tuple[str, ...]) -> pd.DataFrame:
    """按 METHOD_DEFAULTS 污染。几种方法的比例互不影响，异常值固定为 2%。"""
    numeric = spec["numeric"]
    categorical = spec["categorical"]
    reference_std = {
        column: float(pd.to_numeric(df[column], errors="coerce").std(ddof=0)) for column in numeric
    }
    out = df.copy()
    original_rows = len(df)
    for method in METHOD_ORDER:
        if method not in methods:
            continue
        config = METHOD_DEFAULTS[method]
        count = pollution_count(original_rows, config["ratio"])
        if method == "magnify":
            out = add_magnified_rows(out, numeric, count, config["factor"])
        elif method == "noise":
            out = add_noise_rows(out, numeric, count, reference_std, config["scale"])
        elif method == "duplicate":
            out = add_duplicate_rows(out, count)
        elif method == "relabel":
            out = corrupt_labels(out, spec["label"], count)
        elif method == "missing":
            out = add_missing_cells(out, numeric + categorical, config["ratio"])
        elif method == "format":
            out = add_format_cells(out, numeric, categorical, config["ratio"])
    return out


def readable_table(table: pd.DataFrame, numeric: list[str], categorical: list[str]) -> pd.DataFrame:
    """不能解析的数值填 0，空类别填「缺失」。这是为了让模型能运行，不是清洗。"""
    out = table.copy()
    for column in numeric:
        out[column] = pd.to_numeric(out[column], errors="coerce").fillna(0.0)
    for column in categorical:
        out[column] = out[column].where(out[column].notna(), "缺失").astype(str)
        out[column] = out[column].replace({"": "缺失", "nan": "缺失"})
    return out


def polluted_versions(frame: pd.DataFrame, spec: dict):
    yield "原始", frame
    for name, methods in SUITES:
        yield name, apply_configured(frame, spec, methods)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    print("默认参数：")
    for key in METHOD_ORDER:
        print(f"  {METHOD_NAMES[key]:8} {METHOD_DEFAULTS[key]}")
    for key, spec in DATASETS.items():
        original = spec["load"]()
        print(f"\n{spec['名称']} 原始 {len(original)} 行")
        for version_name, table in polluted_versions(original, spec):
            numeric_bad = 0
            for column in spec["numeric"]:
                numeric_bad += int(pd.to_numeric(table[column], errors="coerce").isna().sum())
            rows.append(
                {
                    "数据": spec["名称"],
                    "版本": version_name,
                    "行数": len(table),
                    "无法解析的数值格子": numeric_bad,
                }
            )
            print(f"  {version_name:16} 行数 {len(table):6d}  无法解析的数值格子 {numeric_bad}")
    path = OUT / "pollution_summary.csv"
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")
    print(f"\n摘要：{path}")


if __name__ == "__main__":
    main()
