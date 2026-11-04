"""Deterministic, pure-NumPy KNN imputation core (nan_euclidean semantics).

Only numpy and the standard library are used. No RNG, no I/O, no printing.
Adapted from the data team's ``knn_impute_numeric`` so that it can satisfy the
operator contract: cell-only writes, observable evidence, and replayable output.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np

from .errors import fail

__all__ = ["impute", "holdout_error"]

_BLOCK_SIZE: int = 512
_MAX_NEIGHBORS: int = 50
_STD_EPS: float = 1e-12
_DIST_DECIMALS: int = 9
_MAX_ABS_VALUE: float = 1e100
_MIN_HOLDOUT_CANDIDATES: int = 20
_VALID_STANDARDIZE: tuple[str, ...] = ("none", "zscore")


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool)


def _validate_arrays(
    features: np.ndarray,
    target: np.ndarray,
    fit_mask: np.ndarray,
    apply_mask: np.ndarray,
    tie_ids: np.ndarray,
) -> None:
    if not isinstance(features, np.ndarray) or features.ndim != 2 or features.dtype != np.float64:
        fail("invalid_features", "expected a 2-D float64 array")
    n, f = features.shape
    if f < 1:
        fail("invalid_features", "at least one feature column is required")
    if not isinstance(target, np.ndarray) or target.shape != (n,) or target.dtype != np.float64:
        fail("invalid_target", "expected a float64 array of shape (n,)")
    for name, arr in (("fit_mask", fit_mask), ("apply_mask", apply_mask)):
        if not isinstance(arr, np.ndarray) or arr.shape != (n,) or arr.dtype != np.bool_:
            fail("invalid_mask", "mask must be a bool array of shape (n,)", mask=name)
    if not isinstance(tie_ids, np.ndarray) or tie_ids.shape != (n,) or tie_ids.dtype != np.int64:
        fail("invalid_tie_ids", "expected an int64 array of shape (n,)")
    if np.unique(tie_ids).size != n:
        fail("duplicate_tie_ids", "tie_ids must be unique")
    if (np.abs(features) > _MAX_ABS_VALUE).any() or (np.abs(target) > _MAX_ABS_VALUE).any():
        fail("value_out_of_range", "finite values exceed the supported magnitude", limit=_MAX_ABS_VALUE)


def _validate_params(n_features: int, n_neighbors: int, standardize: str, min_overlap: int) -> None:
    if not _is_int(n_neighbors) or not 1 <= n_neighbors <= _MAX_NEIGHBORS:
        fail("invalid_n_neighbors", "n_neighbors must be an integer in 1..50", n_neighbors=n_neighbors)
    if not _is_int(min_overlap) or not 1 <= min_overlap <= n_features:
        fail("invalid_min_overlap", "min_overlap must be within the feature count", min_overlap=min_overlap)
    if not isinstance(standardize, str) or standardize not in _VALID_STANDARDIZE:
        fail("invalid_standardize", "standardize must be none or zscore", standardize=str(standardize))


def _prepare_matrix(features: np.ndarray, donor_idx: np.ndarray, standardize: str) -> tuple[np.ndarray, np.ndarray]:
    f = features.shape[1]
    masked = np.zeros(f, dtype=bool)
    if standardize == "none":
        return features, masked
    x = features.copy()
    for j in range(f):
        col = features[donor_idx, j]
        vals = col[~np.isnan(col)]
        if vals.size == 0 or vals.min() == vals.max():
            masked[j] = True
            continue
        cnt = vals.size
        mean = math.fsum(vals.tolist()) / cnt
        var = math.fsum(((vals - mean) ** 2).tolist()) / cnt
        std = math.sqrt(var)
        if std < _STD_EPS:
            masked[j] = True
            continue
        x[:, j] = (x[:, j] - mean) / std
    return x, masked


def _impute_impl(
    features: np.ndarray,
    target: np.ndarray,
    fit_mask: np.ndarray,
    apply_mask: np.ndarray,
    tie_ids: np.ndarray,
    n_neighbors: int,
    standardize: str,
    min_overlap: int,
    block_size: int,
) -> tuple[np.ndarray, dict[str, int]]:
    n = features.shape[0]
    target_nan = np.isnan(target)
    recv_mask = apply_mask & target_nan
    donor_mask = fit_mask & ~target_nan
    r_idx = np.flatnonzero(recv_mask)
    d_idx = np.flatnonzero(donor_mask)
    n_r, m = int(r_idx.size), int(d_idx.size)

    x, masked = _prepare_matrix(features, d_idx, standardize)
    active = np.flatnonzero(~masked)
    f_eff = int(active.size)
    zero_var = int(masked.sum())
    part = recv_mask | donor_mask
    masked_cells = int(np.count_nonzero(~np.isnan(features[part][:, masked]))) if zero_var else 0

    xa = x[:, active]
    rt = np.ascontiguousarray(xa[r_idx].T)
    dt = np.ascontiguousarray(xa[d_idx].T)
    r_obs, d_obs = ~np.isnan(rt), ~np.isnan(dt)
    rz, dz = np.where(r_obs, rt, 0.0), np.where(d_obs, dt, 0.0)

    d_tie = tie_ids[d_idx]
    d_tgt = target[d_idx]
    filled = np.full(n, np.nan, dtype=np.float64)
    k = int(n_neighbors)
    min_ov = int(min_overlap)

    filled_count = no_overlap = insufficient = max_overlap = 0

    for s in range(0, n_r, block_size):
        e = min(s + block_size, n_r)
        b = e - s
        ss = np.zeros((b, m), dtype=np.float64)
        nco = np.zeros((b, m), dtype=np.int32)
        for j in range(f_eff):
            both = r_obs[j, s:e, None] & d_obs[j, None, :]
            diff = rz[j, s:e, None] - dz[j, None, :]
            np.multiply(diff, diff, out=diff)
            ss += np.where(both, diff, 0.0)
            nco += both
        elig = nco >= min_ov
        nco_safe = np.where(elig, nco, 1)
        dist = np.sqrt(ss * (f_eff / nco_safe))
        dist[~elig] = np.inf
        key = np.round(dist, _DIST_DECIMALS)

        for bi in range(b):
            cand = np.flatnonzero(elig[bi])
            c = int(cand.size)
            if c == 0:
                no_overlap += 1
                continue
            if c < k:
                insufficient += 1
                continue
            order = np.lexsort((d_tie[cand], key[bi, cand]))
            sel = cand[order[:k]]
            filled[r_idx[s + bi]] = math.fsum(d_tgt[sel].tolist()) / k
            max_overlap = max(max_overlap, int(nco[bi, sel].max()))
            filled_count += 1

    stats: dict[str, int] = {
        "receiver_count": n_r,
        "filled_count": filled_count,
        "unfilled_no_overlap_count": no_overlap,
        "unfilled_insufficient_donors_count": insufficient,
        "donor_count": m,
        "masked_feature_cells": masked_cells,
        "zero_variance_features": zero_var,
        "max_overlap_used": max_overlap,
    }
    return filled, stats


def impute(
    features: np.ndarray,
    target: np.ndarray,
    fit_mask: np.ndarray,
    apply_mask: np.ndarray,
    tie_ids: np.ndarray,
    *,
    n_neighbors: int,
    standardize: str,
    min_overlap: int,
) -> tuple[np.ndarray, dict[str, int]]:
    """Impute missing target values with deterministic nan-euclidean KNN.

    Distance follows sklearn's ``nan_euclidean`` definition on co-observed
    coordinates only; receivers with fewer than ``n_neighbors`` eligible donors
    stay unfilled instead of falling back to a mean.
    """
    _validate_arrays(features, target, fit_mask, apply_mask, tie_ids)
    _validate_params(features.shape[1], n_neighbors, standardize, min_overlap)
    return _impute_impl(
        features, target, fit_mask, apply_mask, tie_ids,
        int(n_neighbors), standardize, int(min_overlap), _BLOCK_SIZE,
    )


def _skipped(reason: str, holdout_count: int = 0, scored_count: int = 0) -> dict[str, Any]:
    return {
        "holdout_count": holdout_count,
        "scored_count": scored_count,
        "knn_mae": None,
        "median_mae": None,
        "relative_improvement": None,
        "skipped": reason,
    }


def holdout_error(
    features: np.ndarray,
    target: np.ndarray,
    fit_mask: np.ndarray,
    apply_mask: np.ndarray,
    tie_ids: np.ndarray,
    *,
    n_neighbors: int,
    standardize: str,
    min_overlap: int,
    holdout_percent: int,
    seed_text: str,
) -> dict[str, Any]:
    """Deterministic hold-out back-test of KNN imputation versus a median baseline.

    Holdout rows are chosen by ``blake2b(seed_text + ":" + tie_id)`` so the sample
    does not depend on any RNG implementation. Only cells that were actually
    imputed are scored; the rest are reported through ``skipped``.
    """
    _validate_arrays(features, target, fit_mask, apply_mask, tie_ids)
    _validate_params(features.shape[1], n_neighbors, standardize, min_overlap)
    if not _is_int(holdout_percent) or not 1 <= holdout_percent <= 50:
        fail("invalid_holdout_percent", "holdout_percent must be an integer in 1..50", value=holdout_percent)
    if not isinstance(seed_text, str):
        fail("invalid_seed_text", "seed_text must be a string")

    seed_prefix = seed_text.encode("utf-8") + b":"
    target_obs = ~np.isnan(target)
    cand_idx = np.flatnonzero(fit_mask & apply_mask & target_obs)
    n_cand = int(cand_idx.size)
    if n_cand < _MIN_HOLDOUT_CANDIDATES:
        return _skipped(f"insufficient_candidates: {n_cand} < {_MIN_HOLDOUT_CANDIDATES}")

    n_hold = max(1, round(n_cand * int(holdout_percent) / 100))
    ranked = sorted(
        (
            hashlib.blake2b(seed_prefix + str(int(tie_ids[i])).encode("ascii"), digest_size=8).hexdigest(),
            int(tie_ids[i]),
            int(i),
        )
        for i in cand_idx
    )
    ho_idx = np.array([item[2] for item in ranked[:n_hold]], dtype=np.int64)
    ho_mask = np.zeros(target.shape[0], dtype=bool)
    ho_mask[ho_idx] = True

    truth_all = target[ho_idx].copy()
    target2 = target.copy()
    target2[ho_idx] = np.nan

    features2 = features
    for j in range(features.shape[1]):
        if np.array_equal(features[:, j], target, equal_nan=True):
            if features2 is features:
                features2 = features.copy()
            features2[ho_idx, j] = np.nan

    filled, _ = impute(
        features2, target2, fit_mask, apply_mask, tie_ids,
        n_neighbors=n_neighbors, standardize=standardize, min_overlap=min_overlap,
    )

    pred = filled[ho_idx]
    ok = ~np.isnan(pred) & np.isfinite(truth_all)
    scored = int(ok.sum())
    if scored == 0:
        return _skipped("no_scored_cells: no holdout cell could be imputed", n_hold, 0)

    base_vals = target[fit_mask & target_obs & ~ho_mask]
    if base_vals.size == 0:
        return _skipped("no_baseline_values: no fit rows remain after holdout", n_hold, scored)
    median = float(np.median(base_vals))

    truth = truth_all[ok]
    knn_mae = math.fsum(np.abs(pred[ok] - truth).tolist()) / scored
    median_mae = math.fsum(np.abs(median - truth).tolist()) / scored
    rel = None if median_mae == 0.0 else (median_mae - knn_mae) / median_mae

    return {
        "holdout_count": int(n_hold),
        "scored_count": scored,
        "knn_mae": round(knn_mae, 6),
        "median_mae": round(median_mae, 6),
        "relative_improvement": None if rel is None else round(rel, 6),
        "skipped": None,
    }