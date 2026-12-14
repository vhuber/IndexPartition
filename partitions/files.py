"""Fichiers : confinement des chemins, extraction de texte (et OCR), miniatures, rendu, fusion."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pymupdf

log = logging.getLogger("partitions.files")

PDF_EXT = {".pdf"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
SKIP_DIRS = {"@eaDir", "#recycle", "#snapshot", "@tmp", "@Recycle", ".Trash", "lost+found"}
RENDER_WIDTHS = (400, 900, 1400, 2000)
MIN_TEXT_CHARS = 20  # en dessous, une page est considérée sans couche texte

pymupdf.TOOLS.mupdf_display_errors(False)


def release_mupdf_cache() -> None:
    """Vide le cache interne de MuPDF (images décodées, polices, objets).

    Mesuré : sans cela, chaque document rendu laisse ~1 Mo dans ce cache, sans plafond,
    même après doc.close() (≈ +1,8 Go pour 1 800 PDF). À appeler après chaque document.
    """
    pymupdf.TOOLS.store_shrink(100)


class PathError(ValueError):
    pass


def kind_of(name: str) -> str | None:
    ext = os.path.splitext(name)[1].lower()
    if ext in PDF_EXT:
        return "pdf"
    if ext in IMAGE_EXT:
        return "image"
    return None


def safe_join(root: Path, rel: str) -> Path:
    """Résout `rel` sous `root` et refuse toute sortie (.., absolu, lien symbolique externe)."""
    if not rel or "\x00" in rel or rel.startswith(("/", "\\")):
        raise PathError("Chemin invalide")
    parts = PurePosixPath(rel.replace("\\", "/")).parts
    if any(p in ("..", "") for p in parts) or re.match(r"^[A-Za-z]:", rel):
        raise PathError("Chemin invalide")
    root = root.resolve()
    target = (root / Path(*parts)).resolve()
    if not target.is_relative_to(root):
        raise PathError("Chemin hors de la bibliothèque")
    return target


def walk_library(root: Path):
    """Itère (chemin relatif POSIX, stat) des fichiers pris en charge, sans suivre les liens hors racine."""
    root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        for name in sorted(filenames):
            if name.startswith((".", "~$")) or kind_of(name) is None:
                continue
            full = Path(dirpath) / name
            try:
                if full.is_symlink() and not full.resolve().is_relative_to(root):
                    continue
                st = full.stat()
            except OSError:
                continue
            yield full.relative_to(root).as_posix(), st


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def open_document(path: Path, kind: str) -> pymupdf.Document:
    """Ouvre un PDF, ou une image convertie en PDF d'une page."""
    doc = pymupdf.open(str(path))
    if kind == "image":
        pdf_bytes = doc.convert_to_pdf()
        doc.close()
        doc = pymupdf.open("pdf", pdf_bytes)
    if doc.needs_pass:
        doc.close()
        raise ValueError("PDF protégé par mot de passe")
    return doc


@dataclass
class Extraction:
    pages: list[tuple[str, bool]]  # (texte, issu de l'OCR)
    thumbnail: bytes


def _ocr_page(page: pymupdf.Page, lang: str) -> str:
    import pytesseract
    from PIL import Image

    pix = page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    # pytesseract appelle le binaire tesseract sans shell.
    return pytesseract.image_to_string(image, lang=lang, timeout=120)


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def extract(path: Path, kind: str, ocr: bool, ocr_lang: str, ocr_max_pages: int) -> Extraction:
    doc = open_document(path, kind)
    try:
        pages: list[tuple[str, bool]] = []
        ocr_done = 0
        use_ocr = ocr and ocr_available()
        for page in doc:
            text = page.get_text("text") if kind == "pdf" else ""
            if len(text.strip()) < MIN_TEXT_CHARS and use_ocr and ocr_done < ocr_max_pages:
                try:
                    ocr_text = _ocr_page(page, ocr_lang).strip()
                    ocr_done += 1
                    # On garde le texte natif s'il existe et que l'OCR n'apporte rien de plus long.
                    if len(ocr_text) > len(text.strip()):
                        pages.append((ocr_text, True))
                        continue
                except Exception as exc:  # OCR facultatif : on garde le texte natif
                    log.warning("OCR impossible pour %s p.%d : %s", path.name, page.number + 1, exc)
            pages.append((text.strip(), False))
        thumb = render_png(doc, 0, 300) if doc.page_count else b""
        return Extraction(pages=pages, thumbnail=thumb)
    finally:
        doc.close()
        release_mupdf_cache()


def render_png(doc: pymupdf.Document, index: int, width: int) -> bytes:
    page = doc[index]
    zoom = width / max(page.rect.width, 1)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return pix.tobytes("png")


def extract_pages_pdf(path: Path, kind: str, first: int, last: int) -> bytes:
    """PDF contenant les pages [first, last] (numérotées à partir de 1)."""
    src = open_document(path, kind)
    try:
        first, last = clamp_range(first, last, src.page_count)
        out = pymupdf.open()
        out.insert_pdf(src, from_page=first - 1, to_page=last - 1)
        data = out.tobytes(garbage=3, deflate=True)
        out.close()
        return data
    finally:
        src.close()
        release_mupdf_cache()


def clamp_range(first: int | None, last: int | None, count: int) -> tuple[int, int]:
    first = max(1, min(first or 1, count))
    last = max(first, min(last or count, count))
    return first, last


def sanitize_filename(name: str, max_len: int = 120) -> str:
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:max_len].rstrip(" .") or "sans titre"


def unique_dir(parent: Path, name: str) -> Path:
    candidate = parent / name
    n = 2
    while candidate.exists():
        candidate = parent / f"{name} ({n})"
        n += 1
    return candidate
