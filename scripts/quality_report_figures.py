"""Render the report's standalone figures from its measured values."""

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np


INPUT = "#657a9b"
CANDIDATE = "#087b74"
INK = "#18283b"


def configure():
    font = Path("C:/Windows/Fonts/msyh.ttc")
    if font.is_file():
        font_manager.fontManager.addfont(font)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=font).get_name()
    else:
        plt.rcParams["font.family"] = ["Noto Sans CJK SC", "WenQuanYi Zen Hei", "DejaVu Sans"]
    plt.rcParams.update({
        "text.color": INK, "axes.labelcolor": INK, "xtick.color": INK, "ytick.color": INK,
        "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#bac7d6",
        "axes.titleweight": "bold", "axes.titlesize": 15, "legend.frameon": False,
        "axes.unicode_minus": False,
    })


def save(fig, path):
    fig.savefig(path, dpi=190, bbox_inches="tight", pad_inches=.24, facecolor="white")
    plt.close(fig)


def missing_figure(data, path):
    old = data["before"]["fields"]
    names = sorted(old, key=lambda name: old[name]["missing_rate"] or 0, reverse=True)
    pos = np.arange(len(names))
    fig, ax = plt.subplots(figsize=(9.4, max(3.0, 1.65 + .25 * len(names))), layout="constrained")
    if data["after"]:
        new = data["after"]["fields"]
        ax.barh(pos + .16, [(old[name]["missing_rate"] or 0) * 100 for name in names], .29, color=INPUT, label="输入")
        after = [(new[name]["missing_rate"] or 0) * 100 if name in new else np.nan for name in names]
        ax.barh(pos - .16, after, .29, color=CANDIDATE, label="候选版")
        ax.legend(loc="lower right")
    else:
        ax.barh(pos, [(old[name]["missing_rate"] or 0) * 100 for name in names], .44, color=INPUT)
    ax.set_yticks(pos, names)
    ax.invert_yaxis()
    ax.set(xlabel="占该字段全部单元格的百分比", title="各字段缺失率")
    ax.grid(axis="x", alpha=.18)
    ax.set_axisbelow(True)
    save(fig, path)


def quality_figure(data, path):
    old, new = data["before"], data["after"]
    candidates = [("缺失率", "missing_rate"), ("完全重复率", "duplicate_rate"), ("数值解析率", "parse_rate")]
    metrics = [(label, key) for label, key in candidates if old[key] is not None and new[key] is not None]
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.1 * len(metrics), 3.5), squeeze=False, layout="constrained")
    for ax, (label, key) in zip(axes[0], metrics):
        values = [old[key] * 100, new[key] * 100]
        bars = ax.bar(["输入", "候选版"], values, color=[INPUT, CANDIDATE], width=.55)
        limit = min(100, max(.5, max(values) * 1.28))
        for bar, value in zip(bars, values):
            inside = value > limit * .9
            ax.annotate(f"{value:.2f}%", (bar.get_x() + bar.get_width() / 2, value),
                        xytext=(0, -5 if inside else 4), textcoords="offset points",
                        ha="center", va="top" if inside else "bottom", color="white" if inside else INK)
        ax.set(title=label, ylim=(0, limit))
        ax.grid(axis="y", alpha=.2)
        ax.set_axisbelow(True)
    save(fig, path)


def distribution_figure(data, path):
    hist = data["histogram"]
    fig, ax = plt.subplots(figsize=(8.3, 3.6), layout="constrained")
    for key, color, label in (("before", INPUT, "输入"), ("after", CANDIDATE, "候选版")):
        counts = np.asarray(hist[key])
        total = counts.sum()
        if total:
            ax.stairs(counts / total * 100, hist["edges"], color=color, linewidth=2, label=f"{label} · {total:,} 格")
    ax.set(xlabel=hist["column"], ylabel="占该版本可解析值的百分比", title=f"{hist['column']} 数值分布")
    ax.legend()
    ax.grid(axis="y", alpha=.2)
    ax.set_axisbelow(True)
    save(fig, path)


def fields_figure(data, path):
    old, new = (data[key]["fields"] for key in ("before", "after"))
    names = [name for name in old if name in new]
    if not names:
        return False
    rows = []
    for name in names:
        row = []
        for key in ("missing_rate", "parse_rate"):
            left, right = old[name].get(key), new[name].get(key)
            row.append((right - left) * 100 if left is not None and right is not None else np.nan)
        rows.append(row)
    values = np.asarray(rows)
    limit = max(1., float(np.nanmax(np.abs(values)))) if np.isfinite(values).any() else 1.
    fig, ax = plt.subplots(figsize=(6.1, max(3., 1.6 + .27 * len(names))), layout="constrained")
    # White cells mark unavailable rates. Color encodes direction, never a quality score.
    chart = ax.imshow(values, cmap="PuOr", vmin=-limit, vmax=limit, aspect="auto")
    fig.colorbar(chart, ax=ax, shrink=.75, label="百分点")
    for i, row in enumerate(values):
        for j, value in enumerate(row):
            ax.text(j, i, f"{value:+.2f}" if np.isfinite(value) else "—", ha="center", va="center",
                    color="white" if abs(value) > limit * .65 else INK, fontsize=9)
    ax.set_xticks([0, 1], ["缺失率变化", "数值解析率变化"])
    ax.set_yticks(range(len(names)), names)
    ax.set_title("字段变化 · 候选版减输入")
    save(fig, path)
    return True


def save_figures(data, folder):
    configure()
    folder.mkdir(parents=True, exist_ok=True)
    missing = folder / "missing-rate.png"
    missing_figure(data, missing)
    outputs = [(missing, "各字段缺失率", "缺失率包括空白以及内核词表中的独立缺失标记。")]
    if data["after"] and data["before"]["fields"] and data["after"]["fields"]:
        quality = folder / "quality-comparison.png"
        quality_figure(data, quality)
        outputs.append((quality, "质量指标前后对照", "三项指标分别使用独立纵轴。"))
    if data["histogram"]:
        distribution = folder / "distribution.png"
        distribution_figure(data, distribution)
        outputs.append((distribution, "数值分布", "两版使用同一组分箱。分析分母为各版本的可解析值，图例列出分母。"))
    if data["after"]:
        fields = folder / "field-comparison.png"
        if fields_figure(data, fields):
            outputs.append((fields, "字段级变化", "颜色表示变化方向。破折号表示该字段没有可比的数值解析率。"))
    return outputs
