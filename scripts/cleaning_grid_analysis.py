"""Reproducible 4-dataset cleaning-grid supplement.

Reuses the legacy data-team pollution/cleaning/model functions without changing
their algorithms. It adds multi-seed fixed-cleaning grids, a labelled 4-level
composite contamination scan, SLink for seed 0, summaries and report figures.

It evaluates the legacy fixed baseline ``clean.clean_table``. It is NOT modern
Agent cleaning.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
from importlib.metadata import version
from pathlib import Path
import platform
import sys
import time
import warnings

os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
BUNDLED_TEAM = Path(__file__).resolve().parents[1] / "evaluation-data"
TEAM = BUNDLED_TEAM if BUNDLED_TEAM.is_dir() else ROOT / "数据污染与清理实验" / "数据污染与清理实验"
SCRIPTS = TEAM / "scripts"
sys.path.insert(0, str(SCRIPTS))

import classify_and_plot
import clean
import cluster_and_plot
import load_data
import pollute

DATASET_KEYS = ("adult", "landsat", "drybean", "pendigits")
SEEDS = (0, 1, 2)
SLINK_DATASETS = ("landsat", "drybean", "pendigits")
SLINK_SEEDS = (0,)
CLUSTER_METHODS = {"KMeans": "K均值", "BisectingKMeans": "二分K均值", "SLink": "单链路", "DBSCAN": "DBSCAN"}
CLASSIFIER_MODELS = {"LogisticRegression": "逻辑回归", "DecisionTree": "决策树", "KNN": "K近邻", "GaussianNB": "朴素贝叶斯"}
MODEL_ID_BY_CN = {value: key for key, value in CLASSIFIER_MODELS.items()}
INTENSITY_LEVELS = (
    ("L1", "1档（轻度）", 0.25, 20.0, 0.50),
    ("L2", "2档（中轻）", 0.50, 30.0, 0.75),
    ("L3", "3档（中度）", 1.00, 40.0, 1.00),
    ("L4", "4档（重度）", 2.00, 60.0, 1.50),
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_csv(frame: pd.DataFrame, path: Path) -> None:
    frame.to_csv(path, index=False, encoding="utf-8", lineterminator="\n")


def write_json(data: dict, path: Path) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@contextlib.contextmanager
def pollution_context(seed: int, defaults: dict | None = None):
    old_seed = pollute.RANDOM_STATE
    old_defaults = pollute.METHOD_DEFAULTS
    pollute.RANDOM_STATE = int(seed)
    if defaults is not None:
        pollute.METHOD_DEFAULTS = defaults
    try:
        yield
    finally:
        pollute.RANDOM_STATE = old_seed
        pollute.METHOD_DEFAULTS = old_defaults


def intensity_defaults() -> list[dict]:
    base = pollute.METHOD_DEFAULTS
    levels = []
    for code, label, multiplier, magnify_factor, noise_scale in INTENSITY_LEVELS:
        defaults = {
            "magnify": {"ratio": base["magnify"]["ratio"] * multiplier, "factor": magnify_factor},
            "noise": {"ratio": min(1.0, base["noise"]["ratio"] * multiplier), "scale": noise_scale},
            "duplicate": {"ratio": base["duplicate"]["ratio"] * multiplier},
            "relabel": {"ratio": base["relabel"]["ratio"] * multiplier},
            "missing": {"ratio": base["missing"]["ratio"] * multiplier},
            "format": {"ratio": base["format"]["ratio"] * multiplier},
        }
        levels.append({
            "code": code,
            "label": label,
            "rate_multiplier": multiplier,
            "magnify_factor": magnify_factor,
            "noise_scale": noise_scale,
            "defaults": defaults,
        })
    if levels[2]["defaults"] != base:
        raise ValueError("L3 must equal the documented default six-method pollution.")
    return levels


def quality_record(table: pd.DataFrame, spec: dict) -> dict:
    numeric = spec["numeric"]
    categorical = spec["categorical"]
    numeric_frame = table[numeric].apply(pd.to_numeric, errors="coerce")
    numeric_cells = max(1, len(table) * len(numeric))
    unparseable = int(numeric_frame.isna().sum().sum())
    sentinel_cells = 0
    for column in categorical:
        sentinel_cells += int((table[column].astype(str).str.strip() == "?").sum())
    missing_cells = int(table.isna().sum().sum())
    duplicate_rows = int(table.duplicated().sum())
    return {
        "rows": int(len(table)),
        "columns": int(table.shape[1]),
        "missing_cells": missing_cells,
        "missing_rate": float(missing_cells / max(1, table.size)),
        "numeric_unparseable_cells": unparseable,
        "numeric_parse_rate": float(1.0 - unparseable / numeric_cells),
        "exact_duplicate_rows": duplicate_rows,
        "duplicate_rate": float(duplicate_rows / max(1, len(table))),
        "question_mark_cells": sentinel_cells,
    }


def cluster_method_ids(dataset_key: str, seed: int) -> list[str]:
    methods = ["KMeans", "BisectingKMeans"]
    if dataset_key in cluster_and_plot.DISTANCE_DATASETS:
        methods.append("DBSCAN")
    if dataset_key in SLINK_DATASETS and seed in SLINK_SEEDS:
        methods.append("SLink")
    return methods


def classifier_model_ids(dataset_key: str) -> list[str]:
    return [MODEL_ID_BY_CN[name] for name in classify_and_plot.MODEL_BY_DATASET[dataset_key]]


def raw_versions(frame: pd.DataFrame, spec: dict, experiment: str, seed: int):
    if experiment == "suites":
        yield "original", "原始", frame.copy()
        with pollution_context(seed):
            for version_name, methods in pollute.SUITES:
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message="Setting an item of incompatible dtype")
                    polluted = pollute.apply_configured(frame, spec, methods)
                yield version_name, version_name, polluted
        return
    if experiment == "intensity":
        for level in intensity_defaults():
            with pollution_context(seed, level["defaults"]):
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message="Setting an item of incompatible dtype")
                    polluted = pollute.apply_configured(frame, spec, pollute.METHOD_ORDER)
            yield level["code"], level["label"], polluted
        return
    raise ValueError(experiment)


def prepared_versions(frame: pd.DataFrame, spec: dict, experiment: str, seed: int):
    numeric, categorical = spec["numeric"], spec["categorical"]
    for code, label, raw in raw_versions(frame, spec, experiment, seed):
        readable = pollute.readable_table(raw, numeric, categorical)
        cleaned, _ = clean.clean_table(raw, numeric, categorical)
        yield code, label, "uncleaned", readable, raw
        yield code, label, "fixed_cleaned", cleaned, cleaned


def run_clustering(frame: pd.DataFrame, spec: dict, dataset_key: str, seed: int):
    records = []
    quality = []
    methods = cluster_method_ids(dataset_key, seed)
    for experiment in ("suites", "intensity"):
        for version, label, stage, table, quality_table in prepared_versions(frame, spec, experiment, seed):
            q = quality_record(quality_table, spec)
            quality.append({
                "dataset_key": dataset_key, "dataset_name": spec["名称"], "seed": seed,
                "experiment": experiment, "version": version, "version_label": label,
                "stage": stage, **q,
            })
            matrix = cluster_and_plot.feature_matrix(table, spec["numeric"], spec["categorical"])
            truth = table[spec["label"]].astype(str).to_numpy()
            for method in methods:
                started = time.perf_counter()
                labels = cluster_and_plot.fit_labels(matrix, spec["k"], CLUSTER_METHODS[method], dataset_key)
                elapsed = round(time.perf_counter() - started, 4)
                clustered = labels[labels >= 0]
                records.append({
                    "dataset_key": dataset_key, "dataset_name": spec["名称"], "seed": seed,
                    "experiment": experiment, "version": version, "version_label": label,
                    "stage": stage, "method": method, "rows": int(len(table)),
                    "ari": float(cluster_and_plot.adjusted_rand_score(truth, labels)),
                    "nmi": float(cluster_and_plot.normalized_mutual_info_score(truth, labels)),
                    "clusters": int(len(np.unique(clustered))) if len(clustered) else 0,
                    "noise_ratio": float(np.mean(labels < 0)),
                    "fit_seconds": elapsed,
                })
            print(f"[{dataset_key} seed={seed}] cluster {experiment}/{version}/{stage} done", flush=True)
    return records, quality


def run_classification(train: pd.DataFrame, test: pd.DataFrame, spec: dict, dataset_key: str, seed: int):
    numeric, categorical = spec["numeric"], spec["categorical"]
    readable_test = pollute.readable_table(test, numeric, categorical)
    expected = readable_test[spec["label"]].astype(str).to_numpy()
    models = classifier_model_ids(dataset_key)
    records = []
    for experiment in ("suites", "intensity"):
        for version, label, stage, table, _ in prepared_versions(train, spec, experiment, seed):
            train_x, test_x = classify_and_plot.design_matrix(table, readable_test, numeric, categorical)
            target = table[spec["label"]].astype(str).to_numpy()
            for model_id in models:
                started = time.perf_counter()
                model = classify_and_plot.make_model(CLASSIFIER_MODELS[model_id])
                model.fit(train_x, target)
                elapsed = round(time.perf_counter() - started, 4)
                scores = classify_and_plot.evaluate(model, test_x, expected, spec["label"])
                records.append({
                    "dataset_key": dataset_key, "dataset_name": spec["名称"], "seed": seed,
                    "experiment": experiment, "version": version, "version_label": label,
                    "stage": stage, "model": model_id, "train_rows": int(len(table)),
                    "accuracy": float(scores["准确率"]), "macro_f1": float(scores["宏平均F1"]),
                    "positive_f1": float(scores["正类F1"]) if pd.notna(scores["正类F1"]) else float("nan"),
                    "roc_auc": float(scores["ROC_AUC"]) if pd.notna(scores["ROC_AUC"]) else float("nan"),
                    "fit_seconds": elapsed,
                })
        print(f"[{dataset_key} seed={seed}] classification {experiment} done", flush=True)
    return records


def run_part(out_dir: Path, dataset_key: str, seed: int) -> None:
    started = time.perf_counter()
    parts = out_dir / "parts"
    parts.mkdir(parents=True, exist_ok=True)
    spec = load_data.DATASETS[dataset_key]
    frame = spec["load"]()
    train, test = spec["split"]()
    cluster_records, quality_records = run_clustering(frame, spec, dataset_key, seed)
    class_records = run_classification(train, test, spec, dataset_key, seed)
    write_csv(pd.DataFrame(cluster_records), parts / f"clustering_{dataset_key}_{seed}.csv")
    write_csv(pd.DataFrame(class_records), parts / f"classification_{dataset_key}_{seed}.csv")
    write_csv(pd.DataFrame(quality_records), parts / f"quality_{dataset_key}_{seed}.csv")
    meta = {
        "dataset_key": dataset_key, "seed": seed, "elapsed_seconds": round(time.perf_counter() - started, 2),
        "clustering_rows": len(cluster_records), "classification_rows": len(class_records),
        "quality_rows": len(quality_records),
        "cluster_methods": cluster_method_ids(dataset_key, seed),
        "classifier_models": classifier_model_ids(dataset_key),
    }
    write_json(meta, parts / f"meta_{dataset_key}_{seed}.json")
    print(f"[{dataset_key} seed={seed}] PART DONE in {meta['elapsed_seconds']}s", flush=True)


def per_seed_effects(frame: pd.DataFrame, metric: str) -> pd.DataFrame:
    run_cols = ["dataset_key", "dataset_name", "experiment", "version", "version_label", "method", "seed"]
    pivot = frame.pivot_table(index=run_cols, columns="stage", values=metric, aggfunc="first").reset_index()
    pivot = pivot.rename(columns={"uncleaned": "metric_uncleaned", "fixed_cleaned": "metric_cleaned"})
    original = frame[
        (frame["experiment"] == "suites") & (frame["version"] == "original") & (frame["stage"] == "uncleaned")
    ][["dataset_key", "seed", "method", metric]].rename(columns={metric: "metric_original"})
    out = pivot.merge(original, on=["dataset_key", "seed", "method"], how="left", validate="many_to_one")
    if out["metric_original"].isna().any():
        raise ValueError("Missing original baseline for some seeded rows.")
    out["delta_uncleaned_vs_original"] = out["metric_uncleaned"] - out["metric_original"]
    out["delta_cleaned_vs_original"] = out["metric_cleaned"] - out["metric_original"]
    out["cleaning_gain"] = out["metric_cleaned"] - out["metric_uncleaned"]
    return out


def sample_sd(series: pd.Series) -> float:
    return float(series.std(ddof=1)) if len(series) > 1 else float("nan")


def summarize_effects(per_seed: pd.DataFrame, metric_name: str) -> pd.DataFrame:
    group_cols = ["dataset_key", "dataset_name", "experiment", "version", "version_label", "method"]
    grouped = per_seed.groupby(group_cols, sort=False)
    summary = pd.DataFrame({
        "metric": metric_name,
        "n_seeds": grouped["seed"].nunique(),
        "mean_original": grouped["metric_original"].mean(),
        "sd_original": grouped["metric_original"].apply(sample_sd),
        "mean_uncleaned": grouped["metric_uncleaned"].mean(),
        "sd_uncleaned": grouped["metric_uncleaned"].apply(sample_sd),
        "mean_cleaned": grouped["metric_cleaned"].mean(),
        "sd_cleaned": grouped["metric_cleaned"].apply(sample_sd),
        "mean_delta_uncleaned": grouped["delta_uncleaned_vs_original"].mean(),
        "sd_delta_uncleaned": grouped["delta_uncleaned_vs_original"].apply(sample_sd),
        "mean_delta_cleaned": grouped["delta_cleaned_vs_original"].mean(),
        "sd_delta_cleaned": grouped["delta_cleaned_vs_original"].apply(sample_sd),
        "mean_cleaning_gain": grouped["cleaning_gain"].mean(),
        "sd_cleaning_gain": grouped["cleaning_gain"].apply(sample_sd),
    }).reset_index()
    return summary


def analyze_metrics(frame: pd.DataFrame, metrics: tuple[str, ...]):
    per_seed_parts = []
    summary_parts = []
    per_seed_map = {}
    for metric in metrics:
        if frame[metric].notna().sum() == 0:
            continue
        per_seed = per_seed_effects(frame, metric)
        per_seed.insert(0, "metric", metric)
        per_seed_map[metric] = per_seed
        per_seed_parts.append(per_seed)
        summary_parts.append(summarize_effects(per_seed, metric))
    return pd.concat(per_seed_parts, ignore_index=True), pd.concat(summary_parts, ignore_index=True), per_seed_map


DATASET_DISPLAY = {key: load_data.DATASETS[key]["名称"] for key in DATASET_KEYS}
SUITE_ORDER = ["original", *[name for name, _ in pollute.SUITES]]
INTENSITY_ORDER = [item[0] for item in INTENSITY_LEVELS]
INTENSITY_LABELS = {item[0]: item[1] for item in INTENSITY_LEVELS}
SINGLE_POLLUTION_VERSIONS = [name for name, methods in pollute.SUITES if len(methods) == 1]


def setup_font() -> None:
    from matplotlib import font_manager

    available = {font.name for font in font_manager.fontManager.ttflist}
    for name in ["Microsoft YaHei", "SimHei", "PingFang SC", "Arial Unicode MS", "DejaVu Sans"]:
        if name in available:
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False


def nice_limit(values) -> float:
    array = np.asarray(values, dtype=float)
    finite = array[np.isfinite(array)]
    maximum = float(np.max(np.abs(finite))) if len(finite) else 0.1
    return max(0.1, math.ceil(maximum * 10.0 + 1e-9) / 10.0)


def heatmap_panel(ax, matrix: pd.DataFrame, title: str, vmin: float, vmax: float, fmt: str = "{:+.2f}"):
    values = matrix.to_numpy(dtype=float)
    image = ax.imshow(values, aspect="auto", cmap="RdBu", vmin=vmin, vmax=vmax)
    columns = list(matrix.columns)
    ax.set_xticks(range(len(columns)), [DATASET_DISPLAY[key] for key in columns], rotation=20, ha="right")
    rows = list(matrix.index)
    ax.set_yticks(range(len(rows)), rows)
    ax.set_title(title, fontsize=11)
    for row in range(values.shape[0]):
        for column in range(values.shape[1]):
            value = values[row, column]
            if np.isfinite(value):
                intensity = abs(value) / max(vmax, 1e-9)
                color = "white" if intensity > 0.62 else "#202020"
                ax.text(column, row, fmt.format(value), ha="center", va="center", fontsize=7.5, color=color)
    return image


def summary_matrix(summary: pd.DataFrame, metric: str, method: str, experiment: str, value_col: str,
                   version_order: list[str], labels: dict[str, str]) -> pd.DataFrame:
    subset = summary[
        (summary["metric"] == metric) & (summary["method"] == method) & (summary["experiment"] == experiment)
    ]
    matrix = subset.pivot(index="version", columns="dataset_key", values=value_col)
    matrix = matrix.reindex(index=version_order, columns=list(DATASET_KEYS))
    matrix.index = [labels.get(item, item) for item in matrix.index]
    return matrix


def save_intensity_two_panel(summary: pd.DataFrame, metric: str, method: str, out_path: Path,
                             title: str, value_labels: tuple[str, str]):
    labels = INTENSITY_LABELS
    left = summary_matrix(summary, metric, method, "intensity", "mean_delta_uncleaned", INTENSITY_ORDER, labels)
    right = summary_matrix(summary, metric, method, "intensity", "mean_delta_cleaned", INTENSITY_ORDER, labels)
    limit = nice_limit(np.concatenate([left.to_numpy(dtype=float).ravel(), right.to_numpy(dtype=float).ravel()]))
    fig, axes = plt.subplots(1, 2, figsize=(12.8, 4.8), layout="constrained")
    image = heatmap_panel(axes[0], left, value_labels[0], -limit, limit)
    heatmap_panel(axes[1], right, value_labels[1], -limit, limit)
    fig.suptitle(title, fontweight="bold", fontsize=12)
    fig.colorbar(image, ax=axes, fraction=0.025, pad=0.02)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def save_intensity_gain(summary_cl: pd.DataFrame, summary_clf: pd.DataFrame, out_path: Path):
    left = summary_matrix(summary_cl, "ari", "KMeans", "intensity", "mean_cleaning_gain", INTENSITY_ORDER, INTENSITY_LABELS)
    right = summary_matrix(summary_clf, "macro_f1", "LogisticRegression", "intensity", "mean_cleaning_gain", INTENSITY_ORDER, INTENSITY_LABELS)
    limit = nice_limit(np.concatenate([left.to_numpy(dtype=float).ravel(), right.to_numpy(dtype=float).ravel()]))
    fig, axes = plt.subplots(1, 2, figsize=(12.8, 4.8), layout="constrained")
    image = heatmap_panel(axes[0], left, "KMeans ARI 清洗增益", -limit, limit)
    heatmap_panel(axes[1], right, "逻辑回归 Macro-F1 清洗增益", -limit, limit)
    fig.suptitle("四级复合污染下固定清洗的净增益（清洗后 − 污染后；3 个污染种子均值）", fontweight="bold", fontsize=12)
    fig.colorbar(image, ax=axes, fraction=0.025, pad=0.02)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def save_suite_heatmap(summary: pd.DataFrame, metric: str, method: str, value_col: str,
                       title: str, out_path: Path):
    labels = {name: name for name in SUITE_ORDER}
    matrix = summary_matrix(summary, metric, method, "suites", value_col, SUITE_ORDER, labels)
    limit = nice_limit(matrix.to_numpy(dtype=float))
    fig, ax = plt.subplots(figsize=(9.6, 7.4), layout="constrained")
    image = heatmap_panel(ax, matrix, title, -limit, limit)
    fig.colorbar(image, ax=ax, fraction=0.03, pad=0.02)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def save_single_pollution_plot(per_seed: pd.DataFrame, metric: str, method: str,
                               ylabel: str, title: str, out_path: Path):
    subset = per_seed[
        (per_seed["metric"] == metric) & (per_seed["method"] == method)
        & (per_seed["experiment"] == "suites") & (per_seed["version"].isin(SINGLE_POLLUTION_VERSIONS))
    ]
    fig, axes = plt.subplots(2, 2, figsize=(12.0, 7.2), layout="constrained")
    for axis, key in zip(axes.ravel(), DATASET_KEYS):
        piece = subset[subset["dataset_key"] == key]
        x = np.arange(len(SINGLE_POLLUTION_VERSIONS))
        means = [piece.loc[piece["version"] == version, "cleaning_gain"].mean() for version in SINGLE_POLLUTION_VERSIONS]
        sds = []
        for version in SINGLE_POLLUTION_VERSIONS:
            values = piece.loc[piece["version"] == version, "cleaning_gain"]
            sds.append(sample_sd(values) if len(values) > 1 else 0.0)
        axis.bar(x, means, color="#3c78b4", alpha=0.86, width=0.62)
        axis.errorbar(x, means, yerr=sds, fmt="none", ecolor="#1c2b3a", capsize=3, linewidth=1.0)
        for index, version in enumerate(SINGLE_POLLUTION_VERSIONS):
            values = piece.loc[piece["version"] == version, "cleaning_gain"].to_numpy(dtype=float)
            if len(values) == 0:
                continue
            jitter = np.linspace(-0.10, 0.10, len(values)) if len(values) > 1 else np.array([0.0])
            axis.scatter(index + jitter, values, s=12, color="#17212b", zorder=3)
        axis.axhline(0, color="#333333", linewidth=0.7)
        axis.set_title(DATASET_DISPLAY[key])
        axis.set_xticks(x, [item.replace("只", "") for item in SINGLE_POLLUTION_VERSIONS], rotation=20, ha="right")
        axis.set_ylabel(ylabel)
        axis.grid(axis="y", alpha=0.18)
        axis.set_axisbelow(True)
    fig.suptitle(title, fontweight="bold", fontsize=12)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def save_plots(summary_cl: pd.DataFrame, summary_clf: pd.DataFrame,
               per_seed_cl: dict[str, pd.DataFrame], per_seed_clf: dict[str, pd.DataFrame], out_dir: Path):
    setup_font()
    save_intensity_two_panel(
        summary_cl, "ari", "KMeans", out_dir / "intensity-kmeans-ari-two-panel.png",
        "KMeans ARI 相对原始数据的变化（固定清洗；3 个污染种子均值；新增四级口径）",
        ("污染后相对原始", "固定清洗后相对原始"),
    )
    save_intensity_two_panel(
        summary_clf, "macro_f1", "LogisticRegression", out_dir / "intensity-logistic-f1-two-panel.png",
        "逻辑回归 Macro-F1 相对原始训练集的变化（固定清洗；3 个污染种子均值；新增四级口径）",
        ("污染后相对原始", "固定清洗后相对原始"),
    )
    save_intensity_gain(summary_cl, summary_clf, out_dir / "intensity-cleaning-gain.png")
    save_suite_heatmap(
        summary_cl, "ari", "KMeans", "mean_delta_cleaned",
        "KMeans ARI：固定清洗后相对原始数据的变化（3 种子均值）",
        out_dir / "suites-kmeans-ari-after-clean.png",
    )
    save_suite_heatmap(
        summary_clf, "macro_f1", "LogisticRegression", "mean_delta_cleaned",
        "逻辑回归 Macro-F1：固定清洗后相对原始训练集的变化（3 种子均值）",
        out_dir / "suites-logistic-f1-after-clean.png",
    )
    save_suite_heatmap(
        summary_cl, "ari", "KMeans", "mean_cleaning_gain",
        "KMeans ARI：固定清洗增益（清洗后 − 污染后；3 种子均值）",
        out_dir / "suites-kmeans-ari-cleaning-gain.png",
    )
    save_suite_heatmap(
        summary_clf, "macro_f1", "LogisticRegression", "mean_cleaning_gain",
        "逻辑回归 Macro-F1：固定清洗增益（清洗后 − 污染后；3 种子均值）",
        out_dir / "suites-logistic-f1-cleaning-gain.png",
    )
    save_single_pollution_plot(
        per_seed_cl["ari"], "ari", "KMeans", "ARI 变化",
        "单一污染下的固定清洗增益（KMeans ARI；均值 ± 种子标准差）",
        out_dir / "single-pollution-kmeans-gain.png",
    )
    save_single_pollution_plot(
        per_seed_clf["macro_f1"], "macro_f1", "LogisticRegression", "Macro-F1 变化",
        "单一污染下的固定清洗增益（逻辑回归 Macro-F1；均值 ± 种子标准差）",
        out_dir / "single-pollution-logistic-gain.png",
    )


def export_subset(summary: pd.DataFrame, metric: str, method: str, experiment: str,
                  version_order: list[str], path: Path) -> None:
    subset = summary[
        (summary["metric"] == metric) & (summary["method"] == method) & (summary["experiment"] == experiment)
    ].copy()
    subset["dataset_order"] = subset["dataset_key"].map({key: index for index, key in enumerate(DATASET_KEYS)})
    subset["version_order"] = subset["version"].map({item: index for index, item in enumerate(version_order)})
    subset = subset.sort_values(["dataset_order", "version_order"]).drop(columns=["dataset_order", "version_order"])
    columns = [
        "dataset_key", "dataset_name", "experiment", "version", "version_label", "method", "metric", "n_seeds",
        "mean_original", "sd_original", "mean_uncleaned", "sd_uncleaned", "mean_cleaned", "sd_cleaned",
        "mean_delta_uncleaned", "sd_delta_uncleaned", "mean_delta_cleaned", "sd_delta_cleaned",
        "mean_cleaning_gain", "sd_cleaning_gain",
    ]
    write_csv(subset[columns], path)


def original_metric_spread(per_seed: pd.DataFrame) -> dict[str, float]:
    subset = per_seed[(per_seed["experiment"] == "suites") & (per_seed["version"] == "original")]
    spreads = {}
    for column in ("metric_uncleaned", "metric_cleaned"):
        spreads[column] = float(subset.groupby(["dataset_key", "method", "metric"])[column].agg(
            lambda values: float(values.max() - values.min())
        ).max())
    return spreads


def l3_vs_six_method_max_diff(per_seed: pd.DataFrame) -> float:
    keys = ["dataset_key", "seed", "method", "metric"]
    intensity_l3 = per_seed[
        (per_seed["experiment"] == "intensity") & (per_seed["version"] == "L3")
    ].set_index(keys)
    six_method = per_seed[
        (per_seed["experiment"] == "suites") & (per_seed["version"] == "六种都加")
    ].set_index(keys)
    common = intensity_l3.index.intersection(six_method.index)
    if len(common) == 0:
        return float("nan")
    diffs = []
    for column in ("metric_uncleaned", "metric_cleaned"):
        diffs.append(float(np.max(np.abs(intensity_l3.loc[common, column] - six_method.loc[common, column]))))
    return max(diffs)


def legacy_seed0_check(clustering: pd.DataFrame, classification: pd.DataFrame) -> dict:
    legacy_dir = TEAM / "outputs" / "cleaning"
    old_cluster_path = legacy_dir / "clustering.csv"
    old_class_path = legacy_dir / "classification.csv"
    if not old_cluster_path.exists() or not old_class_path.exists():
        return {"available": False}
    old_c = pd.read_csv(old_cluster_path)
    old_f = pd.read_csv(old_class_path)
    new_c = clustering[(clustering["seed"] == 0) & (clustering["experiment"] == "suites")].copy()
    new_f = classification[(classification["seed"] == 0) & (classification["experiment"] == "suites")].copy()
    cluster_map = {"K均值": "KMeans", "二分K均值": "BisectingKMeans", "DBSCAN": "DBSCAN"}
    old_c = old_c[old_c["方法"].isin(cluster_map)].copy()
    old_c["method"] = old_c["方法"].map(cluster_map)
    old_c["stage"] = old_c["阶段"].map({"未清洗": "uncleaned", "清洗后": "fixed_cleaned"})
    old_c["版本"] = old_c["版本"].replace({"原始": "original"})
    merged_c = old_c.merge(
        new_c,
        left_on=["数据", "版本", "stage", "method"],
        right_on=["dataset_name", "version", "stage", "method"],
        validate="one_to_one",
    )
    class_map = {"逻辑回归": "LogisticRegression", "决策树": "DecisionTree", "K近邻": "KNN", "朴素贝叶斯": "GaussianNB"}
    old_f["model"] = old_f["模型"].map(class_map)
    old_f["stage"] = old_f["阶段"].map({"未清洗": "uncleaned", "清洗后": "fixed_cleaned"})
    old_f["版本"] = old_f["版本"].replace({"原始": "original"})
    merged_f = old_f.merge(
        new_f,
        left_on=["数据", "版本", "stage", "model"],
        right_on=["dataset_name", "version", "stage", "model"],
        validate="one_to_one",
    )
    cluster_diff = max(
        float((merged_c["调整兰德指数"] - merged_c["ari"]).abs().max()),
        float((merged_c["标准化互信息"] - merged_c["nmi"]).abs().max()),
    )
    class_diff = max(
        float((merged_f["宏平均F1"] - merged_f["macro_f1"]).abs().max()),
        float((merged_f["准确率"] - merged_f["accuracy"]).abs().max()),
    )
    return {
        "available": True,
        "clustering_overlap_rows": int(len(merged_c)),
        "old_clustering_rows": int(len(old_c)),
        "clustering_max_abs_diff": cluster_diff,
        "classification_overlap_rows": int(len(merged_f)),
        "old_classification_rows": int(len(old_f)),
        "classification_max_abs_diff": class_diff,
    }


def build_config(out_dir: Path, checks: dict, raw_counts: dict) -> dict:
    datasets_meta = {}
    data_paths = []
    for key in DATASET_KEYS:
        spec = load_data.DATASETS[key]
        frame = spec["load"]()
        train, test = spec["split"]()
        datasets_meta[key] = {
            "name": spec["名称"], "whole_rows": int(len(frame)), "train_rows": int(len(train)),
            "test_rows": int(len(test)), "label": spec["label"], "k": int(spec["k"]),
            "numeric": list(spec["numeric"]), "categorical": list(spec["categorical"]),
            "source_files": list(spec["文件"]),
        }
        data_paths.extend(TEAM / item for item in spec["文件"])
    sources = [
        *[SCRIPTS / name for name in ("load_data.py", "pollute.py", "clean.py", "classify_and_plot.py", "cluster_and_plot.py")],
        Path(__file__).resolve(), *data_paths,
    ]
    worker_meta = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((out_dir / "parts").glob("meta_*.json"))
    ]
    levels = []
    for level in intensity_defaults():
        levels.append({
            "code": level["code"], "label": level["label"], "rate_multiplier": level["rate_multiplier"],
            "magnify_factor": level["magnify_factor"], "noise_scale": level["noise_scale"],
            "defaults": level["defaults"],
        })
    return {
        "generated_on": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "protocol": "Fixed-clean baseline grid + added 4-level composite intensity scan; NOT modern Agent cleaning.",
        "seeds": list(SEEDS),
        "seed_scope": "Only pollute.RANDOM_STATE changes; splits and model random_state stay fixed at 0.",
        "baseline_cleaner": "legacy clean.clean_table (median/mode imputation, exact dedup, equal-frequency smoothing)",
        "datasets": datasets_meta,
        "method_defaults": pollute.METHOD_DEFAULTS,
        "suites": [{"version": name, "methods": list(methods)} for name, methods in pollute.SUITES],
        "intensity_levels": levels,
        "clustering_methods": {
            "all_datasets": ["KMeans", "BisectingKMeans"],
            "distance_datasets": ["DBSCAN"],
            "dbscan_eps": cluster_and_plot.DBSCAN_EPS,
            "dbscan_min_samples": cluster_and_plot.MIN_SAMPLES,
            "slink_datasets": list(SLINK_DATASETS),
            "slink_seeds": list(SLINK_SEEDS),
            "slink_scope_note": "SLink run on Landsat, DryBean, Pendigits for seed 0 only; omitted for Adult and seeds 1-2.",
        },
        "classification_models": {key: list(classify_and_plot.MODEL_BY_DATASET[key]) for key in DATASET_KEYS},
        "metrics": {
            "clustering": {"ari": "adjusted_rand_score", "nmi": "normalized_mutual_info_score"},
            "classification": {"macro_f1": "macro averaged F1", "accuracy": "accuracy_score",
                               "positive_f1": "Adult >50K F1 only", "roc_auc": "Adult >50K ROC-AUC only"},
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "numpy": version("numpy"), "pandas": version("pandas"),
            "scikit-learn": version("scikit-learn"), "matplotlib": version("matplotlib"),
        },
        "sources": {str(path.relative_to(ROOT)): sha256_file(path) for path in sources},
        "row_counts": raw_counts,
        "checks": checks,
        "worker_metadata": worker_meta,
    }


def aggregate(out_dir: Path) -> None:
    parts = out_dir / "parts"
    cluster_files = sorted(parts.glob("clustering_*.csv"))
    class_files = sorted(parts.glob("classification_*.csv"))
    quality_files = sorted(parts.glob("quality_*.csv"))
    if not cluster_files or not class_files or not quality_files:
        raise FileNotFoundError("No worker CSV parts found under parts/.")

    clustering = pd.concat([pd.read_csv(path) for path in cluster_files], ignore_index=True)
    classification = pd.concat([pd.read_csv(path) for path in class_files], ignore_index=True)
    quality = pd.concat([pd.read_csv(path) for path in quality_files], ignore_index=True)

    if clustering.duplicated(["dataset_key", "seed", "experiment", "version", "stage", "method"]).any():
        raise ValueError("Duplicate clustering records detected.")
    if classification.duplicated(["dataset_key", "seed", "experiment", "version", "stage", "model"]).any():
        raise ValueError("Duplicate classification records detected.")
    if quality.duplicated(["dataset_key", "seed", "experiment", "version", "stage"]).any():
        raise ValueError("Duplicate quality records detected.")

    write_csv(clustering, out_dir / "cleaning-grid-clustering.csv")
    write_csv(classification, out_dir / "cleaning-grid-classification.csv")
    write_csv(quality, out_dir / "cleaning-grid-quality.csv")

    per_seed_cl, summary_cl, per_seed_cl_map = analyze_metrics(clustering, ("ari", "nmi"))
    classification_effects = classification.rename(columns={"model": "method"})
    per_seed_clf, summary_clf, per_seed_clf_map = analyze_metrics(
        classification_effects, ("macro_f1", "accuracy", "positive_f1", "roc_auc")
    )
    write_csv(per_seed_cl, out_dir / "per-seed-clustering.csv")
    write_csv(per_seed_clf, out_dir / "per-seed-classification.csv")
    write_csv(summary_cl, out_dir / "summary-clustering.csv")
    write_csv(summary_clf, out_dir / "summary-classification.csv")

    export_subset(summary_cl, "ari", "KMeans", "intensity", INTENSITY_ORDER, out_dir / "summary-intensity-kmeans-ari.csv")
    export_subset(summary_cl, "nmi", "KMeans", "intensity", INTENSITY_ORDER, out_dir / "summary-intensity-kmeans-nmi.csv")
    export_subset(summary_clf, "macro_f1", "LogisticRegression", "intensity", INTENSITY_ORDER,
                  out_dir / "summary-intensity-logistic-f1.csv")
    export_subset(summary_clf, "macro_f1", "DecisionTree", "intensity", INTENSITY_ORDER,
                  out_dir / "summary-intensity-decision-tree-f1.csv")
    export_subset(summary_cl, "ari", "KMeans", "suites", SUITE_ORDER, out_dir / "summary-suites-kmeans-ari.csv")
    export_subset(summary_cl, "nmi", "KMeans", "suites", SUITE_ORDER, out_dir / "summary-suites-kmeans-nmi.csv")
    export_subset(summary_clf, "macro_f1", "LogisticRegression", "suites", SUITE_ORDER,
                  out_dir / "summary-suites-logistic-f1.csv")
    export_subset(summary_clf, "macro_f1", "DecisionTree", "suites", SUITE_ORDER,
                  out_dir / "summary-suites-decision-tree-f1.csv")

    checks = {
        "worker_parts": len(cluster_files),
        "clustering_rows": int(len(clustering)),
        "classification_rows": int(len(classification)),
        "quality_rows": int(len(quality)),
        "original_baseline_max_spread_across_seeds": original_metric_spread(per_seed_cl),
        "classification_original_baseline_max_spread_across_seeds": original_metric_spread(per_seed_clf),
        "intensity_L3_vs_suite_six_methods_max_abs_diff": {
            "clustering": l3_vs_six_method_max_diff(per_seed_cl),
            "classification": l3_vs_six_method_max_diff(per_seed_clf),
        },
        "legacy_seed0_reproduction": legacy_seed0_check(clustering, classification),
    }
    if max(checks["original_baseline_max_spread_across_seeds"].values()) > 1e-10:
        raise ValueError("Original baseline changed across seeds.")
    if max(checks["classification_original_baseline_max_spread_across_seeds"].values()) > 1e-10:
        raise ValueError("Classification original baseline changed across seeds.")
    if checks["intensity_L3_vs_suite_six_methods_max_abs_diff"]["clustering"] > 1e-10:
        raise ValueError("Intensity L3 and suite six-method results disagree.")
    if checks["intensity_L3_vs_suite_six_methods_max_abs_diff"]["classification"] > 1e-10:
        raise ValueError("Classification intensity L3 and suite six-method results disagree.")
    legacy_check = checks["legacy_seed0_reproduction"]
    if legacy_check.get("available"):
        if (
            legacy_check["clustering_overlap_rows"] != legacy_check["old_clustering_rows"]
            or legacy_check["classification_overlap_rows"] != legacy_check["old_classification_rows"]
        ):
            raise ValueError("Seed-0 overlap did not cover all archived legacy rows.")
        if legacy_check["clustering_max_abs_diff"] > 1e-10 or legacy_check["classification_max_abs_diff"] > 1e-10:
            raise ValueError("Seed-0 overlap differs from the archived legacy grid outputs.")

    save_plots(summary_cl, summary_clf, per_seed_cl_map, per_seed_clf_map, out_dir)
    config = build_config(out_dir, checks, {
        "clustering": int(len(clustering)), "classification": int(len(classification)), "quality": int(len(quality)),
    })
    write_json(config, out_dir / "config.json")
    print(f"Combined {len(cluster_files)} dataset-seed parts.")
    print(f"Checks: {json.dumps(checks, ensure_ascii=False)}")
    print(f"Outputs: {out_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("part", "aggregate", "all"), default="all")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--dataset", choices=DATASET_KEYS)
    parser.add_argument("--seed", type=int)
    args = parser.parse_args()
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.mode == "part":
        if args.dataset is None or args.seed is None:
            parser.error("--mode part requires --dataset and --seed.")
        run_part(out_dir, args.dataset, args.seed)
        return
    if args.mode == "aggregate":
        aggregate(out_dir)
        return
    for seed in SEEDS:
        for key in DATASET_KEYS:
            run_part(out_dir, key, seed)
    aggregate(out_dir)


if __name__ == "__main__":
    main()
