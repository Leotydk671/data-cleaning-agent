from __future__ import annotations

import contextlib
import datetime as dt
import decimal
import hashlib
import json
import os
import secrets
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterator

from .errors import fail


def _json_default(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return {"__decimal__": str(value)}
    if isinstance(value, dt.datetime):
        return {"__datetime__": value.isoformat(), "tz": str(value.tzinfo)}
    if isinstance(value, dt.date):
        return {"__date__": value.isoformat()}
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=_json_default,
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def safe_text(value: Any, limit: int = 240) -> str:
    text = str(value)
    rendered: list[str] = []
    for character in text:
        codepoint = ord(character)
        category = unicodedata.category(character)
        if character in "\n\r\t" or category in {"Cc", "Cf", "Cs", "Co", "Cn"}:
            rendered.append(f"\\u{codepoint:04x}")
        elif unicodedata.bidirectional(character) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}:
            rendered.append(f"\\u{codepoint:04x}")
        else:
            rendered.append(character)
        if len(rendered) >= limit:
            rendered.append("...")
            break
    return "".join(rendered)


def is_reparse_point(path: Path) -> bool:
    try:
        file_stat = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(file_stat.st_mode):
        return True
    attribute = getattr(file_stat, "st_file_attributes", 0)
    return bool(attribute & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def ensure_inside_plain(root: Path, candidate: Path) -> Path:
    root = root.resolve()
    candidate = candidate.resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError:
        fail("path_escape", "resolved path is outside the workspace", path=str(candidate))

    if is_reparse_point(root):
        fail("unsafe_path", "workspace root is a link or reparse point")
    current = root
    for part in candidate.relative_to(root).parts:
        current = current / part
        if current.exists() and is_reparse_point(current):
            fail("unsafe_path", "symlink or reparse point is not allowed", path=str(current))
    return candidate


def safe_join(root: Path, relative: str) -> Path:
    if not relative or Path(relative).is_absolute():
        fail("path_escape", "absolute or empty path is not allowed")
    if ".." in Path(relative).parts:
        fail("path_escape", "parent traversal is not allowed", path=relative)
    return ensure_inside_plain(root, root / relative)


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
