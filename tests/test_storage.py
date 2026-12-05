from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from storage_app import store
from storage_app.api import app
from storage_app.importer import parse_storage_markdown

WRITE = {"X-Storage-Write": "1"}


def _sample_plan() -> dict:
    return {
        "format": "siteplan",
        "version": 1,
        "unit": "m",
        "name": "Home Property",
        "site": {"width_m": 20, "height_m": 15, "north_deg": 0, "grid_m": 0.5},
        "buildings": [{"id": "house", "name": "House", "origin_m": [1, 1], "rotation_deg": 0, "footprint": [[0, 0], [10, 0], [10, 8], [0, 8]]}],
        "levels": [{"id": "lvl:house-0", "building_id": "house", "ordinal": 0, "name": "1st floor", "elevation_m": 0, "ceiling_height_m": 2.4, "path_prefix": ["House"]}],
        "walls": [],
        "zones": [],
        "fixtures": [],
    }


def test_storage_crud_auth_siteplan_and_markdown_import(tmp_path, monkeypatch):
    store.reset_sync_cache()
    monkeypatch.setenv("STORAGE_DB", str(tmp_path / "storage.sqlite3"))
    monkeypatch.setenv("STORAGE_ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("STORAGE_PUBLIC_READ", "1")
    monkeypatch.setenv("STORAGE_ORIGIN", "https://testserver")
    monkeypatch.setenv("STORAGE_SITEPLAN_URL", "http://siteplan.test")
    monkeypatch.setenv("STORAGE_SITEPLAN_PUBLIC_URL", "https://siteplan.k8s.int.kotelett.no")
    monkeypatch.setenv("STORAGE_SITEPLAN_TOKEN", "read-tok")

    state = {"down": False, "hits": 0, "etag": '"home:2"'}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer read-tok"
        if state["down"]:
            raise httpx.ConnectError("offline")
        state["hits"] += 1
        if request.headers.get("If-None-Match") == state["etag"]:
            return httpx.Response(304)
        return httpx.Response(
            200,
            headers={"ETag": state["etag"]},
            json={"id": "home", "name": "Home", "revision": 2, "updated_at": "2026-12-04T20:00:00Z", "plan": _sample_plan()},
        )

    transport = httpx.MockTransport(handler)
    orig_client = httpx.Client
    monkeypatch.setattr(store.httpx, "Client", lambda **kw: orig_client(transport=transport, **kw))

    with TestClient(app, base_url="https://testserver") as client:
        # Public LAN read works without login, reports role=viewer, can_edit=False
        snap = client.get("/api/v1/snapshot")
        assert snap.status_code == 200, snap.text
        body = snap.json()
        assert body["viewer"]["role"] == "viewer"
        assert body["viewer"]["can_edit"] is False
        assert body["siteplan"]["plan_id"] == "home"
        assert body["siteplan"]["editor_url"] == "https://siteplan.k8s.int.kotelett.no/?plan=home"

        # Unauthenticated write is rejected
        assert client.post("/api/v1/containers", headers=WRITE, json={"kind": "IKEA box"}).status_code == 401

        # Sign in as admin
        login = client.post("/api/v1/session", headers=WRITE, json={"token": "admin-secret"})
        assert login.status_code == 200
        assert login.json()["can_edit"] is True

        # Create containers + categories + sparse attrs
        c1 = client.post(
            "/api/v1/containers",
            headers=WRITE,
            json={
                "kind": "Medium IKEA box",
                "labelled": True,
                "status": "occupied",
                "categories": ["Batteries", "Chargers"],
                "notes": "AA, AAA, CR2032",
                "location_segments": ["Garage", "office"],
                "spatial": {"level_id": "lvl:house-0", "x_m": 2.5, "y_m": 3.0, "z_m": 1.4, "mount": "shelf"},
                "attrs": {"height": "mid", "empty_ignored": "   "},
            },
        )
        assert c1.status_code == 200, c1.text
        box1 = c1.json()
        assert box1["categories"] == ["Batteries", "Chargers"]
        assert box1["attrs"] == {"height": "mid"}
        assert box1["location_path"] == "Garage.office"

        # Create an empty box for retiring items
        c2 = client.post(
            "/api/v1/containers",
            headers=WRITE,
            json={"kind": "Large IKEA box", "status": "empty", "location_segments": ["Garage", "cabinet"]},
        )
        assert c2.status_code == 200
        assert c2.json()["status"] == "empty"
        assert c2.json()["categories"] == []

        # Category merge
        dup_cat = client.post("/api/v1/categories", headers=WRITE, json={"name": "Battery packs"}).json()
        cats = {c["name"]: c["id"] for c in client.get("/api/v1/categories").json()}
        merged = client.post(f"/api/v1/categories/{dup_cat['id']}/merge", headers=WRITE, json={"target_id": cats["Batteries"]})
        assert merged.status_code == 200

        # Force siteplan sync uses ETag -> 304
        assert client.post("/api/v1/siteplan/sync", headers=WRITE).status_code == 200
        assert state["hits"] == 2

        # Offline fallback serves cached plan with stale=True
        state["down"] = True
        store._sync_state["last_check"] = 0.0
        fb = client.get("/api/v1/siteplan").json()
        assert fb["stale"] is True
        assert fb["plan"]["name"] == "Home Property"

        # Markdown import round-trip with reserved statuses + <br> multi-category
        sample_md = """---
storage_categories:
  - Christmas decorations
  - Cables
  - Adapters
---
## Garage carport
### Shelves (white back)
| Container | Label | Contents | Notes |
| --- | --- | --- | --- |
| ikea bag | [x] | Cables<br>Adapters | Audio and USB |
| ASKO box | [ ] | EMPTY | Ready for seasonal gear |
| Clear box | [ ] | UNKNOWN | Needs check |
"""
        imp = client.post("/api/v1/import/markdown", headers=WRITE, json={"markdown": sample_md, "replace_existing": True})
        assert imp.status_code == 200, imp.text
        assert imp.json()["containers_added"] == 3
        after = client.get("/api/v1/containers").json()
        by_kind = {c["kind"]: c for c in after}
        assert by_kind["ikea bag"]["categories"] == ["Adapters", "Cables"]
        assert by_kind["ikea bag"]["labelled"] is True
        assert by_kind["ikea bag"]["location_path"] == "Garage.carport.shelves_white_back"
        assert by_kind["ASKO box"]["status"] == "empty"
        assert by_kind["Clear box"]["status"] == "unknown"


def test_real_storage_md_parses_cleanly():
    candidates = [
        Path("/home/chrisq/Sync/Wiki/Inventory/.private-backups/Storage-2026-12-04.md"),
        Path("/home/chrisq/Sync/Wiki/Inventory/Inventory/Storage.md"),
    ]
    real = next((p for p in candidates if p.is_file() and "storage_categories:" in p.read_text(encoding="utf-8")), None)
    if real is None:
        return
    cats, boxes = parse_storage_markdown(real.read_text(encoding="utf-8"))
    assert len(cats) >= 70
    assert len(boxes) >= 75
    assert any(b.status == "empty" for b in boxes)
    assert any(b.status == "unknown" for b in boxes)
    assert any(b.status == "unrecorded" for b in boxes)
    assert any("Batteries" in b.categories for b in boxes)
