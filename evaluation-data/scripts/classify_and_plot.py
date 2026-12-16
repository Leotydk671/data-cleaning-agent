"""在污染后的训练集上拟合分类器，并在干净测试集上画图。

逻辑回归和决策树用于四份数据。K 近邻和朴素贝叶斯只用于卫星土地、干豆、笔迹数字。
线程限制为 1。

    conda activate ml
    python scripts/classify_and_plot.py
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
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score, roc_auc_score
from sklearn.naive_bayes import GaussianNB
from sklearn.neighbors import KNeighborsClassifier
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.tree import DecisionTreeClassifier

sys.path.insert(0, str(Path(__file__).resolve().parent))
import load_data

try:
    from threadpoolctl import threadpool_limits

    threadpool_limits(limits=1)
except Exception:
    pass

RANDOM_STATE = load_data.RANDOM_STATE
MODEL_BY_DATASET = {
    "adult": ("逻辑回归", "决策树"),
    "landsat": ("逻辑回归", "决策树", "K近邻", "朴素贝叶斯"),
    "drybean": ("逻辑回归", "决策树", "K近邻", "朴素贝叶斯"),
    "pendigits": ("逻辑回归", "决策树", "K近邻", "朴素贝叶斯"),
}


def setup_chinese_font() -> None:
    from matplotlib import font_manager

    available = {font.name for font in font_manager.fontManager.ttflist}
    for name in ["PingFang SC", "Arial Unicode MS", "Heiti SC", "Songti SC"]:
        if name in available:
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False


def design_matrix(train, test, numeric, categorical):
    scaler = StandardScaler()
    train_num = scaler.fit_transform(train[numeric].astype(float))
    test_num = scaler.transform(test[numeric].astype(float))
    if not categorical:
        return train_num, test_num
    encoder = OneHotEncoder(handle_unknown="ignore", sparse_output=False)
    train_cat = encoder.fit_transform(train[categorical].astype(str))
    test_cat = encoder.transform(test[categorical].astype(str))
    return np.hstack([train_num, train_cat]), np.hstack([test_num, test_cat])


def make_model(name: str):
    if name == "逻辑回归":
        return LogisticRegression(max_iter=1000, solver="lbfgs", random_state=RANDOM_STATE)
    if name == "决策树":
        return DecisionTreeClassifier(max_depth=12, min_samples_leaf=5, random_state=RANDOM_STATE)
    if name == "K近邻":
        return KNeighborsClassifier(n_neighbors=5, n_jobs=1)
    if name == "朴素贝叶斯":
        return GaussianNB()
    raise ValueError(name)


def evaluate(model, test_x, test_y, label_name: str) -> dict:
    predicted = model.predict(test_x)
    scores = {
        "准确率": float(accuracy_score(test_y, predicted)),
        "宏平均F1": float(f1_score(test_y, predicted, average="macro")),
        "正类F1": np.nan,
        "ROC_AUC": np.nan,
    }
    if label_name == "income":
        scores["正类F1"] = float(f1_score(test_y, predicted, pos_label=">50K"))
        positive = list(model.classes_).index(">50K")
        probability = model.predict_proba(test_x)[:, positive]
        scores["ROC_AUC"] = float(roc_auc_score(test_y == ">50K", probability))
    return scores


def run() -> "pd.DataFrame":
    import pandas as pd
    import pollute

    records = []
    for key, model_names in MODEL_BY_DATASET.items():
        spec = pollute.DATASETS[key]
        train, test = spec["split"]()
        test_y = test[spec["label"]].astype(str).to_numpy()
        print(f"\n分类 {spec['名称']} 训练 {len(train)} 测试 {len(test)}", flush=True)
        versions = list(pollute.polluted_versions(train, spec))
        for version_name, table in versions:
            readable = pollute.readable_table(table, spec["numeric"], spec["categorical"])
            train_x, test_x = design_matrix(readable, test, spec["numeric"], spec["categorical"])
            train_y = readable[spec["label"]].astype(str).to_numpy()
            for model_name in model_names:
                started = time.time()
                model = make_model(model_name)
                model.fit(train_x, train_y)
                scores = evaluate(model, test_x, test_y, spec["label"])
                records.append(
                    {
                        "数据": spec["名称"],
                        "版本": version_name,
                        "模型": model_name,
                        "训练行数": len(table),
                        **scores,
                        "耗时秒": round(time.time() - started, 2),
                    }
                )
                print(f"  {version_name:16} {model_name:6} 宏F1 {scores['宏平均F1']:.3f}", flush=True)
    return pd.DataFrame(records)


def plot_heatmap(classes, path: Path) -> None:
    import pandas as pd
    import pollute

    setup_chinese_font()
    logistic = classes[classes["模型"] == "逻辑回归"].copy()
    base_f1 = logistic[logistic["版本"] == "原始"][["数据", "宏平均F1"]].rename(columns={"宏平均F1": "基线"})
    delta = logistic.merge(base_f1, on="数据")
    delta["变化"] = delta["宏平均F1"] - delta["基线"]
    order = ["原始", *[name for name, _ in pollute.SUITES]]
    table = delta.pivot(index="版本", columns="数据", values="变化").reindex(order)
    fig, ax = plt.subplots(figsize=(10.5, 7.2))
    image = ax.imshow(table.to_numpy(dtype=float), aspect="auto", cmap="RdBu", vmin=-0.8, vmax=0.8)
    ax.set_xticks(range(len(table.columns)), list(table.columns), rotation=20, ha="right")
    ax.set_yticks(range(len(table.index)), list(table.index))
    ax.set_title("逻辑回归：宏平均F1相对原始训练集的变化")
    for i in range(table.shape[0]):
        for j in range(table.shape[1]):
            value = table.iloc[i, j]
            if pd.notna(value):
                ax.text(j, i, f"{value:.2f}", ha="center", va="center", fontsize=7)
    fig.colorbar(image, ax=ax, fraction=0.03, pad=0.02)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_single_bars(classes, path: Path) -> None:
    import pollute

    setup_chinese_font()
    versions = [name for name, methods in pollute.SUITES if len(methods) == 1]
    datasets = [pollute.DATASETS[key]["名称"] for key in MODEL_BY_DATASET]
    fig, axes = plt.subplots(2, 2, figsize=(12.5, 7.6))
    for ax, dataset in zip(axes.ravel(), datasets):
        subset = classes[classes["数据"] == dataset]
        models = list(dict.fromkeys(subset["模型"]))
        x = np.arange(len(versions))
        width = 0.8 / len(models)
        for index, model_name in enumerate(models):
            base_value = float(subset[(subset["模型"] == model_name) & (subset["版本"] == "原始")]["宏平均F1"].iloc[0])
            values = []
            for version in versions:
                piece = subset[(subset["模型"] == model_name) & (subset["版本"] == version)]
                values.append(float(piece["宏平均F1"].iloc[0]) - base_value)
            ax.bar(x + (index - (len(models) - 1) / 2) * width, values, width=width, label=model_name)
        ax.axhline(0, color="black", linewidth=0.6)
        ax.set_title(dataset)
        ax.set_xticks(x, [item.replace("只", "") for item in versions], rotation=20, ha="right")
        ax.set_ylabel("宏平均F1变化")
    handles, labels = axes[0, 1].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    import pollute

    pollute.OUT.mkdir(parents=True, exist_ok=True)
    classes = run()
    csv_path = pollute.OUT / "classification.csv"
    classes.to_csv(csv_path, index=False, encoding="utf-8-sig")
    plot_heatmap(classes, pollute.OUT / "logistic_f1_delta.png")
    plot_single_bars(classes, pollute.OUT / "single_pollution_f1.png")
    print(f"\n分类结果：{csv_path}")


if __name__ == "__main__":
    main()
