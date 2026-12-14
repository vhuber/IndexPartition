"""Mesure la mémoire (RSS, tracemalloc) pendant l'indexation de PDF synthétiques.

Usage : python scripts/mesure_memoire.py [--docs 400] [--pages 4] [--every 50] [--tracemalloc]

Chaque PDF contient du texte et une image raster unique (bruit), ce qui remplit le cache
de MuPDF comme le feraient des partitions scannées. L'OCR est désactivé (pas de tesseract requis).
"""

from __future__ import annotations

import argparse
import gc
import os
import random
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymupdf  # noqa: E402

from partitions.config import Settings  # noqa: E402
from partitions.db import Database  # noqa: E402
from partitions.indexer import Indexer  # noqa: E402


def rss_mb() -> float:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return float("nan")


def make_library(root: Path, n: int, pages: int, seed: int = 1) -> None:
    """Un gabarit (texte + image raster de bruit par page) copié n fois, chaque copie rendue unique."""
    rnd = random.Random(seed)
    doc = pymupdf.open()
    for p in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 60), f"Kyrie eleison page {p} " + "Gloria in excelsis Deo " * 3, fontsize=11)
        pix = pymupdf.Pixmap(pymupdf.csGRAY, 600, 600, rnd.randbytes(600 * 600), False)
        page.insert_image(pymupdf.Rect(50, 100, 545, 595), pixmap=pix)
    template = doc.tobytes(deflate=True)
    doc.close()
    for i in range(n):
        sub = root / f"dossier{i % 20:02d}"
        sub.mkdir(parents=True, exist_ok=True)
        # Commentaire final : empreinte et taille différentes, contenu identique.
        (sub / f"partition{i:05d}.pdf").write_bytes(template + f"%{i}\n".encode())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=400)
    ap.add_argument("--pages", type=int, default=4)
    ap.add_argument("--every", type=int, default=50)
    ap.add_argument("--tracemalloc", action="store_true")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        lib, data = Path(tmp, "lib"), Path(tmp, "data")
        data.mkdir()
        t0 = time.monotonic()
        make_library(lib, args.docs, args.pages)
        print(f"{args.docs} PDF x {args.pages} p. générés en {time.monotonic() - t0:.1f} s")
        os.environ["PARTITIONS_OCR"] = "0"
        settings = Settings(library_dir=lib, data_dir=data, ocr=False)
        db = Database(settings.db_path)
        idx = Indexer(settings, db)
        gc.collect()
        if args.tracemalloc:
            tracemalloc.start(10)
        base = rss_mb()
        print(f"RSS avant indexation : {base:.0f} Mo")

        # Échantillonnage : on enveloppe store_extraction pour mesurer tous les `every` documents.
        orig = db.store_extraction
        count = 0
        samples = []

        def wrapped(*a, **kw):
            nonlocal count
            orig(*a, **kw)
            count += 1
            if count % args.every == 0:
                r = rss_mb()
                samples.append((count, r))
                print(f"  {count:6d} docs  RSS {r:7.1f} Mo  (+{r - base:6.1f})")

        db.store_extraction = wrapped
        idx.scan()
        idx.process_pending()
        gc.collect()
        end = rss_mb()
        print(f"RSS après : {end:.0f} Mo (+{end - base:.0f})")
        if len(samples) >= 4:
            half = samples[len(samples) // 2]
            slope = (samples[-1][1] - half[1]) / max(1, samples[-1][0] - half[0]) * 1000
            print(f"Pente seconde moitié : {slope:.1f} Mo / 1000 docs")
        if args.tracemalloc:
            snap = tracemalloc.take_snapshot()
            cur, peak = tracemalloc.get_traced_memory()
            print(f"tracemalloc (tas Python) : courant {cur / 2**20:.1f} Mo, pic {peak / 2**20:.1f} Mo")
            for stat in snap.statistics("lineno")[:8]:
                print("  ", stat)
        db.close()


if __name__ == "__main__":
    main()
