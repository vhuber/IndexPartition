"""Tests de bout en bout : indexation, recherche, métadonnées, aperçu, dossiers de messe, sécurité."""

from __future__ import annotations

import base64
import os
import shutil

import pymupdf
import pytest
from fastapi.testclient import TestClient

from partitions import files
from partitions.config import Settings
from partitions.main import create_app
from partitions.textnorm import fold, fts_query

H = {"X-Requested-With": "partitions"}


def make_pdf(path, pages):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=14)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    doc.close()


def make_png(path):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), False)
    pix.clear_with(200)
    path.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(path))


@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "library"
    make_pdf(lib / "Propre" / "Avent" / "Ad te levavi.pdf",
             ["Ad te levavi animam meam Deus meus", "in te confido non erubescam"])
    make_pdf(lib / "Recueil.pdf", ["Kyrie eleison", "Gloria in excelsis Deo", "Agnus Dei qui tollis",
                                   "Jesu dulcis memoria"])
    make_pdf(lib / "Assemblée" / "Peuple de Dieu.pdf", ["Peuple de Dieu, marche joyeux, alléluia"])
    make_png(lib / "scan.png")
    (lib / "notes.txt").write_text("ignoré")
    (lib / "@eaDir").mkdir()
    make_pdf(lib / "@eaDir" / "cache.pdf", ["ignoré"])
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    settings = Settings(library_dir=lib, data_dir=tmp_path / "data", export_dir=export_dir, ocr=False)
    return settings


@pytest.fixture
def client(env):
    app = create_app(env, start_indexer=False)
    with TestClient(app) as c:
        app.state.indexer.run_once()
        c.app_state = app.state
        yield c


def find(client, name):
    items = client.get("/api/docs", params={"limit": 200}).json()["items"]
    return next(i for i in items if i["filename"] == name)


# ---------------------------------------------------------------- normalisation


def test_fold_accents_and_latin():
    assert fold("Alléluia ! Jésus") == "alleluia iesus"
    assert fold("Cœur, Æterna, vultum") == "coeur aeterna uultum"
    assert fold("l'Église") == "l eglise"


def test_fts_query_is_sanitized():
    assert fts_query('kyrie "ad te" OR NEAR(') == '"kyrie"* "ad te" "or"* "near"*'
    assert fts_query("  ") == ""


# ---------------------------------------------------------------- indexation


def test_index_counts_and_skips(client):
    status = client.get("/api/status").json()
    assert status["counts"]["ok"] == 4
    assert status["counts"]["error"] == 0
    names = {i["filename"] for i in client.get("/api/docs").json()["items"]}
    assert names == {"Ad te levavi.pdf", "Recueil.pdf", "Peuple de Dieu.pdf", "scan.png"}


def test_incremental_and_moves_keep_metadata(client, env):
    idx = client.app_state.indexer
    doc = find(client, "Ad te levavi.pdf")
    client.patch(f"/api/docs/{doc['id']}", json={"piece_type": "Introït", "season": "Avent"}, headers=H)

    idx.run_once()
    assert idx.state.added == idx.state.changed == idx.state.moved == 0

    src = env.library_dir / "Propre" / "Avent" / "Ad te levavi.pdf"
    dst = env.library_dir / "Introits" / "01 Ad te levavi.pdf"
    dst.parent.mkdir()
    shutil.move(src, dst)
    idx.run_once()
    assert idx.state.moved == 1
    moved = client.get(f"/api/docs/{doc['id']}").json()
    assert moved["path"] == "Introits/01 Ad te levavi.pdf"
    assert moved["piece_type"] == "Introït" and moved["status"] == "ok"

    make_pdf(env.library_dir / "Nouveau.pdf", ["Puer natus est nobis"])
    os.remove(env.library_dir / "scan.png")
    idx.run_once()
    assert idx.state.added == 1 and idx.state.missing == 1
    assert client.get("/api/docs", params={"q": "puer natus"}).json()["total"] == 1
    assert client.post("/api/purge-missing", headers=H).json()["removed"] == 1


def test_changed_file_is_reindexed(client, env):
    idx = client.app_state.indexer
    path = env.library_dir / "Assemblée" / "Peuple de Dieu.pdf"
    make_pdf(path, ["Peuple de Dieu", "Nouveau couplet unique"])
    os.utime(path, (1, 1))
    idx.run_once()
    assert idx.state.changed == 1
    assert client.get("/api/docs", params={"q": "couplet"}).json()["total"] == 1


# ---------------------------------------------------------------- recherche et métadonnées


def test_search_tolerant(client):
    def titles(q, **kw):
        return {i["filename"] for i in client.get("/api/docs", params={"q": q, **kw}).json()["items"]}

    assert titles("alleluia") == {"Peuple de Dieu.pdf"}
    assert titles("ALLÉLUIA") == {"Peuple de Dieu.pdf"}
    assert titles("levav") == {"Ad te levavi.pdf"}
    assert titles("iesu dulcis") == {"Recueil.pdf"}   # j/i confondus
    assert titles('"in te confido"') == {"Ad te levavi.pdf"}
    assert titles("peuple") == {"Peuple de Dieu.pdf"}  # nom de fichier indexé
    res = client.get("/api/docs", params={"q": "agnus"}).json()["items"][0]
    assert res["hit_pages"] == [3]


def test_metadata_edit_and_filters(client):
    doc = find(client, "Recueil.pdf")
    r = client.patch(f"/api/docs/{doc['id']}", headers=H, json={
        "title": "Kyriale – Messe XVIII", "composer": "Anonyme", "piece_type": "Kyrie",
        "season": "Avent", "language": "Latin", "source": "Graduale Romanum", "ref": "GR 787",
        "incipit": "Kyrie eleison"})
    assert r.status_code == 200
    assert r.json()["display_title"] == "Kyriale – Messe XVIII"
    assert {i["id"] for i in client.get("/api/docs", params={"q": "messe xviii"}).json()["items"]} == {doc["id"]}
    assert client.get("/api/docs", params={"piece_type": "Kyrie", "season": "Avent"}).json()["total"] == 1
    assert client.get("/api/docs", params={"piece_type": "Communion"}).json()["total"] == 0
    assert client.get("/api/docs", params={"untagged": True}).json()["total"] == 3
    facets = client.get("/api/info").json()["facets"]
    assert facets["composer"] == ["Anonyme"]
    too_long = client.patch(f"/api/docs/{doc['id']}", headers=H, json={"title": "x" * 300})
    assert too_long.status_code == 422


# ---------------------------------------------------------------- aperçu et fichiers


def test_preview_and_downloads(client):
    doc = find(client, "Recueil.pdf")
    assert doc["pages"] == 4
    thumb = client.get(f"/api/docs/{doc['id']}/thumb")
    assert thumb.status_code == 200 and thumb.content.startswith(b"\x89PNG")
    page = client.get(f"/api/docs/{doc['id']}/pages/2.png", params={"w": 950})
    assert page.status_code == 200 and page.content.startswith(b"\x89PNG")
    assert client.get(f"/api/docs/{doc['id']}/pages/9.png").status_code == 404
    assert "Gloria" in client.get(f"/api/docs/{doc['id']}/pages/2/text").json()["text"]

    f = client.get(f"/api/docs/{doc['id']}/file", params={"download": True})
    assert f.status_code == 200 and f.content.startswith(b"%PDF")
    assert "attachment" in f.headers["content-disposition"]

    part = client.get(f"/api/docs/{doc['id']}/extract.pdf", params={"from": 2, "to": 3})
    assert part.status_code == 200
    assert pymupdf.open("pdf", part.content).page_count == 2

    img = find(client, "scan.png")
    assert client.get(f"/api/docs/{img['id']}/pages/1.png").status_code == 200


# ---------------------------------------------------------------- dossiers de messe


def test_setlist_flow(client, env):
    recueil = find(client, "Recueil.pdf")
    introit = find(client, "Ad te levavi.pdf")
    scan = find(client, "scan.png")
    client.patch(f"/api/docs/{introit['id']}", headers=H, json={"piece_type": "Introït"})

    sl = client.post("/api/setlists", headers=H, json={"title": "1er dimanche de l'Avent", "date": "2026-11-29"})
    assert sl.status_code == 201
    sid = sl.json()["id"]
    client.post(f"/api/setlists/{sid}/items", headers=H,
                json={"doc_id": recueil["id"], "page_from": 3, "page_to": 3, "label": "Agnus Dei"})
    client.post(f"/api/setlists/{sid}/items", headers=H,
                json={"doc_id": recueil["id"], "page_from": 1, "page_to": 1, "label": "Kyrie"})
    client.post(f"/api/setlists/{sid}/items", headers=H, json={"doc_id": introit["id"]})
    client.post(f"/api/setlists/{sid}/items", headers=H, json={"doc_id": scan["id"], "label": "Communion"})

    sorted_ = client.post(f"/api/setlists/{sid}/sort", headers=H).json()
    assert [i["label"] or i["piece_type"] for i in sorted_["items"]] == ["Introït", "Kyrie", "Agnus Dei", "Communion"]

    pdf = client.get(f"/api/setlists/{sid}/pdf")
    assert pdf.status_code == 200
    merged = pymupdf.open("pdf", pdf.content)
    assert merged.page_count == 2 + 1 + 1 + 1
    assert [t[1] for t in merged.get_toc()][:2] == ["01 - Introït - Ad te levavi", "02 - Kyrie - Recueil - p1"]

    out = client.post(f"/api/setlists/{sid}/export", headers=H).json()
    assert out["folder"] == "2026-11-29 - 1er dimanche de l'Avent"
    created = sorted(os.listdir(env.export_dir / out["folder"]))
    assert created == ["01 - Introït - Ad te levavi.pdf", "02 - Kyrie - Recueil - p1.pdf",
                       "03 - Agnus Dei - Recueil - p3.pdf", "04 - Communion - scan.png"]
    again = client.post(f"/api/setlists/{sid}/export", headers=H).json()
    assert again["folder"].endswith("(2)")

    # Remplacement complet (réordonner / supprimer)
    upd = client.put(f"/api/setlists/{sid}", headers=H, json={
        "title": "Avent I", "date": "2026-11-29", "notes": "",
        "items": [{"doc_id": scan["id"], "label": "Communion"}]})
    assert upd.status_code == 200 and len(upd.json()["items"]) == 1
    bad = client.put(f"/api/setlists/{sid}", headers=H, json={"title": "x", "items": [{"doc_id": 9999}]})
    assert bad.status_code == 422
    assert client.put(f"/api/setlists/{sid}", headers=H, json={"title": "x", "date": "29/11"}).status_code == 422
    assert client.get("/api/setlists").json()[0]["count"] == 1
    assert client.delete(f"/api/setlists/{sid}", headers=H).status_code == 200


def test_export_disabled(tmp_path, env):
    settings = Settings(library_dir=env.library_dir, data_dir=tmp_path / "d2", export_dir=None, ocr=False)
    app = create_app(settings, start_indexer=False)
    with TestClient(app) as c:
        app.state.indexer.run_once()
        doc = c.get("/api/docs").json()["items"][0]
        sid = c.post("/api/setlists", headers=H, json={"title": "T"}).json()["id"]
        c.post(f"/api/setlists/{sid}/items", headers=H, json={"doc_id": doc["id"]})
        r = c.post(f"/api/setlists/{sid}/export", headers=H)
        assert r.status_code == 422 and "PARTITIONS_EXPORT_DIR" in r.json()["detail"]


# ---------------------------------------------------------------- sécurité


def test_safe_join(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.pdf").write_bytes(b"x")
    assert files.safe_join(root, "a.pdf") == (root / "a.pdf").resolve()
    for bad in ("../etc/passwd", "/etc/passwd", "a/../../x", "", "C:/x", "a\x00b"):
        with pytest.raises(files.PathError):
            files.safe_join(root, bad)
    outside = tmp_path / "secret.pdf"
    outside.write_bytes(b"x")
    (root / "lien.pdf").symlink_to(outside)
    with pytest.raises(files.PathError):
        files.safe_join(root, "lien.pdf")
    assert [p for p, _ in files.walk_library(root)] == ["a.pdf"]


def test_csrf_and_headers(client):
    doc = find(client, "Recueil.pdf")
    assert client.patch(f"/api/docs/{doc['id']}", json={"title": "x"}).status_code == 403
    assert client.post("/api/setlists", json={"title": "x"}).status_code == 403
    r = client.get("/")
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_auth(env):
    settings = Settings(library_dir=env.library_dir, data_dir=env.data_dir, password="secret", ocr=False)
    app = create_app(settings, start_indexer=False)
    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200
        assert c.get("/").status_code == 401
        assert c.get("/api/docs").status_code == 401
        bad = base64.b64encode(b"admin:nope").decode()
        assert c.get("/api/docs", headers={"Authorization": f"Basic {bad}"}).status_code == 401
        good = base64.b64encode(b"admin:secret").decode()
        assert c.get("/api/docs", headers={"Authorization": f"Basic {good}"}).status_code == 200


@pytest.mark.skipif(not files.ocr_available(), reason="tesseract absent")
def test_ocr_on_image(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=200)
    page.insert_text((40, 110), "SANCTUS DOMINUS DEUS", fontsize=36)
    pix = page.get_pixmap(dpi=150)
    pix.save(str(lib / "sanctus.png"))
    settings = Settings(library_dir=lib, data_dir=tmp_path / "data", ocr=True, ocr_lang="lat+fra")
    app = create_app(settings, start_indexer=False)
    with TestClient(app) as c:
        app.state.indexer.run_once()
        res = c.get("/api/docs", params={"q": "sanctus dominus"}).json()
        assert res["total"] == 1
        assert res["items"][0]["ocr_pages"] == 1
