"""Autosave and crash recovery.

While a project has unsaved changes a copy is written to the application data
folder. The copy is deleted on a normal save or exit, so any copy whose lock
is no longer held belongs to a session that ended unexpectedly.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QLockFile

from ..core.project import Project, ProjectError, from_dict, to_dict, write_atomic


@dataclass
class Recovered:
    project: Project
    original: Path | None
    name: str
    saved_at: datetime
    file: Path


class RecoveryStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.file = folder / f"{uuid.uuid4().hex}.recovery"
        self._lock = self._make_lock(self.file)
        self._lock.tryLock(0)

    @staticmethod
    def _make_lock(file: Path) -> QLockFile:
        lock = QLockFile(str(file.with_suffix(".lock")))
        lock.setStaleLockTime(0)  # never by age; a lock is stale once its process has ended
        return lock

    def write(self, project: Project, original: Path | None, name: str) -> None:
        payload = {"original": str(original) if original else None, "name": name, "project": to_dict(project)}
        write_atomic(self.file, json.dumps(payload, ensure_ascii=False))

    def clear(self) -> None:
        self.file.unlink(missing_ok=True)

    def close(self) -> None:
        self.clear()
        self._lock.unlock()

    def find(self) -> list[Recovered]:
        """Copies left behind by sessions that are no longer running, newest first."""
        found = []
        for file in self.folder.glob("*.recovery"):
            if file == self.file:
                continue
            lock = self._make_lock(file)
            if not lock.tryLock(0):
                continue  # another window is using it
            try:
                raw = json.loads(file.read_text(encoding="utf-8"))
                original = Path(raw["original"]) if raw["original"] else None
                saved = datetime.fromtimestamp(file.stat().st_mtime)
                found.append(Recovered(from_dict(raw["project"]), original, str(raw["name"]), saved, file))
            except (OSError, ValueError, KeyError, TypeError, ProjectError):
                file.replace(file.with_suffix(".unreadable"))  # kept for diagnosis, not offered again
            finally:
                lock.unlock()
        return sorted(found, key=lambda r: r.saved_at, reverse=True)
