from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .errors import fail


METHOD = "mad_modified_z"
SCALE_CONSTANT = 1.4826
DEFAULT_K = 3.5
MIN_K = 3.0
MAX_K = 10.0
MIN_VALID = 20
MAX_EXAMPLES_PER_SIDE = 3
MAX_EXAMPLES_PER_COLUMN = 6
MAX_EXAMPLES_GLOBAL = 40
CANDIDATE_RATE_WARN = 0.05
MASS_AT_MEDIAN_WARN = 0.40
HALF_MAD_MIN = 0.5
HALF_MAD_MAX = 2.0
CLUSTERED_SHARE = 0.5
CLUSTERED_MIN = 10

_ID_NAME = re.compile(r"(^|[_\W])(id|ids|code|codes|key|keys|zip|postal|phone|no)([_\W]|$)", re.IGNORECASE)
_LEADING_ZERO = re.compile(r"^0\d+$")


def validate_k(k: Any) -> float:
    if k is None:
        return DEFAULT_K
    if isinstance(k, bool) or not isinstance(k, (int, float)):
        fail("invalid_k", "k must be a finite number from 3.0 to 10.0")
    value = float(k)
    if not math.isfinite(value) or value < MIN_K or value > MAX_K:
        fail("invalid_k", "k must be a finite number from 3.0 to 10.0", k=value)
    return value


def _plain(value: Any) -> int | float:
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value  # type: ignore[return-value]


def _not_applicable(column: str, reason: str, counts: dict[str, int], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    result = {
        "column": column,
        "method": METHOD,
        "status": "not_applicable",
        "reason": reason,
        "is_domain_bound": False,
        **counts,
        "candidate_count": 0,
        "count_low": 0,
        "count_high": 0,
        "rate": 0.0,
        "warnings": [],
        "examples": [],
    }
    if extra:
        result.update(extra)
    return result


def _half_mad_ratio(values: pd.Series, median: float) -> float | None:
    below = median - values[values < median]
    above = values[values > median] - median
    low = float(below.median()) if len(below) else 0.0
    high = float(above.median()) if len(above) else 0.0
    if high <= 0.0:
        return None
    return low / high


def _examples_for_side(rids: list[int], values: list[float], side: str, limit: int) -> list[dict[str, Any]]:
    if not rids:
        return []
    pairs = list(zip(rids, values))
    pairs.sort(key=lambda pair: pair[1], reverse=(side == "high"))
    extreme = pairs[:2]
    closest = pairs[-1] if len(pairs) > 2 else None
    chosen = extreme[:]
    if closest is not None and closest not in chosen:
        chosen.append(closest)
    chosen = chosen[:limit]
    return [{"rid": int(rid), "value": _plain(value), "side": side} for rid, value in chosen]


def _column_result(column: str, series: pd.Series, frame: pd.DataFrame, k: float, k_source: str) -> dict[str, Any]:
    n_total = int(len(series))
    n_missing = int(series.isna().sum())
    counts = {"n_total": n_total, "n_valid": 0, "n_missing": n_missing, "n_nonfinite": 0, "n_non_numeric": 0}

    if pd.api.types.is_bool_dtype(series):
        return _not_applicable(column, "non_numeric", counts)
    if pd.api.types.is_datetime64_any_dtype(series):
        return _not_applicable(column, "non_numeric", counts)

    non_null = series[~series.isna()]
    if len(non_null) == 0:
        return _not_applicable(column, "no_values", counts)

    raw_text: pd.Series | None = None
    if pd.api.types.is_numeric_dtype(series):
        numeric = pd.to_numeric(non_null, errors="coerce")
    else:
        raw_text = non_null.astype(str)
        numeric = pd.to_numeric(non_null, errors="coerce")
        n_non_numeric = int(numeric.isna().sum())
        counts["n_non_numeric"] = n_non_numeric
        if n_non_numeric and n_non_numeric / len(non_null) > 0.05:
            return _not_applicable(column, "non_numeric", counts)
        if raw_text is not None and len(raw_text):
            leading_zero = float(raw_text.map(lambda value: bool(_LEADING_ZERO.fullmatch(value.strip()))).mean())
            if leading_zero >= 0.5:
                return _not_applicable(column, "id_like", counts, {"leading_zero_rate": round(leading_zero, 6)})

    values = numeric.dropna()
    finite_mask = np.isfinite(values.to_numpy(dtype="float64"))
    counts["n_valid"] = int(finite_mask.sum())
    counts["n_nonfinite"] = int((~finite_mask).sum())
    valid = values[finite_mask]
    if len(valid) < MIN_VALID:
        return _not_applicable(column, "insufficient_sample", counts)

    n_unique = int(valid.nunique())
    counts["n_unique"] = n_unique
    if n_unique < 2:
        return _not_applicable(column, "constant", counts)
    if n_unique <= 10 or _ID_NAME.search(column):
        return _not_applicable(column, "discrete_code" if n_unique <= 10 else "id_like", counts)

    median = float(valid.median())
    absolute = (valid - median).abs()
    mad = float(absolute.median())
    frac_equal_median = float((valid == median).mean())
    warnings: list[str] = []
    if frac_equal_median >= MASS_AT_MEDIAN_WARN:
        warnings.append("mass_at_median")
    if mad == 0.0:
        return _not_applicable(
            column,
            "mad_zero",
            counts,
            {
                "median": _plain(median),
                "mad": 0.0,
                "sigma": 0.0,
                "frac_equal_median": round(frac_equal_median, 6),
                "observed_min": _plain(float(valid.min())),
                "observed_max": _plain(float(valid.max())),
                "warnings": warnings,
            },
        )

    sigma = SCALE_CONSTANT * mad
    flag_lower = median - k * sigma
    flag_upper = median + k * sigma
    low_mask = valid < flag_lower
    high_mask = valid > flag_upper
    count_low = int(low_mask.sum())
    count_high = int(high_mask.sum())
    candidate_count = count_low + count_high
    rate = candidate_count / len(valid)
    if rate > CANDIDATE_RATE_WARN:
        warnings.append("candidate_rate_high")
    half_ratio = _half_mad_ratio(valid, median)
    if half_ratio is None or half_ratio < HALF_MAD_MIN or half_ratio > HALF_MAD_MAX:
        warnings.append("asymmetric")

    candidate_values = valid[low_mask | high_mask]
    if candidate_count >= CLUSTERED_MIN and len(candidate_values):
        top_share = float(candidate_values.value_counts(normalize=True).iloc[0])
        if top_share >= CLUSTERED_SHARE:
            warnings.append("candidates_clustered")

    low_pairs = [(int(frame.at[index, "_rid"]), float(valid.at[index])) for index in valid.index[low_mask]]
    high_pairs = [(int(frame.at[index, "_rid"]), float(valid.at[index])) for index in valid.index[high_mask]]
    low_examples = _examples_for_side([pair[0] for pair in low_pairs], [pair[1] for pair in low_pairs], "low", MAX_EXAMPLES_PER_SIDE)
    high_examples = _examples_for_side([pair[0] for pair in high_pairs], [pair[1] for pair in high_pairs], "high", MAX_EXAMPLES_PER_SIDE)
    examples = (low_examples + high_examples)[:MAX_EXAMPLES_PER_COLUMN]

    expected = len(valid) * math.erfc(k / math.sqrt(2.0))
    return {
        "column": column,
        "method": METHOD,
        "status": "candidates" if candidate_count else "no_candidates",
        "reason": None,
        "is_domain_bound": False,
        "scale_constant": SCALE_CONSTANT,
        "k": k,
        "k_source": k_source,
        "n_total": n_total,
        "n_valid": len(valid),
        "n_missing": n_missing,
        "n_nonfinite": counts["n_nonfinite"],
        "n_non_numeric": counts["n_non_numeric"],
        "n_unique": n_unique,
        "median": _plain(median),
        "mad": _plain(mad),
        "sigma": _plain(sigma),
        "flag_lower": _plain(flag_lower),
        "flag_upper": _plain(flag_upper),
        "count_low": count_low,
        "count_high": count_high,
        "candidate_count": candidate_count,
        "rate": round(rate, 6),
        "expected_if_normal": round(expected, 6),
        "observed_min": _plain(float(valid.min())),
        "observed_max": _plain(float(valid.max())),
        "frac_equal_median": round(frac_equal_median, 6),
        "half_mad_ratio": round(half_ratio, 6) if half_ratio is not None else None,
        "candidate_rids": [int(rid) for rid, _value in low_pairs + high_pairs],
        "examples": examples,
        "examples_omitted": candidate_count > len(examples),
        "warnings": warnings,
    }


def detect_outlier_candidates(frame: pd.DataFrame, k: float | None = None) -> dict[str, Any]:
    """Return MAD modified-z statistics and the full candidate rid set.

    The result is informational. `flag_lower` / `flag_upper` are statistical
    flags, never domain bounds. MAD=0, small samples, identifiers and discrete
    codes are reported as not applicable instead of guessed at.
    """

    value = validate_k(k)
    k_source = "default" if k is None else "user"
    columns: list[dict[str, Any]] = []
    for name in frame.columns:
        column = str(name)
        if column == "_rid":
            continue
        columns.append(_column_result(column, frame[column], frame, value, k_source))
    columns.sort(key=lambda item: item["column"])

    budget = MAX_EXAMPLES_GLOBAL
    ordered = sorted(columns, key=lambda item: (item.get("candidate_count", 0), item.get("rate", 0.0)), reverse=True)
    for item in ordered:
        examples = item.get("examples", [])
        take = min(len(examples), budget)
        if take < len(examples):
            item["examples"] = examples[:take]
            item["examples_omitted"] = True
        budget -= take
    for item in ordered:
        if item.get("examples") and not item.get("examples_omitted"):
            continue
        if item.get("examples"):
            continue
        item["examples"] = []

    with_candidates = [item for item in columns if item.get("status") == "candidates"]
    not_applicable = [item for item in columns if item.get("status") == "not_applicable"]
    summary = {
        "method": METHOD,
        "scale_constant": SCALE_CONSTANT,
        "k": value,
        "k_source": k_source,
        "min_valid": MIN_VALID,
        "columns_scanned": len(columns),
        "columns_with_candidates": len(with_candidates),
        "columns_not_applicable": len(not_applicable),
        "candidate_count": sum(int(item.get("candidate_count", 0)) for item in columns),
        "is_domain_bound": False,
        "examples_limit_per_column": MAX_EXAMPLES_PER_COLUMN,
        "examples_limit_global": MAX_EXAMPLES_GLOBAL,
        "note": (
            "Statistical candidates only. A candidate is not an anomaly, not an error, and not a domain bound. "
            "Absence of candidates does not mean the column is clean. MAD is blind to in-range noise and can miss "
            "bimodal data when the median falls in a gap."
        ),
    }
    return {"columns": columns, "summary": summary, "untrusted_content": True}