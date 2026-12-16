"""Evaluate Adult preprocessing arms against the same official test split."""

from __future__ import annotations

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import sys
from time import perf_counter
import warnings

from a2_report import newest_audit, read_events
from dq_core.util import atomic_write_json, read_json, sha256_file
from dq_core.workspace import Workspace
from quality_report_figures import configure, save


ROOT = Path(__file__).resolve().parents[1]
BUNDLED_TEAM = ROOT / "evaluation-data"
DEFAULT_TEAM = BUNDLED_TEAM if BUNDLED_TEAM.is_dir() else ROOT.parent / "数据污染与清理实验" / "数据污染与清理实验"
ARM_NAMES = {"A": "原始训练数据", "B": "污染数据，基础可读化", "C": "固定清洗", "D": "Agent 清洗"}
MODELS = ("逻辑回归", "决策树")
LABEL = "income"


def write_csv(frame, path):
    frame.to_csv(path, index=False, lineterminator="\n", encoding="utf-8", na_rep="")


def prepare_input(run_dir, train, test, spec, team, pollute):
    methods = ("magnify", "duplicate", "missing", "format")
    numeric, categorical = spec["numeric"], spec["categorical"]
    data = team / "data" / "adult"
    files = [data / "adult.data", data / "adult.test",
             *[team / "scripts" / name for name in ("load_data.py", "pollute.py", "clean.py", "classify_and_plot.py")]]
    configuration = {
        "dataset": "Adult",
        "seed": pollute.RANDOM_STATE,
        "methods": list(methods),
        "parameters": {name: pollute.METHOD_DEFAULTS[name] for name in methods},
        "original_rows": len(train),
        "test_rows": len(test),
        "columns": list(train.columns),
        "numeric": numeric,
        "categorical": categorical,
        "sources": {path.name: sha256_file(path) for path in files},
        "versions": {name: version(name) for name in ("numpy", "pandas", "scikit-learn")},
    }
    path, meta_path = run_dir / "input.csv", run_dir / "manifest.json"
    if meta_path.exists():
        manifest = read_json(meta_path)
        if manifest["configuration"] != configuration or sha256_file(path) != manifest["input_sha256"]:
            raise ValueError("Saved configuration or input differs. Use a fresh --run-dir.")
        return manifest
    if path.exists():
        raise ValueError("Input already exists without a manifest. Use a fresh --run-dir.")

    parameters = configuration["parameters"]
    magnified = pollute.add_magnified_rows(
        train, numeric, pollute.pollution_count(len(train), parameters["magnify"]["ratio"]),
        parameters["magnify"]["factor"],
    )
    duplicated = pollute.add_duplicate_rows(
        magnified, pollute.pollution_count(len(train), parameters["duplicate"]["ratio"]),
    )
    features = numeric + categorical
    missing = pollute.add_missing_cells(duplicated, features, parameters["missing"]["ratio"])
    with warnings.catch_warnings():
        # The team's format injector deliberately replaces numeric cells with strings.
        warnings.filterwarnings("ignore", message="Setting an item of incompatible dtype", category=FutureWarning)
        dirty = pollute.add_format_cells(missing, numeric, categorical, parameters["format"]["ratio"])
    injected = {
        "magnified_rows": len(magnified) - len(train),
        "duplicate_rows_appended": len(duplicated) - len(magnified),
        "new_null_cells": int((missing[features].isna() & duplicated[features].notna()).sum().sum()),
        "numeric_unit_cells": int(dirty[numeric].apply(lambda col: col.astype(str).str.endswith(" 单位")).sum().sum()),
        "categorical_values_changed_in_format_step": int(
            (dirty[categorical].fillna("") != missing[categorical].fillna("")).sum().sum()
        ),
        "exact_duplicate_rows_in_input": int(dirty.duplicated().sum()),
    }
    if not dirty[LABEL].equals(duplicated[LABEL]) or not all(count > 0 for count in injected.values()):
        raise ValueError("The pollution input failed its coverage or label check.")
    write_csv(dirty, path)
    manifest = {
        "schema_version": 1, "configuration": configuration,
        "observed": injected, "input_rows": len(dirty), "input_sha256": sha256_file(path),
    }
    atomic_write_json(meta_path, manifest)
    return manifest


def agent_candidate(root, manifest, dirty, requested):
    workspace = Workspace.open(root)
    if workspace.source_sha256() != manifest["input_sha256"]:
        raise ValueError("Agent workspace uses a different polluted training input.")
    base = workspace.meta()["base_version"]
    target = requested or workspace.current_head()
    if target == base:
        raise ValueError("Agent workspace needs a committed candidate version.")
    frame = workspace.load_version(target).frame.set_index("_rid")
    if list(frame.columns) != list(dirty.columns):
        raise ValueError("Agent candidate changed the Adult field set or order.")
    source_labels = dirty[LABEL].copy()
    source_labels.index += 1
    if not frame.index.isin(source_labels.index).all() or not frame[LABEL].equals(source_labels.loc[frame.index]):
        raise ValueError("Agent candidate has extra rows or changed labels.")
    audit = newest_audit(workspace.root)
    events = read_events(audit)
    start = next((event for event in events if event["type"] == "session.start"), {})
    commits = [event for event in events if event["type"] == "approval.commit"]
    if start.get("head") != base or not start.get("model") or not commits:
        raise ValueError("Agent candidate needs a matching model session and approval record.")
    logged_versions = [
        json.loads(event["result"]).get("version") if isinstance(event["result"], str) else event["result"].get("version")
        for event in commits
    ]
    if target not in logged_versions:
        raise ValueError("Candidate version is absent from the model session's approval records.")
    details = {
        "version": target, "model": start["model"], "audit": audit.name, "audit_sha256": sha256_file(audit),
        "candidate_sha256": workspace.manifest(target)["data_sha256"],
    }
    return frame.reset_index(drop=True), details


def evaluate_arms(arms, test, manifest, pollute, classification):
    import numpy as np

    config = manifest["configuration"]
    numeric, categorical = config["numeric"], config["categorical"]
    readable_test = pollute.readable_table(test, numeric, categorical)
    expected = readable_test[LABEL].astype(str).to_numpy()
    rows = []
    for arm, frame in arms.items():
        if frame is None:
            for name in MODELS:
                rows.append({"arm": arm, "model": name, "status": "pending", "train_rows": None,
                             "macro_f1": None, "accuracy": None, "positive_f1": None, "roc_auc": None, "fit_seconds": None})
            continue
        readable = pollute.readable_table(frame, numeric, categorical)
        train_x, test_x = classification.design_matrix(readable, readable_test, numeric, categorical)
        target = readable[LABEL].astype(str).to_numpy()
        if len(test_x) != config["test_rows"] or not np.isfinite(train_x).all() or not np.isfinite(test_x).all():
            raise ValueError(f"Invalid feature matrix for arm {arm}.")
        for name in MODELS:
            model = classification.make_model(name)
            started = perf_counter()
            model.fit(train_x, target)
            elapsed = round(perf_counter() - started, 4)
            scores = classification.evaluate(model, test_x, expected, LABEL)
            rows.append({"arm": arm, "model": name, "status": "measured", "train_rows": len(frame),
                         "macro_f1": scores["宏平均F1"], "accuracy": scores["准确率"],
                         "positive_f1": scores["正类F1"], "roc_auc": scores["ROC_AUC"], "fit_seconds": elapsed})
    return rows


def plot_scores(records, path, test_rows):
    from matplotlib import pyplot as plt

    configure()
    fig, axes = plt.subplots(1, 2, figsize=(10.4, 3.7), sharey=True, layout="constrained")
    fig.suptitle(f"Adult 官方测试集分类对照 · {test_rows:,} 行", fontweight="bold")
    colors = {"A": "#657a9b", "B": "#bc865c", "C": "#087b74", "D": "#294eb1"}
    for axis, model in zip(axes, MODELS, strict=True):
        subset = [row for row in records if row["model"] == model]
        for index, row in enumerate(subset):
            score = row["macro_f1"]
            if score is None:
                axis.text(.015, index, "待测", va="center", color="#526275")
            else:
                axis.barh(index, score, color=colors[row["arm"]], height=.52)
                axis.text(score - .016, index, f"{score:.3f}", color="white", va="center", ha="right")
        axis.set(yticks=range(len(subset)), yticklabels=[f"{r['arm']} {ARM_NAMES[r['arm']]}" for r in subset],
                 title=model, xlabel="Macro-F1", xlim=(0, 1), ylim=(len(subset) - .5, -.5))
        axis.grid(axis="x", alpha=.18)
        axis.set_axisbelow(True)
    save(fig, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-team-root", type=Path, default=DEFAULT_TEAM)
    parser.add_argument("--run-dir", type=Path, required=True, help="location for the fixed polluted training CSV and manifest")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--agent-workspace", type=Path)
    parser.add_argument("--agent-version")
    args = parser.parse_args()
    if args.agent_version and args.agent_workspace is None:
        parser.error("--agent-version requires --agent-workspace.")

    team = args.data_team_root.resolve()
    sys.path.insert(0, str(team / "scripts"))
    import classify_and_plot
    import clean
    import load_data
    import numpy as np
    import pandas as pd
    import pollute

    spec = load_data.DATASETS["adult"]
    train, test = load_data.load_adult_split()
    if (len(train), len(test), len(train.columns)) != (32561, 16281, 15):
        raise ValueError("Source does not match the official Adult train/test dimensions.")
    args.run_dir.mkdir(parents=True, exist_ok=True)
    manifest = prepare_input(args.run_dir, train, test, spec, team, pollute)
    dirty = pd.read_csv(args.run_dir / "input.csv", dtype=str, keep_default_na=False)
    if (len(dirty), list(dirty.columns)) != (manifest["input_rows"], manifest["configuration"]["columns"]):
        raise ValueError("Polluted input no longer matches its manifest.")
    fixed, fixed_stats = clean.clean_table(dirty.replace("", np.nan), spec["numeric"], spec["categorical"])
    agent, source = agent_candidate(args.agent_workspace, manifest, dirty, args.agent_version) if args.agent_workspace else (None, None)
    arms = {"A": train, "B": dirty, "C": fixed, "D": agent}
    results = evaluate_arms(arms, test, manifest, pollute, classify_and_plot)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.out_dir / "classification-metrics.json", {
        "schema_version": 1, "experiment": "adult-four-pollutions-v1", "input": manifest,
        "fixed_cleaning": fixed_stats, "agent_candidate": source, "results": results,
    })
    results_table = pd.DataFrame(results)
    results_table["train_rows"] = results_table["train_rows"].astype("Int64")
    write_csv(results_table, args.out_dir / "classification-results.csv")
    plot_scores(results, args.out_dir / "macro-f1.png", len(test))
    for row in results:
        score = "pending" if row["macro_f1"] is None else f"{row['macro_f1']:.6f}"
        print(f"{row['arm']} / {row['model']}: Macro-F1 {score}")


if __name__ == "__main__":
    main()
