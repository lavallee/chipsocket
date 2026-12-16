"""Where receipts and harvest lines go, and how they are read back.

A sink is any callable that takes one record. Two are provided: one file, or
one file per UTC day with finished days compressed. ``load_receipts`` reads
either layout back, so a report never cares which one wrote it.
"""

from __future__ import annotations

import glob
import gzip
import json
import os
import shutil
import tempfile
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _dump(document: dict[str, Any]) -> str:
    return json.dumps(document, separators=(",", ":"), default=str) + "\n"


class JsonlSink:
    """Append one JSON document per line to one file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def __call__(self, document: dict[str, Any]) -> None:
        line = _dump(document)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)


class DailyJsonlSink:
    """One ``<prefix>-YYYY-MM-DD.jsonl`` per UTC day; earlier days gzipped.

    A receipt for every call adds up: one estate build wrote ~40 MB of receipts
    six times a day and filled a volume. JSON receipts compress about twelve to
    one and a finished day is never appended to again, so at the first write of
    a new day every earlier day's file is compressed in place. ``load_receipts``
    reads both forms.
    """

    def __init__(
        self,
        directory: str | Path,
        prefix: str,
        *,
        compress_previous: bool = True,
        clock: Callable[[], float] | None = None,
    ):
        self.directory = Path(directory)
        self.prefix = prefix
        self.compress_previous = compress_previous
        self.clock = clock or time.time
        self._day: str | None = None
        self._lock = threading.Lock()

    def _today(self) -> str:
        return datetime.fromtimestamp(self.clock(), tz=UTC).strftime("%Y-%m-%d")

    def path_for(self, day: str) -> Path:
        return self.directory / f"{self.prefix}-{day}.jsonl"

    def _rotate_locked(self, today: str) -> list[Path]:
        done: list[Path] = []
        if not self.directory.exists():
            return done
        for f in sorted(self.directory.glob(f"{self.prefix}-*.jsonl")):
            if f == self.path_for(today):
                continue
            gz = f.with_suffix(".jsonl.gz")
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=self.directory,
                    prefix=f".{gz.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_fh:
                    tmp_path = Path(tmp_fh.name)
                with gzip.open(tmp_path, "wb", compresslevel=6) as dst:
                    if gz.exists():
                        with gzip.open(gz, "rb") as prev:
                            shutil.copyfileobj(prev, dst)
                    with f.open("rb") as src:
                        shutil.copyfileobj(src, dst)
                os.replace(tmp_path, gz)
                tmp_path = None
                f.unlink()
                done.append(gz)
            except (OSError, EOFError, zlib.error):
                pass
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
        return done

    def rotate(self, today: str | None = None) -> list[Path]:
        """Compress every day but ``today``. Returns the files compressed."""
        with self._lock:
            return self._rotate_locked(today or self._today())

    def __call__(self, document: dict[str, Any]) -> None:
        line = _dump(document)
        with self._lock:
            today = self._today()
            if today != self._day:
                self.directory.mkdir(parents=True, exist_ok=True)
                if self.compress_previous:
                    self._rotate_locked(today)
                self._day = today
            with self.path_for(today).open("a", encoding="utf-8") as fh:
                fh.write(line)


def _files(path: str | Path) -> list[Path]:
    p = Path(path)
    if p.is_file():
        return [p]
    if p.is_dir():
        return sorted(list(p.glob("*.jsonl")) + list(p.glob("*.jsonl.gz")), key=lambda f: f.name)
    # A glob (including multi-segment or recursive patterns), deduplicated.
    return sorted({Path(m) for m in glob.glob(str(path), recursive=True) if Path(m).is_file()})


def iter_receipts(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield records from a ``.jsonl``, a ``.jsonl.gz``, a directory of them, or a glob."""
    for f in _files(path):
        opener = gzip.open if f.name.endswith(".gz") else open
        with opener(f, "rt", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if line.strip():
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ValueError(f"{f}:{lineno}: invalid JSON: {exc.msg}") from exc


def load_receipts(path: str | Path) -> list[dict[str, Any]]:
    """``iter_receipts`` as a list. A missing path is an empty list, not an error."""
    return list(iter_receipts(path))
