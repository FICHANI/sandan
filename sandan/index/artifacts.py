"""
Owner: index/artifacts.py. Axioms: A1, A13.

Input-directory resolution follows spec §7 fallback:
    1. explicit override (operator supplied)
    2. defaults input dir ("input/")
    3. cwd
    4. none → caller blocks dependent assessment (A14 still requires a card,
       so s1_read emits a REJECT act instead)

All reads are bounded by the caller's max_bytes; truncation is reported, not
hidden. Hashing is best-effort — a read error yields sha256=None and the
artifact is still listed (missing content is itself a finding).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_INPUT_DIR = "input"
SKIP_NAMES = frozenset({".git", ".svn", ".hg", ".bzr", "__pycache__",
                        "node_modules", ".venv", "venv"})


class ArtifactError(Exception):
    pass


@dataclass
class Artifact:
    path: str
    size: int
    sha256: str | None = None
    error: str | None = None

    @property
    def expandable(self) -> bool:
        return self.error is None and self.size >= 0


def locate_input_dir(
    cfg: dict, *, override: str | Path | None = None
) -> tuple[Path | None, str, str | None]:
    """Resolve stage 1 input dir with fallback.

    Returns (path, source, blocked_reason):
        (Path, "explicit", None)  — override was readable
        (Path, "input",    None)  — defaults input dir was readable
        (Path, "cwd",      None)  — fell back to cwd
        (None, None, "<reason>")  — nothing readable; caller blocks
    """

    if override is not None:
        p = Path(override)
        if p.is_dir() and os.access(p, os.R_OK | os.X_OK):
            return p, "explicit", None
        return None, None, f"explicit dir not readable: {p}"

    default = Path(DEFAULT_INPUT_DIR)
    if default.is_dir() and os.access(default, os.R_OK | os.X_OK):
        return default, "input", None

    cwd = Path.cwd()
    if cwd.is_dir() and os.access(cwd, os.R_OK | os.X_OK):
        return cwd, "cwd", None

    return None, None, "no readable input dir and cwd not accessible"


def list_dir(root: Path, *, max_files: int = 500) -> list[Artifact]:
    """List files under root (recursive, one level of skip dirs).

    Bounded by max_files; the card notes truncation. Never raises for a
    single unreadable file — the artifact is recorded with error set.
    """

    if not isinstance(root, Path):
        root = Path(root)
    out: list[Artifact] = []
    if not root.is_dir():
        raise ArtifactError(f"not a directory: {root}")

    for dirpath, dirnames, filenames in os.walk(root):
        # prune skip dirs and anything hidden at the directory level
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_NAMES and not d.startswith(".")
        )
        for name in sorted(filenames):
            if len(out) >= max_files:
                return out
            full = Path(dirpath) / name
            rel = str(full.relative_to(root))
            try:
                st = full.stat()
                size = st.st_size
            except OSError as e:
                out.append(Artifact(path=rel, size=-1,
                                    error=f"stat:{type(e).__name__}"))
                continue
            digest = _sha256_file(full)
            out.append(Artifact(path=rel, size=size, sha256=digest))
    return out


def _sha256_file(path: Path, *, chunk: int = 65536) -> str | None:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def read_artifact(
    root: Path, rel_path: str, *, max_bytes: int = 65536
) -> tuple[str, bool, str | None]:
    """Read an artifact under root. Returns (text, truncated, error)."""
    if not isinstance(root, Path):
        root = Path(root)
    p = (root / rel_path).resolve()
    # Prevent path escape
    try:
        p.relative_to(root.resolve())
    except ValueError:
        return "", False, "path-escape"

    try:
        with p.open("rb") as f:
            raw = f.read(max_bytes + 1)
    except OSError as e:
        return "", False, f"{type(e).__name__}: {e}"

    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    return text, truncated, None