"""把简单清洗用在污染后的数据上，再和原始数据、只污染不清洗的结果比较。

分类只清洗训练集，测试集保持干净。聚类清洗整张表。
模型、划分和指标与 scripts/classify_and_plot.py、scripts/cluster_and_plot.py 相同。
单链路上次在所有版本上都是 0，这里不再跑。

    conda activate ml
    python scripts/evaluate_cleaning.py
"""

from __future__ import annotations

import os

os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"

import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import classify_and_plot
import clean
import cluster_and_plot
import pollute

try:
    from threadpoolctl import threadpool_limits

    threadpool_limits(limits=1)
except Exception:
    pass

OUT = pollute.ROOT / "outputs" / "cleaning"
CLUSTER_METHODS = ("K均值", "二分K均值")
DISTANCE_METHODS = ("DBSCAN",)


def prepared_tables(frame: pd.DataFrame, spec: dict):
    """原始表只保留一份。每种污染都给出直接送进模型的版本和清洗后的版本。"""
    yield "原始", "未清洗", frame
    cleaned, _ = clean.clean_table(frame, spec["numeric"], spec["categorical"])
    yield "原始", "清洗后", cleaned
    for version_name, methods in pollute.SUITES:
        polluted = pollute.apply_configured(frame, spec, methods)
        yield version_name, "未清洗", pollute.readable_table(polluted, spec["numeric"], spec["categorical"])
        cleaned, _ = clean.clean_table(polluted, spec["numeric"], spec["categorical"])
        yield version_name, "清洗后", cleaned


def run_clustering() -> pd.DataFrame:
    records = []
    for key in cluster_and_plot.CLUSTER_DATASETS:
        spec = pollute.DATASETS[key]
        original = spec["load"]()
        methods = CLUSTER_METHODS
        if key in cluster_and_plot.DISTANCE_DATASETS:
            methods = methods + DISTANCE_METHODS
        print(f"\n聚类 {spec['名称']}", flush=True)
        for version_name, stage, table in prepared_tables(original, spec):
            matrix = cluster_and_plot.feature_matrix(table, spec["numeric"], spec["categorical"])
            truth = table[spec["label"]].astype(str).to_numpy()
            for method in methods:
                labels = cluster_and_plot.fit_labels(matrix, spec["k"], method, key)
                clustered = labels[labels >= 0]
                records.append(
                    {
                        "数据": spec["名称"],
                        "版本": version_name,
                        "阶段": stage,
                        "方法": method,
                        "行数": len(table),
                        "调整兰德指数": float(cluster_and_plot.adjusted_rand_score(truth, labels)),
                        "标准化互信息": float(cluster_and_plot.normalized_mutual_info_score(truth, labels)),
                        "簇个数": int(len(np.unique(clustered))) if len(clustered) else 0,
                        "噪声点比例": float(np.mean(labels < 0)),
                    }
                )
            brief = records[-len(methods)]
            print(
                f"  {version_name:16} {stage:4} K均值 {brief['调整兰德指数']:.3f}",
                flush=True,
            )
    return pd.DataFrame(records)


def run_classification() -> pd.DataFrame:
    records = []
    for key, model_names in classify_and_plot.MODEL_BY_DATASET.items():
        spec = pollute.DATASETS[key]
        train, test = spec["split"]()
        test_y = test[spec["label"]].astype(str).to_numpy()
        print(f"\n分类 {spec['名称']}", flush=True)
        for version_name, stage, table in prepared_tables(train, spec):
            train_x, test_x = classify_and_plot.design_matrix(table, test, spec["numeric"], spec["categorical"])
            train_y = table[spec["label"]].astype(str).to_numpy()
            for model_name in model_names:
                started = time.time()
                model = classify_and_plot.make_model(model_name)
                model.fit(train_x, train_y)
                scores = classify_and_plot.evaluate(model, test_x, test_y, spec["label"])
                records.append(
                    {
                        "数据": spec["名称"],
                        "版本": version_name,
                        "阶段": stage,
                        "模型": model_name,
                        "训练行数": len(table),
                        **scores,
                        "耗时秒": round(time.time() - started, 2),
                    }
                )
            print(
                f"  {version_name:16} {stage:4} 逻辑回归 {records[-len(model_names)]['宏平均F1']:.3f}",
                flush=True,
            )
    return pd.DataFrame(records)


def _delta_table(frame: pd.DataFrame, metric: str) -> pd.DataFrame:
    base = frame[(frame["版本"] == "原始") & (frame["阶段"] == "未清洗")][["数据", metric]]
    base = base.rename(columns={metric: "基线"})
    current = frame[frame["阶段"] == "清洗后"].merge(base, on="数据")
    current["变化"] = current[metric] - current["基线"]
    order = ["原始", *[name for name, _ in pollute.SUITES]]
    return current.pivot(index="版本", columns="数据", values="变化").reindex(order)


def plot_delta(table: pd.DataFrame, path: Path, title: str) -> None:
    classify_and_plot.setup_chinese_font()
    fig, ax = plt.subplots(figsize=(10.5, 7.2))
    image = ax.imshow(table.to_numpy(dtype=float), aspect="auto", cmap="RdBu", vmin=-0.55, vmax=0.55)
    ax.set_xticks(range(len(table.columns)), list(table.columns), rotation=20, ha="right")
    ax.set_yticks(range(len(table.index)), list(table.index))
    ax.set_title(title)
    for i in range(table.shape[0]):
        for j in range(table.shape[1]):
            value = table.iloc[i, j]
            if pd.notna(value):
                ax.text(j, i, f"{value:.2f}", ha="center", va="center", fontsize=7)
    fig.colorbar(image, ax=ax, fraction=0.03, pad=0.02)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_single(clusters: pd.DataFrame, path: Path) -> None:
    classify_and_plot.setup_chinese_font()
    versions = [name for name, methods in pollute.SUITES if len(methods) == 1]
    datasets = [pollute.DATASETS[key]["名称"] for key in classify_and_plot.MODEL_BY_DATASET]
    fig, axes = plt.subplots(2, 2, figsize=(12.5, 7.6))
    kmeans = clusters[clusters["方法"] == "K均值"]
    for ax, dataset in zip(axes.ravel(), datasets):
        x = np.arange(len(versions))
        width = 0.36
        for offset, stage, label in ((-width / 2, "未清洗", "只污染"), (width / 2, "清洗后", "清洗后")):
            values = []
            for version in versions:
                raw = float(
                    kmeans[(kmeans["数据"] == dataset) & (kmeans["版本"] == "原始") & (kmeans["阶段"] == "未清洗")][
                        "调整兰德指数"
                    ].iloc[0]
                )
                current = kmeans[(kmeans["数据"] == dataset) & (kmeans["版本"] == version) & (kmeans["阶段"] == stage)]
                values.append(float(current["调整兰德指数"].iloc[0]) - raw)
            ax.bar(x + offset, values, width=width, label=label)
        ax.axhline(0, color="black", linewidth=0.6)
        ax.set_title(dataset)
        ax.set_xticks(x, [item.replace("只", "") for item in versions], rotation=20, ha="right")
        ax.set_ylabel("K均值调整兰德指数变化")
    handles, labels = axes[0, 1].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    clusters = run_clustering()
    classes = run_classification()
    cluster_path = OUT / "clustering.csv"
    class_path = OUT / "classification.csv"
    clusters.to_csv(cluster_path, index=False, encoding="utf-8-sig")
    classes.to_csv(class_path, index=False, encoding="utf-8-sig")
    kmeans = clusters[clusters["方法"] == "K均值"]
    plot_delta(
        _delta_table(kmeans, "调整兰德指数"),
        OUT / "cluster_ari_after_clean.png",
        "清洗后的K均值：调整兰德指数相对原始数据的变化",
    )
    logistic = classes[classes["模型"] == "逻辑回归"]
    plot_delta(
        _delta_table(logistic, "宏平均F1"),
        OUT / "logistic_f1_after_clean.png",
        "清洗后的逻辑回归：宏平均F1相对原始训练集的变化",
    )
    plot_single(clusters, OUT / "single_pollution_ari.png")
    print(f"\n聚类：{cluster_path}")
    print(f"分类：{class_path}")


if __name__ == "__main__":
    main()
