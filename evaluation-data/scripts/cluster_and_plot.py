"""在整张污染后的表上聚类，并画出 K 均值的调整兰德指数变化。

K 均值和二分 K 均值用于四份数据。单链路和 DBSCAN 只用于卫星土地、干豆、笔迹数字。
线程限制为 1。

    conda activate ml
    python scripts/cluster_and_plot.py
"""

from __future__ import annotations

import os

os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.cluster import AgglomerativeClustering, BisectingKMeans, DBSCAN, KMeans
from sklearn.metrics import adjusted_rand_score, normalized_mutual_info_score
from sklearn.preprocessing import OneHotEncoder, StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parent))
import load_data

try:
    from threadpoolctl import threadpool_limits

    threadpool_limits(limits=1)
except Exception:
    pass

RANDOM_STATE = load_data.RANDOM_STATE
N_INIT = 10
CLUSTER_DATASETS = ("adult", "landsat", "drybean", "pendigits")
DISTANCE_DATASETS = ("landsat", "drybean", "pendigits")
DBSCAN_EPS = {"drybean": 0.5, "landsat": 1.5, "pendigits": 1.0}
MIN_SAMPLES = 5


def setup_chinese_font() -> None:
    from matplotlib import font_manager

    available = {font.name for font in font_manager.fontManager.ttflist}
    for name in ["PingFang SC", "Arial Unicode MS", "Heiti SC", "Songti SC"]:
        if name in available:
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False


def feature_matrix(frame: pd.DataFrame, numeric: list[str], categorical: list[str]) -> np.ndarray:
    parts = [frame[numeric].to_numpy(dtype=float)]
    if categorical:
        encoder = OneHotEncoder(handle_unknown="ignore", sparse_output=False)
        parts.append(encoder.fit_transform(frame[categorical].astype(str)))
    return StandardScaler().fit_transform(np.hstack(parts))


def fit_labels(matrix: np.ndarray, k: int, method: str, dataset_key: str) -> np.ndarray:
    if method == "K均值":
        return KMeans(n_clusters=k, n_init=N_INIT, random_state=RANDOM_STATE).fit_predict(matrix)
    if method == "二分K均值":
        return BisectingKMeans(n_clusters=k, n_init=N_INIT, random_state=RANDOM_STATE).fit_predict(matrix)
    if method == "单链路":
        return AgglomerativeClustering(n_clusters=k, linkage="single").fit_predict(matrix)
    if method == "DBSCAN":
        return DBSCAN(eps=DBSCAN_EPS[dataset_key], min_samples=MIN_SAMPLES).fit_predict(matrix)
    raise ValueError(method)


def run(dataset_keys: tuple[str, ...], methods: tuple[str, ...]) -> list[dict]:
    import pollute

    records = []
    for key in dataset_keys:
        spec = pollute.DATASETS[key]
        original = spec["load"]()
        print(f"\n聚类 {spec['名称']} {len(original)} 行", flush=True)
        for version_name, table in pollute.polluted_versions(original, spec):
            readable = pollute.readable_table(table, spec["numeric"], spec["categorical"])
            matrix = feature_matrix(readable, spec["numeric"], spec["categorical"])
            truth = readable[spec["label"]].astype(str).to_numpy()
            fitted = {method: fit_labels(matrix, spec["k"], method, key) for method in methods}
            for method, labels in fitted.items():
                clustered = labels[labels >= 0]
                records.append(
                    {
                        "数据": spec["名称"],
                        "版本": version_name,
                        "方法": method,
                        "行数": len(table),
                        "调整兰德指数": float(adjusted_rand_score(truth, labels)),
                        "标准化互信息": float(normalized_mutual_info_score(truth, labels)),
                        "簇个数": int(len(np.unique(clustered))) if len(clustered) else 0,
                        "噪声点比例": float(np.mean(labels < 0)),
                    }
                )
            brief = " ".join(f"{name} {records[-len(fitted) + i]['调整兰德指数']:.3f}" for i, name in enumerate(fitted))
            print(f"  {version_name:16} {brief}", flush=True)
    return records


def plot_kmeans(clusters: pd.DataFrame, path: Path) -> None:
    import pandas as pd
    import pollute

    setup_chinese_font()
    kmeans = clusters[clusters["方法"] == "K均值"].copy()
    original = kmeans[kmeans["版本"] == "原始"][["数据", "调整兰德指数"]].rename(columns={"调整兰德指数": "基线"})
    delta = kmeans.merge(original, on="数据")
    delta["变化"] = delta["调整兰德指数"] - delta["基线"]
    order = ["原始", *[name for name, _ in pollute.SUITES]]
    table = delta.pivot(index="版本", columns="数据", values="变化").reindex(order)
    fig, ax = plt.subplots(figsize=(10.5, 7.2))
    image = ax.imshow(table.to_numpy(dtype=float), aspect="auto", cmap="RdBu", vmin=-0.8, vmax=0.8)
    ax.set_xticks(range(len(table.columns)), list(table.columns), rotation=20, ha="right")
    ax.set_yticks(range(len(table.index)), list(table.index))
    ax.set_title("K均值：调整兰德指数相对原始数据的变化")
    for i in range(table.shape[0]):
        for j in range(table.shape[1]):
            value = table.iloc[i, j]
            if pd.notna(value):
                ax.text(j, i, f"{value:.2f}", ha="center", va="center", fontsize=7)
    fig.colorbar(image, ax=ax, fraction=0.03, pad=0.02)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    import pollute

    pollute.OUT.mkdir(parents=True, exist_ok=True)
    records = run(CLUSTER_DATASETS, ("K均值", "二分K均值"))
    records.extend(run(DISTANCE_DATASETS, ("单链路", "DBSCAN")))
    clusters = pd.DataFrame(records)
    csv_path = pollute.OUT / "clustering.csv"
    clusters.to_csv(csv_path, index=False, encoding="utf-8-sig")
    plot_kmeans(clusters, pollute.OUT / "cluster_ari_delta.png")
    print(f"\n聚类结果：{csv_path}")


if __name__ == "__main__":
    main()
