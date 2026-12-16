"""不区分污染种类的简单清洗，以及留给 Agent 调用的更强工具。

`clean_table` 是固定的弱基线，不会调用本文件后半部分的函数。
不改 data/ 里的原始文件。

    conda activate ml
    python scripts/clean.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

N_BINS = 10
Z_CUT = 3.0
_NUMBER = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def _fill_categorical(table: pd.DataFrame, categorical: list[str]) -> pd.DataFrame:
    out = table.copy()
    for column in categorical:
        text = out[column].map(lambda value: value.strip() if isinstance(value, str) else value)
        text = text.replace({"": np.nan})
        present = text.dropna()
        if present.empty:
            out[column] = "缺失"
            continue
        choices = sorted(present.mode().astype(str))
        out[column] = text.fillna(choices[0]).astype(str)
    return out


def _fill_numeric(table: pd.DataFrame, numeric: list[str]) -> tuple[pd.DataFrame, int]:
    out = table.copy()
    unparsed = 0
    for column in numeric:
        values = pd.to_numeric(out[column], errors="coerce")
        unparsed += int(values.isna().sum())
        median = values.median()
        if pd.isna(median):
            median = 0.0
        out[column] = values.fillna(float(median)).astype(float)
    return out, unparsed


def smooth_numeric_column(values: np.ndarray, n_bins: int = N_BINS, z_cut: float = Z_CUT) -> tuple[np.ndarray, int]:
    """等频分箱，只把箱内特别偏的值换成箱均值。返回新列和改动的格子数。"""
    out = np.asarray(values, dtype=float).copy()
    if len(out) < 2:
        return out, 0
    bins = min(n_bins, len(out))
    ranks = pd.Series(out).rank(method="first")
    groups = pd.qcut(ranks, bins, labels=False).to_numpy()
    changed = 0
    for group in range(bins):
        index = np.flatnonzero(groups == group)
        chunk = out[index]
        center = float(np.median(chunk))
        scale = 1.4826 * float(np.median(np.abs(chunk - center)))
        if scale < 1e-9:
            continue
        far = np.abs(chunk - center) > z_cut * scale
        if not np.any(far):
            continue
        chunk = chunk.copy()
        chunk[far] = float(chunk.mean())
        out[index] = chunk
        changed += int(far.sum())
    return out, changed


def clean_table(table: pd.DataFrame, numeric: list[str], categorical: list[str]) -> tuple[pd.DataFrame, dict]:
    """按固定流程清洗。统计字典只用于查看，不参与后续模型。"""
    filled = _fill_categorical(table, categorical)
    filled, unparsed = _fill_numeric(filled, numeric)
    deduped = filled.drop_duplicates().reset_index(drop=True)
    changed = 0
    for column in numeric:
        smoothed, count = smooth_numeric_column(deduped[column].to_numpy(dtype=float))
        deduped[column] = smoothed
        changed += count
    stats = {
        "清洗前行数": len(table),
        "清洗后行数": len(deduped),
        "删掉的重复行": len(table) - len(deduped),
        "填补前无法解析的数值格子": unparsed,
        "分箱改动的格子": changed,
    }
    return deduped, stats


def _numeric_frame(table: pd.DataFrame, numeric: list[str]) -> pd.DataFrame:
    return table[numeric].apply(pd.to_numeric, errors="coerce")


def recover_numeric_text(table: pd.DataFrame, numeric: list[str]) -> pd.DataFrame:
    """从数值列的文字里抽出第一个数字。抽不出的格子留空。

    简单流程会把整格当成缺失。这个函数留给 Agent 单独调用。
    """
    out = table.copy()

    def one(value):
        if value is None or (isinstance(value, float) and np.isnan(value)):
            return np.nan
        if isinstance(value, (int, np.integer)):
            return float(value)
        if isinstance(value, (float, np.floating)):
            return float(value)
        match = _NUMBER.search(str(value))
        return float(match.group(0)) if match else np.nan

    for column in numeric:
        out[column] = out[column].map(one).astype(float)
    return out


def merge_category_spelling(table: pd.DataFrame, categorical: list[str]) -> pd.DataFrame:
    """去掉首尾空白，并把只差大小写或空格的类别合并成出现最多的写法。空值保持为空。"""
    out = table.copy()
    for column in categorical:
        text = out[column].map(lambda value: " ".join(value.split()) if isinstance(value, str) else value)
        text = text.replace({"": np.nan})
        keys = text.map(lambda value: value.casefold() if isinstance(value, str) else np.nan)
        canonical = {}
        for key, group in text.groupby(keys, dropna=True):
            present = group.dropna()
            if present.empty:
                continue
            canonical[key] = present.mode().iloc[0]
        out[column] = [canonical.get(key, np.nan) if pd.notna(key) else np.nan for key in keys]
    return out


def knn_impute_numeric(table: pd.DataFrame, numeric: list[str], n_neighbors: int = 5) -> pd.DataFrame:
    """用同一行附近的样本填数值列的空值。类别列和标签不动。

    scikit-learn 的 KNNImputer：
    https://scikit-learn.org/stable/modules/generated/sklearn.impute.KNNImputer.html
    """
    from sklearn.impute import KNNImputer

    out = table.copy()
    values = _numeric_frame(out, numeric)
    if values.notna().sum().min() == 0:
        values = values.fillna(values.median(numeric_only=True)).fillna(0.0)
    imputer = KNNImputer(n_neighbors=min(n_neighbors, max(1, len(values) - 1)))
    out[numeric] = imputer.fit_transform(values)
    return out


def iterative_impute_numeric(table: pd.DataFrame, numeric: list[str], max_iter: int = 10) -> pd.DataFrame:
    """用其他数值列的回归结果填空值。类别列和标签不动。

    scikit-learn 的 IterativeImputer：
    https://scikit-learn.org/stable/modules/generated/sklearn.impute.IterativeImputer.html
    """
    from sklearn.experimental import enable_iterative_imputer
    from sklearn.impute import IterativeImputer

    del enable_iterative_imputer
    out = table.copy()
    values = _numeric_frame(out, numeric)
    imputer = IterativeImputer(max_iter=max_iter, random_state=0, sample_posterior=False)
    out[numeric] = imputer.fit_transform(values)
    return out


def drop_exact_duplicate_rows(table: pd.DataFrame) -> pd.DataFrame:
    """完全相同的行只留第一条。"""
    return table.drop_duplicates().reset_index(drop=True)


def drop_correlated_columns(
    table: pd.DataFrame,
    numeric: list[str],
    threshold: float = 0.95,
) -> tuple[pd.DataFrame, list[str]]:
    """数值列两两绝对相关系数达到阈值时，删掉后出现的那一列，只留一列。

    不看标签。返回删过列的表，以及被删掉的列名。
    """
    values = _numeric_frame(table, numeric)
    corr = values.corr().abs()
    kept = []
    dropped = []
    for column in numeric:
        if any(pd.notna(corr.loc[column, other]) and corr.loc[column, other] >= threshold for other in kept):
            dropped.append(column)
            continue
        kept.append(column)
    return table.drop(columns=dropped), dropped


def clip_numeric_by_mad(table: pd.DataFrame, numeric: list[str], z: float = 6.0) -> pd.DataFrame:
    """按整列的中位数和 MAD 裁剪极端值。某一列几乎没有波动时，改在非零值上计算。

    这是整列裁剪，不是简单流程里的分箱平滑。空值保持为空。
    """
    out = table.copy()
    for column in numeric:
        values = pd.to_numeric(out[column], errors="coerce")
        present = values.dropna()
        if present.empty:
            out[column] = values
            continue
        center = float(present.median())
        scale = 1.4826 * float((present - center).abs().median())
        if scale < 1e-9:
            nonzero = present[present != 0]
            if nonzero.empty:
                out[column] = values
                continue
            center = float(nonzero.median())
            scale = 1.4826 * float((nonzero - center).abs().median())
            if scale < 1e-9:
                out[column] = values
                continue
        out[column] = values.clip(center - z * scale, center + z * scale)
    return out


def drop_outlier_rows_isolation_forest(
    table: pd.DataFrame,
    numeric: list[str],
    contamination: str | float = "auto",
) -> pd.DataFrame:
    """用孤立森林标出偏离多数样本的行并删掉。检测前临时用中位数填空，不把填补写回结果。

    https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.IsolationForest.html
    """
    from sklearn.ensemble import IsolationForest

    values = _numeric_frame(table, numeric)
    filled = values.fillna(values.median(numeric_only=True)).fillna(0.0)
    model = IsolationForest(contamination=contamination, random_state=0, n_jobs=1)
    keep = model.fit_predict(filled.to_numpy(dtype=float)) == 1
    return table.loc[keep].reset_index(drop=True)


def replace_large_regression_residuals(
    table: pd.DataFrame,
    numeric: list[str],
    z: float = 3.0,
) -> pd.DataFrame:
    """每个数值列对其余数值列做线性回归，只替换残差过大的格子。空值先不填回结果。

    拟合时先避开按列 MAD 看特别极端的行，避免少数大数把回归线带歪。
    """
    from sklearn.linear_model import LinearRegression

    out = table.copy()
    values = _numeric_frame(out, numeric)
    center = values.median()
    filled = values.fillna(center).fillna(0.0).to_numpy(dtype=float)
    finite = values.notna().to_numpy()
    keep = np.ones(len(filled), dtype=bool)
    for column_index in range(filled.shape[1]):
        column = filled[:, column_index]
        middle = float(np.median(column))
        scale = 1.4826 * float(np.median(np.abs(column - middle)))
        if scale < 1e-9:
            continue
        keep &= np.abs(column - middle) <= 5.0 * scale
    if int(keep.sum()) < max(20, filled.shape[1] + 2):
        keep[:] = True
    for column_index, column_name in enumerate(numeric):
        others = np.delete(filled, column_index, axis=1)
        if others.shape[1] == 0:
            continue
        model = LinearRegression().fit(others[keep], filled[keep, column_index])
        predicted = model.predict(others)
        residual = filled[:, column_index] - predicted
        train_residual = residual[keep]
        middle = float(np.median(train_residual))
        scale = 1.4826 * float(np.median(np.abs(train_residual - middle)))
        if scale < 1e-9:
            continue
        far = finite[:, column_index] & (np.abs(residual - middle) > z * scale)
        filled[far, column_index] = predicted[far]
        out[column_name] = values[column_name].to_numpy(dtype=float)
        out.loc[far, column_name] = filled[far, column_index]
    return out


def repair_labels_with_tree(
    table: pd.DataFrame,
    numeric: list[str],
    categorical: list[str],
    label: str,
    min_confidence: float = 0.9,
    max_flip_ratio: float = 0.05,
) -> tuple[pd.DataFrame, list[int]]:
    """用决策树的折外预测找很有把握、却和现标签不同的行，只改其中一小部分。

    不保证标签原来就是错的。返回新表和被改行的位置。
    """
    from sklearn.model_selection import StratifiedKFold
    from sklearn.preprocessing import OneHotEncoder
    from sklearn.tree import DecisionTreeClassifier

    out = table.reset_index(drop=True).copy()
    y = out[label].astype(str)
    counts = y.value_counts()
    if len(out) < 30 or counts.min() < 3:
        return out, []
    values = _numeric_frame(out, numeric)
    values = values.fillna(values.median(numeric_only=True)).fillna(0.0)
    parts = [values.to_numpy(dtype=float)]
    if categorical:
        categories = out[categorical].where(out[categorical].notna(), "缺失").astype(str)
        parts.append(OneHotEncoder(handle_unknown="ignore", sparse_output=False).fit_transform(categories))
    features = np.hstack(parts)
    classes = np.array(sorted(y.unique()))
    index_of = {name: index for index, name in enumerate(classes)}
    proba = np.zeros((len(out), len(classes)))
    model = DecisionTreeClassifier(max_depth=8, min_samples_leaf=20, random_state=0)
    folds = StratifiedKFold(n_splits=3, shuffle=True, random_state=0)
    for train_index, test_index in folds.split(features, y):
        model.fit(features[train_index], y.iloc[train_index])
        fold_proba = model.predict_proba(features[test_index])
        for local, name in enumerate(model.classes_):
            proba[test_index, index_of[str(name)]] = fold_proba[:, local]
    confidence = proba.max(axis=1)
    predicted = classes[proba.argmax(axis=1)]
    score = np.where(predicted != y.to_numpy(), confidence, -1.0)
    limit = max(1, int(round(len(out) * max_flip_ratio)))
    flipped = []
    for row in np.argsort(-score):
        if score[row] < min_confidence or len(flipped) >= limit:
            break
        out.iat[int(row), out.columns.get_loc(label)] = predicted[row]
        flipped.append(int(row))
    return out, flipped


def validate_table_contract(
    table: pd.DataFrame,
    numeric: list[str],
    categorical: list[str],
    label: str,
) -> list[str]:
    """检查表能不能按评测脚本的要求读入。不修改表。"""
    problems = []
    if label not in table.columns:
        problems.append(f"缺少标签列 {label}")
    for column in numeric:
        if column not in table.columns:
            problems.append(f"缺少数值列 {column}")
            continue
        values = pd.to_numeric(table[column], errors="coerce")
        bad = int(values.isna().sum())
        if bad:
            problems.append(f"数值列 {column} 有 {bad} 个空值或无法转成数字的格子")
    for column in categorical:
        if column not in table.columns:
            problems.append(f"缺少类别列 {column}")
            continue
        text = table[column]
        empty = int(text.isna().sum())
        if empty:
            problems.append(f"类别列 {column} 有 {empty} 个空值")
            continue
        blank = int(text.astype(str).str.strip().eq("").sum())
        if blank:
            problems.append(f"类别列 {column} 有 {blank} 个空白字符串")
    return problems


def find_label_issues_cleanlab(
    table: pd.DataFrame,
    numeric: list[str],
    categorical: list[str],
    label: str,
) -> pd.DataFrame:
    """找出疑似标错的行。本文件不实现。

    预期：把数值列和类别列做成特征矩阵，训练一个简单分类器，用 cleanlab 给出
    每行标签有问题的可能性。只返回行号和分数，由 Agent 决定改不改。
    安装与用法：https://github.com/cleanlab/cleanlab
    教程：https://docs.cleanlab.ai/stable/tutorials/clean_learning/tutorial.html
    """
    raise NotImplementedError("需要单独安装 cleanlab，见函数说明里的链接")


def fuzzy_deduplicate(table: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """合并不是完全相同、但非常接近的行。本文件不实现。

    预期：对指定列做近似匹配，把近重复收成一行。完全相同的行用 drop_exact_duplicate_rows。
    可参考：https://github.com/dedupeio/dedupe
    """
    raise NotImplementedError("近重复匹配需要额外库，见函数说明里的链接")


def feature_engine_preprocess(table: pd.DataFrame, numeric: list[str], categorical: list[str]) -> pd.DataFrame:
    """用 feature-engine 做一整套可串起来的预处理。本文件不实现。

    预期：缺失填补、稀有类别合并、异常值裁剪、相关列删除可以接成 sklearn 式的 Pipeline。
    文档：https://feature-engine.trainindata.com/
    代码：https://github.com/feature-engine/feature_engine
    """
    raise NotImplementedError("feature-engine 未安装，见函数说明里的链接")


def pyjanitor_clean(table: pd.DataFrame) -> pd.DataFrame:
    """用 pyjanitor 做列名、空值和类型上的一般清洗。本文件不实现。

    预期：适合作为读入后的第一组通用动词，不代替上面针对数值、相关列和标签的函数。
    文档：https://pyjanitor-devs.github.io/pyjanitor/
    代码：https://github.com/pyjanitor-devs/pyjanitor
    """
    raise NotImplementedError("pyjanitor 未安装，见函数说明里的链接")


# 给 Agent 调用的函数。clean_table 不会用到它们。
AGENT_TOOLS = {
    "recover_numeric_text": "从带文字的数值格子里抽出数字",
    "merge_category_spelling": "合并只差大小写或空格的类别",
    "knn_impute_numeric": "用近邻填数值缺失",
    "iterative_impute_numeric": "用其他数值列回归填缺失",
    "drop_exact_duplicate_rows": "删除完全相同的行",
    "drop_correlated_columns": "删除线性相关过高的数值列，只留一列",
    "clip_numeric_by_mad": "按列用中位数和 MAD 裁剪极端值",
    "drop_outlier_rows_isolation_forest": "用孤立森林删除偏离的行",
    "replace_large_regression_residuals": "用回归替换残差特别大的数值格子",
    "repair_labels_with_tree": "只修改决策树很有把握的少量标签",
    "validate_table_contract": "检查输出表是否满足评测读入要求",
    "find_label_issues_cleanlab": "用 cleanlab 查找疑似错标，需另行安装",
    "fuzzy_deduplicate": "合并近重复行，需另行安装",
    "feature_engine_preprocess": "用 feature-engine 串起预处理，需另行安装",
    "pyjanitor_clean": "用 pyjanitor 做通用列清洗，需另行安装",
}


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import pollute
    print(f"分箱：{N_BINS} 箱，超过中位数 {Z_CUT:g} 倍 MAD 的格子改成箱均值")
    for spec in pollute.DATASETS.values():
        original = spec["load"]()
        print(f"\n{spec['名称']}")
        for version_name, table in pollute.polluted_versions(original, spec):
            _, stats = clean_table(table, spec["numeric"], spec["categorical"])
            print(
                f"  {version_name:16} 行 {stats['清洗前行数']:6d} -> {stats['清洗后行数']:6d}"
                f"  无法解析 {stats['填补前无法解析的数值格子']:6d}"
                f"  分箱改动 {stats['分箱改动的格子']:6d}"
            )


if __name__ == "__main__":
    main()
