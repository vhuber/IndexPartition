"""Application web FastAPI."""

from __future__ import annotations

import logging
import os
import re
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__, export, files, liturgy
from .config import Settings
from .db import Database
from .indexer import Indexer

log = logging.getLogger("partitions")
STATIC_DIR = Path(__file__).parent / "static"

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
CSRF_HEADER = "partitions"
DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})?$")

Short = Annotated[str, Field(max_length=200)]


class MetaIn(BaseModel):
    title: Short | None = None
    incipit: Annotated[str, Field(max_length=500)] | None = None
    composer: Short | None = None
    piece_type: Short | None = None
    season: Short | None = None
    language: Short | None = None
    source: Short | None = None
    ref: Short | None = None
    notes: Annotated[str, Field(max_length=4000)] | None = None

    @field_validator("*")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value


class SetlistHead(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=200)]
    date: Annotated[str, Field(max_length=10)] = ""
    notes: Annotated[str, Field(max_length=4000)] = ""

    @field_validator("date")
    @classmethod
    def _date(cls, value: str) -> str:
        if not DATE_RE.match(value):
            raise ValueError("Date attendue au format AAAA-MM-JJ")
        return value


class ItemIn(BaseModel):
    doc_id: int
    page_from: Annotated[int, Field(ge=1, le=100000)] | None = None
    page_to: Annotated[int, Field(ge=1, le=100000)] | None = None
    label: Annotated[str, Field(max_length=200)] = ""


class SetlistIn(SetlistHead):
    items: Annotated[list[ItemIn], Field(max_length=200)] = []


def content_disposition(kind: str, filename: str) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]+', "_", filename) or "fichier"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def create_app(settings: Settings | None = None, start_indexer: bool = True) -> FastAPI:
    settings = settings or Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.db_path)
    indexer = Indexer(settings, db)
    basic = HTTPBasic(auto_error=False, realm="Partitions")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not settings.auth_enabled:
            log.warning("PARTITIONS_PASSWORD non défini : interface accessible sans authentification")
        if start_indexer:
            indexer.start()
        yield
        indexer.stop()
        db.close()

    app = FastAPI(title="Partitions", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.db = db
    app.state.indexer = indexer

    def require_auth(creds: HTTPBasicCredentials | None = Depends(basic)) -> None:
        if not settings.auth_enabled:
            return
        ok = creds is not None and secrets.compare_digest(
            creds.username.encode(), settings.username.encode()
        ) & secrets.compare_digest(creds.password.encode(), settings.password.encode())
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentification requise",
                headers={"WWW-Authenticate": 'Basic realm="Partitions", charset="UTF-8"'},
            )

    @app.middleware("http")
    async def security(request: Request, call_next):
        # CSRF : un en-tête personnalisé exige un pré-vol CORS, que l'application n'autorise jamais.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("x-requested-with") != CSRF_HEADER:
                return JSONResponse({"detail": "En-tête manquant"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    protected = [Depends(require_auth)]

    def get_doc(doc_id: int) -> dict:
        doc = db.get(doc_id)
        if not doc:
            raise HTTPException(404, "Document inconnu")
        return doc

    def doc_path(doc: dict) -> Path:
        try:
            path = files.safe_join(settings.library_dir, doc["path"])
        except files.PathError:
            raise HTTPException(400, "Chemin refusé") from None
        if not path.is_file():
            raise HTTPException(404, "Fichier absent de la bibliothèque")
        return path

    # ------------------------------------------------------------------ général

    @app.get("/api/health", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.get("/", dependencies=protected, include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/info", dependencies=protected)
    def info():
        return {
            "version": __version__,
            "auth": settings.auth_enabled,
            "export_enabled": settings.export_dir is not None,
            "ocr": indexer.state.ocr,
            "vocab": {
                "piece_type": liturgy.PIECE_TYPES,
                "season": liturgy.SEASONS,
                "language": liturgy.LANGUAGES,
                "source": liturgy.SOURCES,
            },
            "facets": db.facets(),
        }

    @app.get("/api/status", dependencies=protected)
    def index_status():
        return indexer.status()

    @app.post("/api/rescan", dependencies=protected, status_code=202)
    def rescan():
        indexer.trigger()
        return {"ok": True}

    @app.post("/api/purge-missing", dependencies=protected)
    def purge_missing():
        return {"removed": db.purge_missing()}

    # ------------------------------------------------------------------ documents

    @app.get("/api/docs", dependencies=protected)
    def search(
        q: Annotated[str, Query(max_length=300)] = "",
        piece_type: Annotated[str, Query(max_length=200)] = "",
        season: Annotated[str, Query(max_length=200)] = "",
        language: Annotated[str, Query(max_length=200)] = "",
        source: Annotated[str, Query(max_length=200)] = "",
        composer: Annotated[str, Query(max_length=200)] = "",
        untagged: bool = False,
        missing: bool = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 60,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        filters = {"piece_type": piece_type, "season": season, "language": language, "source": source,
                   "composer": composer}
        return db.search(q, filters, untagged=untagged, include_missing=missing, limit=limit, offset=offset)

    @app.get("/api/docs/{doc_id}", dependencies=protected)
    def doc_detail(doc_id: int):
        return get_doc(doc_id)

    @app.patch("/api/docs/{doc_id}", dependencies=protected)
    def doc_update(doc_id: int, body: MetaIn):
        get_doc(doc_id)
        return db.update_meta(doc_id, body.model_dump(exclude_none=True))

    @app.get("/api/docs/{doc_id}/thumb", dependencies=protected)
    def doc_thumb(doc_id: int):
        path = settings.thumbs_dir / f"{int(doc_id)}.png"
        if not path.is_file():
            raise HTTPException(404, "Miniature indisponible")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})

    @app.get("/api/docs/{doc_id}/pages/{page}.png", dependencies=protected)
    def doc_page_png(doc_id: int, page: int, w: Annotated[int, Query(ge=100, le=4000)] = 900):
        doc = get_doc(doc_id)
        if not 1 <= page <= max(doc["pages"], 1):
            raise HTTPException(404, "Page inexistante")
        width = min(files.RENDER_WIDTHS, key=lambda x: abs(x - w))
        cache_dir = settings.render_dir / str(int(doc_id))
        cached = cache_dir / f"{page}-{width}.png"
        if not cached.is_file():
            src = doc_path(doc)
            try:
                pdf = files.open_document(src, doc["kind"])
            except Exception:
                raise HTTPException(422, "Document illisible") from None
            try:
                if page > pdf.page_count:
                    raise HTTPException(404, "Page inexistante")
                data = files.render_png(pdf, page - 1, width)
            finally:
                pdf.close()
                files.release_mupdf_cache()
            cache_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=cache_dir, suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, cached)
        return FileResponse(cached, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/docs/{doc_id}/pages/{page}/text", dependencies=protected)
    def doc_page_text(doc_id: int, page: int):
        get_doc(doc_id)
        text = db.page_text(doc_id, page)
        if text is None:
            raise HTTPException(404, "Page inexistante")
        return text

    @app.get("/api/docs/{doc_id}/file", dependencies=protected)
    def doc_file(doc_id: int, download: bool = False):
        doc = get_doc(doc_id)
        path = doc_path(doc)
        media = "application/pdf" if doc["kind"] == "pdf" else None
        disposition = content_disposition("attachment" if download else "inline", doc["filename"])
        return FileResponse(path, media_type=media, headers={
            "Content-Disposition": disposition,
            # Pas de CSP restrictive sur le PDF brut : la visionneuse intégrée du navigateur doit pouvoir l'afficher.
            "Content-Security-Policy": "frame-ancestors 'none'" if doc["kind"] == "pdf"
            else "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        })

    @app.get("/api/docs/{doc_id}/extract.pdf", dependencies=protected)
    def doc_extract(
        doc_id: int,
        first: Annotated[int, Query(ge=1, alias="from")] = 1,
        last: Annotated[int | None, Query(ge=1, alias="to")] = None,
    ):
        doc = get_doc(doc_id)
        try:
            data = files.extract_pages_pdf(doc_path(doc), doc["kind"], first, last)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(422, "Extraction impossible") from None
        first, last = files.clamp_range(first, last, max(doc["pages"], 1))
        suffix = f"p{first}" if first == last else f"p{first}-{last}"
        name = f"{PurePosixPath(doc['filename']).stem} - {suffix}.pdf"
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": content_disposition("attachment", name)})

    # ------------------------------------------------------------------ dossiers de messe

    def get_setlist(setlist_id: int) -> dict:
        sl = db.get_setlist(setlist_id)
        if not sl:
            raise HTTPException(404, "Dossier inconnu")
        return sl

    @app.get("/api/setlists", dependencies=protected)
    def setlists():
        return db.list_setlists()

    @app.post("/api/setlists", dependencies=protected, status_code=201)
    def setlist_create(body: SetlistHead):
        return get_setlist(db.create_setlist(body.title.strip(), body.date, body.notes))

    @app.get("/api/setlists/{setlist_id}", dependencies=protected)
    def setlist_detail(setlist_id: int):
        return get_setlist(setlist_id)

    @app.put("/api/setlists/{setlist_id}", dependencies=protected)
    def setlist_update(setlist_id: int, body: SetlistIn):
        ids = [i.doc_id for i in body.items]
        if set(ids) - db.existing_doc_ids(ids):
            raise HTTPException(422, "Document inconnu dans la liste")
        items = [i.model_dump() for i in body.items]
        if not db.update_setlist(setlist_id, body.title.strip(), body.date, body.notes, items):
            raise HTTPException(404, "Dossier inconnu")
        return get_setlist(setlist_id)

    @app.post("/api/setlists/{setlist_id}/items", dependencies=protected, status_code=201)
    def setlist_add(setlist_id: int, body: ItemIn):
        get_doc(body.doc_id)
        if not db.add_setlist_item(setlist_id, body.doc_id, body.page_from, body.page_to, body.label):
            raise HTTPException(404, "Dossier inconnu")
        return get_setlist(setlist_id)

    @app.post("/api/setlists/{setlist_id}/sort", dependencies=protected)
    def setlist_sort(setlist_id: int):
        """Trie les pièces dans l'ordre liturgique (type de pièce, puis ordre actuel)."""
        sl = get_setlist(setlist_id)
        items = sorted(sl["items"], key=lambda i: (liturgy.type_rank(i["label"] or i["piece_type"]), i["position"]))
        db.update_setlist(setlist_id, sl["title"], sl["date"], sl["notes"], items)
        return get_setlist(setlist_id)

    @app.delete("/api/setlists/{setlist_id}", dependencies=protected)
    def setlist_delete(setlist_id: int):
        if not db.delete_setlist(setlist_id):
            raise HTTPException(404, "Dossier inconnu")
        return {"ok": True}

    @app.get("/api/setlists/{setlist_id}/pdf", dependencies=protected)
    def setlist_pdf(setlist_id: int):
        sl = get_setlist(setlist_id)
        try:
            data = export.merged_pdf(settings, sl)
        except (ValueError, files.PathError) as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception:
            log.exception("Fusion impossible")
            raise HTTPException(422, "Fusion impossible (fichier illisible ?)") from None
        name = f"{export.folder_name(sl)}.pdf"
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": content_disposition("attachment", name)})

    @app.post("/api/setlists/{setlist_id}/export", dependencies=protected)
    def setlist_export(setlist_id: int):
        sl = get_setlist(setlist_id)
        try:
            return export.copy_to_folder(settings, sl)
        except (ValueError, files.PathError) as exc:
            raise HTTPException(422, str(exc)) from None
        except OSError as exc:
            log.warning("Export impossible : %s", exc)
            raise HTTPException(500, "Écriture impossible dans le dossier d'export (droits ?)") from None

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def run() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, proxy_headers=True, log_level="info")


if __name__ == "__main__":
    run()
