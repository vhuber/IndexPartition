"""Indexation incrémentale du dossier bibliothèque (scrutation périodique + à la demande)."""

from __future__ import annotations

import logging
import shutil
import threading
import time
from dataclasses import dataclass

from . import files
from .config import Settings
from .db import Database, now

log = logging.getLogger("partitions.indexer")


@dataclass
class IndexState:
    phase: str = "idle"  # idle | scan | extract
    current: str = ""
    done: int = 0
    todo: int = 0
    last_scan_at: str | None = None
    last_scan_seconds: float | None = None
    last_error: str | None = None
    added: int = 0
    changed: int = 0
    moved: int = 0
    missing: int = 0
    ocr: bool = False


class Indexer:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.state = IndexState(ocr=settings.ocr and files.ocr_available())
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._run_lock = threading.Lock()

    # ------------------------------------------------------------------ cycle de vie

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="indexer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def trigger(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # ne jamais tuer le thread
                log.exception("Indexation interrompue")
                self.state.last_error = str(exc)
            interval = self.settings.scan_interval or None
            self._wake.wait(timeout=interval)
            self._wake.clear()

    # ------------------------------------------------------------------ travail

    def run_once(self) -> None:
        with self._run_lock:
            started = time.monotonic()
            self.state.last_error = None
            self.scan()
            self.process_pending()
            self.state.phase = "idle"
            self.state.current = ""
            self.state.last_scan_at = now()
            self.state.last_scan_seconds = round(time.monotonic() - started, 1)

    def scan(self) -> None:
        root = self.settings.library_dir
        self.state.phase = "scan"
        self.state.added = self.state.changed = self.state.moved = self.state.missing = 0
        if not root.is_dir():
            self.state.last_error = f"Dossier bibliothèque introuvable : {root}"
            return
        known = self.db.all_files()
        found = {}
        for rel, st in files.walk_library(root):
            found[rel] = st

        # Absents d'abord, pour reconnaître ensuite les fichiers déplacés.
        gone = [r["id"] for p, r in known.items() if p not in found and r["status"] != "missing"]
        self.db.mark_missing(gone)
        self.state.missing = len(gone)

        for rel, st in found.items():
            if self._stop.is_set():
                return
            row = known.get(rel)
            if row is None:
                self.state.current = rel
                moved = None
                try:
                    moved = self.db.find_missing_by_hash(files.sha256_of(root / rel))
                except OSError:
                    pass
                if moved is not None:
                    self.db.move_document(moved["id"], rel, st.st_size, st.st_mtime)
                    self.state.moved += 1
                    log.info("Déplacé : %s -> %s", moved["path"], rel)
                else:
                    self.db.add_document(rel, files.kind_of(rel), st.st_size, st.st_mtime)
                    self.state.added += 1
            elif row["size"] != st.st_size or abs(row["mtime"] - st.st_mtime) > 1e-3 or row["status"] == "missing":
                self.db.mark_pending(row["id"], st.st_size, st.st_mtime)
                self.state.changed += 1

    def process_pending(self) -> None:
        self.state.phase = "extract"
        self.state.done = 0
        self.state.todo = self.db.stats()["pending"]
        thumbs = self.settings.thumbs_dir
        thumbs.mkdir(parents=True, exist_ok=True)
        max_bytes = self.settings.max_file_mb * 1024 * 1024
        while not self._stop.is_set():
            batch = self.db.pending(20)
            if not batch:
                break
            for row in batch:
                if self._stop.is_set():
                    return
                self.state.current = row["path"]
                try:
                    path = files.safe_join(self.settings.library_dir, row["path"])
                    if path.stat().st_size > max_bytes:
                        raise ValueError(f"Fichier trop volumineux (> {self.settings.max_file_mb} Mo)")
                    sha = files.sha256_of(path)
                    result = files.extract(
                        path, row["kind"], self.settings.ocr, self.settings.ocr_lang, self.settings.ocr_max_pages
                    )
                    if result.thumbnail:
                        (thumbs / f"{row['id']}.png").write_bytes(result.thumbnail)
                    shutil.rmtree(self.settings.render_dir / str(row["id"]), ignore_errors=True)
                    self.db.store_extraction(row["id"], sha, result.pages)
                except Exception as exc:
                    log.warning("Échec d'indexation de %s : %s", row["path"], exc)
                    self.db.set_error(row["id"], str(exc) or exc.__class__.__name__)
                self.state.done += 1

    def status(self) -> dict:
        s = self.state
        return {
            "phase": s.phase, "current": s.current, "done": s.done, "todo": s.todo,
            "last_scan_at": s.last_scan_at, "last_scan_seconds": s.last_scan_seconds, "last_error": s.last_error,
            "added": s.added, "changed": s.changed, "moved": s.moved, "missing": s.missing,
            "ocr": s.ocr, "counts": self.db.stats(),
        }
