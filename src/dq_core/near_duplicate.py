"""Deterministic near-duplicate detection for scaled row copies.

The polluter in this project appends copies of existing rows and multiplies
every numeric column by one constant.  Those rows are invisible to exact
duplicate detection and to one-dimensional outlier statistics: the copy is a
*consistent* scaled version of a row that is still present.  This module finds
that structure without assuming which columns are numeric and without ever
looking at physical row positions.

The result is deliberately conservative: a pair is only reported when two or
more informative columns agree on the same positive factor, when the scaled
row is the later one, and when the factor dominates the table.  Anything else
is reported as ``unresolved`` so the agent can ask the human instead of
deleting.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping

import pandas as pd

from .util import safe_text, sha256_json

MIN_SCALED_COLUMNS = 2
RATIO_RTOL = 1e-6
MIN_NUMERIC_SHARE = 0.98
MAX_ANCHOR_GROUP = 8
MAX_ANCHOR_GROUPS = 2000
MAX_EXAMPLES = 5

_LEADING_ZERO = re.compile(r"^[-+]?0\d")


@dataclass
class NearDuplicateScan:
    factor: float | None = None
    invariant_columns: list[str] = field(default_factory=list)
    scaled_columns: list[str] = field(default_factory=list)
    pairs: list[tuple[int, int]] = field(default_factory=list)
    examples: list[dict[str, Any]] = field(default_factory=list)
    unresolved: dict[str, int] = field(default_factory=dict)
    row_count: int = 0

    @property
    def suspect_rids(self) -> list[int]:
        return [copy_rid for _, copy_rid in self.pairs]

    @property
    def group_count(self) -> int:
        return len(self.pairs)

    @property
    def suspect_rate(self) -> float:
        return (len(self.pairs) / self.row_count) if self.row_count else 0.0

    def digest(self) -> str:
        return sha256_json({
            "factor": None if self.factor is None else round(self.factor, 9),
            "invariant": self.invariant_columns,
            "scaled": self.scaled_columns,
            "pairs": self.pairs,
        })

    def resolved(self) -> bool:
        return bool(self.pairs) and self.factor is not None


def _number(value: Any) -> float | None:
    if value is None or value is pd.NA:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def classify_columns(frame: pd.DataFrame) -> tuple[list[str], list[str]]:
    """Split columns into invariant and scalable ones using observed values.

    A column is scalable when almost every present value is a plain finite
    number, it carries at least two distinct values, and it does not look like
    a zero-padded identifier.  No dtype or dataset card is consulted.
    """
    invariant: list[str] = []
    scaled: list[str] = []
    for column in frame.columns:
        if column == "_rid":
            continue
        series = frame[column]
        present = series[series.notna()].astype(str).str.strip()
        present = present[present != ""]
        total = int(len(present))
        if total == 0:
            invariant.append(column)
            continue
        parsed = present.map(_number)
        ok = int(parsed.notna().sum())
        looks_like_id = any(_LEADING_ZERO.match(value) for value in present)
        distinct = len(set(parsed.dropna().tolist()))
        if ok / total >= MIN_NUMERIC_SHARE and not looks_like_id and distinct >= 2:
            scaled.append(column)
        else:
            invariant.append(column)
    return invariant, scaled


def _pair_ratios(left: Mapping[str, Any], right: Mapping[str, Any], scaled: list[str]) -> float | None:
    """Return the common positive ratio, or None when the pair does not fit."""
    ratios: list[float] = []
    for column in scaled:
        a = _number(left[column])
        b = _number(right[column])
        if a is None or b is None:
            return None
        if a == 0 and b == 0:
            continue
        if a == 0 or b == 0:
            return None
        ratio = a / b
        if ratio <= 0 or abs(ratio - 1.0) <= RATIO_RTOL:
            return None
        ratios.append(ratio)
    if len(ratios) < MIN_SCALED_COLUMNS:
        return None
    reference = ratios[0]
    tolerance = RATIO_RTOL * max(1.0, abs(reference))
    if any(abs(ratio - reference) > tolerance for ratio in ratios):
        return None
    return reference


def detect_near_duplicates(frame: pd.DataFrame) -> NearDuplicateScan:
    scan = NearDuplicateScan(row_count=int(len(frame)))
    if "_rid" not in frame.columns or len(frame) < 2:
        return scan
    invariant, scaled = classify_columns(frame)
    scan.invariant_columns = invariant
    scan.scaled_columns = scaled
    if len(scaled) < MIN_SCALED_COLUMNS or not invariant:
        return scan

    records = frame.to_dict("records")
    by_rid: dict[int, Mapping[str, Any]] = {int(record["_rid"]): record for record in records}
    signature: dict[int, tuple[str, ...]] = {}
    groups: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for record in records:
        rid = int(record["_rid"])
        key = tuple("<null>" if pd.isna(record[column]) else str(record[column]) for column in invariant)
        signature[rid] = key
        groups[key].append(rid)

    candidates: Counter[float] = Counter()
    anchors = [members for members in groups.values() if 1 < len(members) <= MAX_ANCHOR_GROUP]
    for members in anchors[:MAX_ANCHOR_GROUPS]:
        for left_index in range(len(members)):
            for right_index in range(left_index + 1, len(members)):
                ratio = _pair_ratios(by_rid[members[left_index]], by_rid[members[right_index]], scaled)
                if ratio is not None:
                    oriented = ratio if ratio >= 1.0 else 1.0 / ratio
                    candidates[round(oriented, 6)] += 1
    if not candidates:
        return scan
    dominant, _support = candidates.most_common(1)[0]
    if dominant <= 0:
        return scan
    scan.factor = float(dominant)
    minority = sum(
        count for factor, count in candidates.items()
        if abs(factor - dominant) > RATIO_RTOL * max(1.0, dominant)
    )
    if minority:
        scan.unresolved["minority_factor_pairs"] = int(minority)

    base_index: dict[tuple[str, ...], list[int]] = defaultdict(list)
    numeric: dict[int, list[float]] = {}
    for record in records:
        rid = int(record["_rid"])
        values = [_number(record[column]) for column in scaled]
        if any(value is None for value in values):
            continue
        numeric[rid] = values  # type: ignore[assignment]
        base_index[signature[rid] + tuple(round(value, 6) for value in values)].append(rid)

    found_by_group: dict[tuple[str, ...], list[tuple[int, int, bool]]] = defaultdict(list)
    for record in records:
        rid = int(record["_rid"])
        values = numeric.get(rid)
        if values is None:
            continue
        key = signature[rid] + tuple(round(value / dominant, 6) for value in values)
        for candidate in base_index.get(key, []):
            if candidate == rid:
                continue
            ratio = _pair_ratios(by_rid[candidate], by_rid[rid], scaled)
            if ratio is None:
                continue
            oriented = ratio if ratio >= 1.0 else 1.0 / ratio
            if abs(oriented - dominant) > RATIO_RTOL * max(1.0, dominant):
                continue
            found_by_group[signature[rid]].append((candidate, rid, candidate > rid))

    unresolved: Counter[str] = Counter()
    pairs: list[tuple[int, int]] = []
    for group_signature, found in found_by_group.items():
        if any(conflict for *_, conflict in found):
            unresolved["direction_conflict"] += 1
            continue
        involved = [rid for pair in found for rid in pair[:2]]
        if len(set(involved)) != len(involved):
            unresolved["shared_row"] += 1
            continue

        pairs.extend((base, copy) for base, copy, _ in found)

    scan.pairs = sorted(set(pairs))
    merged = dict(unresolved)
    for reason, count in scan.unresolved.items():
        merged[reason] = merged.get(reason, 0) + count
    scan.unresolved = merged

    for base_rid, copy_rid in scan.pairs[:MAX_EXAMPLES]:
        sample: dict[str, Any] = {"base_rid": base_rid, "copy_rid": copy_rid}
        for column in scaled[:2]:
            sample[column] = {
                "base": safe_text(by_rid[base_rid][column], 40),
                "copy": safe_text(by_rid[copy_rid][column], 40),
            }
        scan.examples.append(sample)
    return scan