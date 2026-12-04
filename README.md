# cq_storage — Homelab Stored-Inventory & Container App

`cq_storage` tracks physical storage **containers** (boxes, drawers, bags, shelf sections) and shared **categories** across your property, replacing `Storage.md` / `Storage-guide.md` while keeping individual item pages and manuals in the Inventory wiki.

## Features

- **Fast household workflows**:
  - **Find a category** (e.g. `Batteries`, `ChristmasDecorations`) across all containers and highlight them on the floor plan.
  - **Retire / file an item** using the **Empty / Available** filter to spot free capacity.
  - **Label & audit triage** via **Unlabelled `[ ]`** and **Unknown / Unrecorded** filters.
- **Shared property map (`cq_siteplan`)**:
  - Syncs buildings, floors, and rooms from `cq_siteplan` via `ETag` with a local SQLite offline cache and an **Edit map ↗** link.
  - Supports pure dot-delimited `location_segments` (e.g. `House.2nd.office.shelf_1`), optional 2D+3D `spatial` coordinates, and sparse `attrs` (`height`, `container_type`, etc.).
- **Lossless `Storage.md` import**:
  - Imports existing categories, containers, `[x]`/`[ ]` label flags, `empty`/`unknown`/`unrecorded` statuses, and multi-category links via `storage_app.importer`.
- **LAN-first security**:
  - Open LAN read/search when `STORAGE_PUBLIC_READ=1`.
  - Write operations require a valid admin session (`STORAGE_ADMIN_TOKEN` exchanged for a 30-day `HttpOnly` cookie), `X-Storage-Write: 1`, and same-origin verification (`STORAGE_ORIGIN`).

## Local development

```bash
# Backend
uv sync
uv run pytest -v
STORAGE_PUBLIC_READ=1 STORAGE_ADMIN_TOKEN=dev-token uv run uvicorn storage_app.api:app --reload --port 8095

# Frontend
npm --prefix web install
npm --prefix web test
npm --prefix web run check
npm --prefix web run build
```

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `STORAGE_DB` | `./data/storage.sqlite3` | SQLite database path |
| `STORAGE_ADMIN_TOKEN` | *(required for writes)* | Token accepted by `POST /api/v1/session` |
| `STORAGE_PUBLIC_READ` | `0` | Set to `1` to allow unauthenticated LAN read/search |
| `STORAGE_ORIGIN` | *(auto)* | External origin behind TLS-terminating reverse proxy (e.g. `https://storage.k8s.int.kotelett.no`) |
| `STORAGE_SITEPLAN_URL` | *(optional)* | Upstream `cq_siteplan` base URL for floor-plan sync |
| `STORAGE_SITEPLAN_TOKEN` | *(optional)* | Bearer read token for `cq_siteplan` |
| `STORAGE_SITEPLAN_PUBLIC_URL` | *(optional)* | Public browser URL for **Edit map ↗** links |
