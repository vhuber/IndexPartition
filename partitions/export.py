"""Export d'un dossier de messe : PDF fusionné avec signets, ou copie numérotée dans un dossier du NAS."""

from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath

import pymupdf

from . import files
from .config import Settings


def item_name(number: int, item: dict, width: int) -> str:
    parts = [f"{number:0{width}d}"]
    label = (item.get("label") or item.get("piece_type") or "").strip()
    if label:
        parts.append(label)
    parts.append(item["display_title"])
    if item.get("page_from"):
        first, last = item["page_from"], item.get("page_to") or item["page_from"]
        parts.append(f"p{first}" if first == last else f"p{first}-{last}")
    return " - ".join(parts)


def _usable(items: list[dict]) -> list[dict]:
    return [i for i in items if i["status"] != "missing"]


def folder_name(setlist: dict) -> str:
    return files.sanitize_filename(" - ".join(x for x in (setlist.get("date", ""), setlist["title"]) if x))


def merged_pdf(settings: Settings, setlist: dict) -> bytes:
    items = _usable(setlist["items"])
    if not items:
        raise ValueError("Aucune pièce disponible dans ce dossier")
    width = max(2, len(str(len(items))))
    out = pymupdf.open()
    toc = []
    for number, item in enumerate(items, start=1):
        path = files.safe_join(settings.library_dir, item["path"])
        src = files.open_document(path, item["kind"])
        try:
            first, last = files.clamp_range(item.get("page_from"), item.get("page_to"), src.page_count)
            start = out.page_count + 1
            out.insert_pdf(src, from_page=first - 1, to_page=last - 1)
            toc.append([1, item_name(number, item, width), start])
        finally:
            src.close()
    out.set_toc(toc)
    out.set_metadata({"title": setlist["title"], "creator": "Partitions"})
    data = out.tobytes(garbage=3, deflate=True)
    out.close()
    files.release_mupdf_cache()
    return data


def copy_to_folder(settings: Settings, setlist: dict) -> dict:
    """Copie les pièces numérotées dans <export>/<date - titre>/ ; renvoie le dossier et les fichiers créés."""
    if settings.export_dir is None:
        raise ValueError("Aucun dossier d'export configuré (PARTITIONS_EXPORT_DIR)")
    export_root = settings.export_dir.resolve()
    if not export_root.is_dir():
        raise ValueError("Dossier d'export introuvable")
    items = _usable(setlist["items"])
    if not items:
        raise ValueError("Aucune pièce disponible dans ce dossier")
    target = files.unique_dir(export_root, folder_name(setlist))
    if not target.resolve().is_relative_to(export_root):
        raise ValueError("Dossier d'export invalide")
    target.mkdir()
    width = max(2, len(str(len(items))))
    written = []
    for number, item in enumerate(items, start=1):
        src = files.safe_join(settings.library_dir, item["path"])
        name = files.sanitize_filename(item_name(number, item, width))
        if item.get("page_from"):
            dest = target / f"{name}.pdf"
            dest.write_bytes(files.extract_pages_pdf(src, item["kind"], item["page_from"], item.get("page_to")))
        else:
            dest = target / f"{name}{PurePosixPath(item['path']).suffix.lower()}"
            shutil.copyfile(src, dest)  # contenu seul : les droits/ACL du dossier cible s'appliquent
        written.append(dest.name)
    return {"folder": str(target.relative_to(export_root)), "files": written}
