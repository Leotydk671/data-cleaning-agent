"""读入四份实验数据。这里没有污染。

    conda activate ml
    python scripts/load_data.py

分类和聚类评测读到的就是这些列名。标签列要保留。数值列应能转成浮点数，类别列是字符串。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RANDOM_STATE = 0

ADULT_COLUMNS = [
    "age", "workclass", "fnlwgt", "education", "education-num", "marital-status",
    "occupation", "relationship", "race", "sex", "capital-gain", "capital-loss",
    "hours-per-week", "native-country", "income",
]
ADULT_NUMERIC = [
    "age", "fnlwgt", "education-num", "capital-gain", "capital-loss", "hours-per-week",
]
ADULT_CATEGORICAL = [
    "workclass", "education", "marital-status", "occupation", "relationship", "race", "sex", "native-country",
]
BEAN_NUMERIC = [
    "Area", "Perimeter", "MajorAxisLength", "MinorAxisLength", "AspectRation", "Eccentricity",
    "ConvexArea", "EquivDiameter", "Extent", "Solidity", "roundness", "Compactness",
    "ShapeFactor1", "ShapeFactor2", "ShapeFactor3", "ShapeFactor4",
]
LANDSAT_POSITIONS = ("左上", "上", "右上", "左", "中", "右", "左下", "下", "右下")
LANDSAT_BANDS = ("绿", "红", "近红外1", "近红外2")
LANDSAT_COLUMNS = [f"{pos}_{band}" for pos in LANDSAT_POSITIONS for band in LANDSAT_BANDS]
PEN_COLUMNS = [axis + str(i) for i in range(1, 9) for axis in ("x", "y")]


def _read_adult(path: Path, test: bool) -> pd.DataFrame:
    rows = []
    with path.open() as handle:
        for line in handle:
            if not line.strip() or line.startswith("|"):
                continue
            parts = [part.strip() for part in line.strip().split(",")]
            if test and parts[-1].endswith("."):
                parts[-1] = parts[-1][:-1]
            rows.append(parts)
    frame = pd.DataFrame(rows, columns=ADULT_COLUMNS)
    for column in ADULT_NUMERIC:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def load_adult() -> pd.DataFrame:
    return pd.concat(
        [
            _read_adult(DATA / "adult" / "adult.data", test=False),
            _read_adult(DATA / "adult" / "adult.test", test=True),
        ],
        ignore_index=True,
    )


def load_adult_split() -> tuple[pd.DataFrame, pd.DataFrame]:
    return (
        _read_adult(DATA / "adult" / "adult.data", test=False),
        _read_adult(DATA / "adult" / "adult.test", test=True),
    )


def _read_landsat(name: str) -> pd.DataFrame:
    frame = pd.read_csv(DATA / "landsat-satellite" / name, header=None, sep=r"\s+")
    frame.columns = LANDSAT_COLUMNS + ["class"]
    return frame


def load_landsat() -> pd.DataFrame:
    return pd.concat([_read_landsat("sat.trn"), _read_landsat("sat.tst")], ignore_index=True)


def load_landsat_split() -> tuple[pd.DataFrame, pd.DataFrame]:
    return _read_landsat("sat.trn"), _read_landsat("sat.tst")


def load_bean() -> pd.DataFrame:
    rows = []
    with (DATA / "DryBeanDataset" / "Dry_Bean_Dataset.arff").open() as handle:
        started = False
        for line in handle:
            line = line.strip()
            if not line or line.startswith("%"):
                continue
            if line.upper().startswith("@DATA"):
                started = True
                continue
            if started:
                rows.append(line.split(","))
    frame = pd.DataFrame(rows, columns=BEAN_NUMERIC + ["Class"])
    for column in BEAN_NUMERIC:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def load_bean_split() -> tuple[pd.DataFrame, pd.DataFrame]:
    from sklearn.model_selection import train_test_split

    whole = load_bean()
    train, test = train_test_split(
        whole,
        test_size=0.2,
        random_state=RANDOM_STATE,
        stratify=whole["Class"],
    )
    return train.reset_index(drop=True), test.reset_index(drop=True)


def _read_pendigits(name: str) -> pd.DataFrame:
    frame = pd.read_csv(DATA / "pen-based-digits" / name, header=None)
    frame.columns = PEN_COLUMNS + ["digit"]
    return frame


def load_pendigits() -> pd.DataFrame:
    return pd.concat([_read_pendigits("pendigits.tra"), _read_pendigits("pendigits.tes")], ignore_index=True)


def load_pendigits_split() -> tuple[pd.DataFrame, pd.DataFrame]:
    return _read_pendigits("pendigits.tra"), _read_pendigits("pendigits.tes")


DATASETS = {
    "adult": {
        "名称": "Adult",
        "k": 2,
        "label": "income",
        "numeric": ADULT_NUMERIC,
        "categorical": ADULT_CATEGORICAL,
        "load": load_adult,
        "split": load_adult_split,
        "文件": ["data/adult/adult.data", "data/adult/adult.test"],
    },
    "landsat": {
        "名称": "卫星土地",
        "k": 6,
        "label": "class",
        "numeric": LANDSAT_COLUMNS,
        "categorical": [],
        "load": load_landsat,
        "split": load_landsat_split,
        "文件": ["data/landsat-satellite/sat.trn", "data/landsat-satellite/sat.tst"],
    },
    "drybean": {
        "名称": "干豆",
        "k": 7,
        "label": "Class",
        "numeric": BEAN_NUMERIC,
        "categorical": [],
        "load": load_bean,
        "split": load_bean_split,
        "文件": ["data/DryBeanDataset/Dry_Bean_Dataset.arff"],
    },
    "pendigits": {
        "名称": "笔迹数字",
        "k": 10,
        "label": "digit",
        "numeric": PEN_COLUMNS,
        "categorical": [],
        "load": load_pendigits,
        "split": load_pendigits_split,
        "文件": ["data/pen-based-digits/pendigits.tra", "data/pen-based-digits/pendigits.tes"],
    },
}


def main() -> None:
    for spec in DATASETS.values():
        frame = spec["load"]()
        train, test = spec["split"]()
        print(
            f"{spec['名称']:8} 全表 {len(frame):6d} 行  训练 {len(train):6d}  测试 {len(test):6d}"
            f"  标签 {spec['label']}  数值列 {len(spec['numeric'])}  类别列 {len(spec['categorical'])}"
        )


if __name__ == "__main__":
    main()
