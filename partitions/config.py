"""Configuration lue depuis les variables d'environnement."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default)).resolve()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "oui", "on")


@dataclass(frozen=True)
class Settings:
    # Dossier des partitions (lecture seule).
    library_dir: Path = field(default_factory=lambda: _env_path("PARTITIONS_LIBRARY_DIR", "/library"))
    # Base SQLite, miniatures, cache de rendu.
    data_dir: Path = field(default_factory=lambda: _env_path("PARTITIONS_DATA_DIR", "/data"))
    # Dossier cible des exports « copie » (optionnel ; vide = désactivé).
    export_dir: Path | None = field(
        default_factory=lambda: _env_path("PARTITIONS_EXPORT_DIR", os.environ["PARTITIONS_EXPORT_DIR"])
        if os.environ.get("PARTITIONS_EXPORT_DIR") else None
    )
    username: str = field(default_factory=lambda: os.environ.get("PARTITIONS_USER", "admin"))
    password: str = field(default_factory=lambda: os.environ.get("PARTITIONS_PASSWORD", ""))
    # Intervalle de scrutation du dossier, en secondes (0 = uniquement à la demande).
    scan_interval: int = field(default_factory=lambda: max(0, _env_int("PARTITIONS_SCAN_INTERVAL", 300)))
    # OCR des pages sans texte et des images.
    ocr: bool = field(default_factory=lambda: _env_bool("PARTITIONS_OCR", True))
    ocr_lang: str = field(default_factory=lambda: os.environ.get("PARTITIONS_OCR_LANG", "lat+fra"))
    ocr_max_pages: int = field(default_factory=lambda: max(0, _env_int("PARTITIONS_OCR_MAX_PAGES", 30)))
    # Taille maximale d'un fichier indexé (Mo).
    max_file_mb: int = field(default_factory=lambda: max(1, _env_int("PARTITIONS_MAX_FILE_MB", 500)))

    @property
    def auth_enabled(self) -> bool:
        return bool(self.password)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "partitions.db"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def render_dir(self) -> Path:
        return self.data_dir / "render"
