#!/usr/bin/env python3
"""Record the code/data fingerprint of a run before it starts.

This is deliberately a sidecar, not a product feature: it never reads the
oracle and never touches the workspace. The report and this file must be kept
together when a run is cited as evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record a pre-run provenance fingerprint")
    parser.add_argument("--out", required=True, help="where to write provenance JSON")
    parser.add_argument("--csv", help="input CSV to hash")
    parser.add_argument("--model", default="", help="model string used by the run")
    return parser.parse_args()


def git(*args: str) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=False)
    except FileNotFoundError:
        return None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str | None:
    try:
        return sha256_bytes(path.read_bytes())
    except OSError:
        return None


def main() -> int:
    args = parse_args()
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)

    result = git("rev-parse", "HEAD")
    if result is None or result.returncode != 0:
        provenance = {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "git_available": False,
            "note": "Git metadata unavailable; CSV/model fields are still recorded.",
        }
    else:
        head = result.stdout.decode("utf-8", "replace").strip()
        branch = (git("rev-parse", "--abbrev-ref", "HEAD") or result).stdout.decode("utf-8", "replace").strip()
        status = (git("status", "--porcelain=v1", "-z") or result).stdout
        diff = (git("diff", "HEAD", "--binary") or result).stdout
        untracked_raw = (git("ls-files", "--others", "--exclude-standard", "-z") or result).stdout
        untracked: list[dict[str, object]] = []
        for raw in untracked_raw.split(b"\0"):
            if not raw:
                continue
            relative = raw.decode("utf-8", "replace")
            path = ROOT / relative
            if not path.is_file():
                continue
            untracked.append({
                "path": relative,
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            })
        untracked.sort(key=lambda item: str(item["path"]))
        provenance = {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "git_available": True,
            "git_head": head,
            "git_branch": branch,
            "git_status_sha256": sha256_bytes(status),
            "git_diff_head_sha256": sha256_bytes(diff),
            "git_diff_head_bytes": len(diff),
            "untracked": untracked,
        }

    if args.csv:
        csv_path = Path(args.csv)
        if not csv_path.is_absolute():
            csv_path = ROOT / csv_path
        provenance["csv_path"] = str(csv_path)
        provenance["csv_sha256"] = sha256_file(csv_path)
    if args.model:
        provenance["model"] = args.model
    provenance["pi_coding_agent"] = "1.4.0"
    provenance["pi_ai"] = "1.4.0"
    patch = ROOT / "agent" / "patches" / "@earendil-works+pi-ai+1.4.0.patch"
    provenance["retry_patch_sha256"] = sha256_file(patch)
    provenance["note"] = (
        "Fingerprint before the run. Do not change tracked or untracked source files "
        "while the run is in progress."
    )

    out.write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "path": str(out),
        "git_head": provenance.get("git_head"),
        "status_sha256": provenance.get("git_status_sha256", "")[:16],
        "diff_sha256": provenance.get("git_diff_head_sha256", "")[:16],
        "untracked_files": len(provenance.get("untracked", [])),
        "csv_sha256": (provenance.get("csv_sha256") or "")[:16],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
