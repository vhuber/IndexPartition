"""Non-régression : la mémoire ne doit pas croître avec le nombre de documents indexés.

Sans vidage du cache MuPDF, ~1 Mo par document rendu restait en mémoire (mesuré :
+340 Mo pour 300 PDF, sans plafond). Voir scripts/mesure_memoire.py pour la mesure complète.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from partitions import files
from partitions.config import Settings
from partitions.db import Database
from partitions.indexer import Indexer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mesure_memoire import make_library, rss_mb  # noqa: E402

pytestmark = pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="RSS lu dans /proc (Linux)")


def test_extract_ne_garde_pas_de_memoire(tmp_path):
    make_library(tmp_path, 150, 4)
    paths = sorted(tmp_path.rglob("*.pdf"))
    for p in paths[:10]:  # échauffement : allocations initiales de MuPDF
        files.extract(p, "pdf", False, "lat", 0)
    before = rss_mb()
    for p in paths[10:]:
        files.extract(p, "pdf", False, "lat", 0)
    # Avant correction : ~+150 Mo ; après : quelques Mo.
    assert rss_mb() - before < 30


def test_indexation_complete_memoire_bornee(tmp_path):
    lib, data = tmp_path / "lib", tmp_path / "data"
    data.mkdir()
    make_library(lib, 150, 4)
    settings = Settings(library_dir=lib, data_dir=data, ocr=False)
    db = Database(settings.db_path)
    try:
        before = rss_mb()
        idx = Indexer(settings, db)
        idx.scan()
        idx.process_pending()
        assert db.stats()["pending"] == 0
        assert rss_mb() - before < 40
    finally:
        db.close()
