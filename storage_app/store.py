from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx

from .schema import (
    CategoryOut,
    ContainerCreate,
    ContainerOut,
    ContainerStatus,
    ContainerUpdate,
    SitePlanState,
    SpatialInput,
    StorageStats,
    normalize_attrs,
    validate_segments,
)

SYNC_TTL_SECONDS = 30.0
_sync_lock = threading.Lock()
_sync_state: dict[str, object] = {"url": "", "last_check": 0.0}


def reset_sync_cache() -> None:
    with _sync_lock:
        _sync_state.update({"url": "", "last_check": 0.0})


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def db_path() -> Path:
    return Path(os.environ.get("STORAGE_DB", "./storage.sqlite3"))


def upstream_url() -> str:
    raw = os.environ.get("STORAGE_SITEPLAN_URL", "").strip().rstrip("/")
    if not raw:
        return ""
    if "/api/v1/" in raw:
        return raw
    return f"{raw}/api/v1/plan"


def editor_url(plan_id: str | None = None) -> str | None:
    pub = os.environ.get("STORAGE_SITEPLAN_PUBLIC_URL", "").strip().rstrip("/")
    if not pub:
        return None
    if plan_id:
        return f"{pub}/?plan={quote(plan_id)}"
    return pub


def _init_schema(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        PRAGMA busy_timeout=5000;

        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS containers (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            labelled INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'unrecorded',
            notes TEXT NOT NULL DEFAULT '',
            location_segments TEXT NOT NULL DEFAULT '[]',
            location_path TEXT NOT NULL DEFAULT '',
            level_id TEXT,
            x_m REAL,
            y_m REAL,
            z_m REAL,
            mount TEXT,
            attrs TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL,
            updated_by TEXT NOT NULL DEFAULT 'admin'
        );
        CREATE INDEX IF NOT EXISTS idx_containers_loc ON containers(location_path);
        CREATE INDEX IF NOT EXISTS idx_containers_level ON containers(level_id);
        CREATE INDEX IF NOT EXISTS idx_containers_status ON containers(status);

        CREATE TABLE IF NOT EXISTS container_categories (
            container_id TEXT NOT NULL REFERENCES containers(id) ON DELETE CASCADE,
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
            PRIMARY KEY (container_id, category_id)
        );
        CREATE INDEX IF NOT EXISTS idx_cc_cat ON container_categories(category_id);

        CREATE TABLE IF NOT EXISTS siteplan_cache (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            payload TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sessions (
            digest TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            subject TEXT NOT NULL,
            detail TEXT
        );
        """
    )


@contextmanager
def connect(write: bool = False):
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=5.0)
    db.row_factory = sqlite3.Row
    try:
        _init_schema(db)
        yield db
        if write:
            db.commit()
    except Exception:
        if write:
            db.rollback()
        raise
    finally:
        db.close()


def audit(db: sqlite3.Connection, actor: str, action: str, subject: str, detail: str | None = None) -> None:
    db.execute(
        "INSERT INTO audit_log (at, actor, action, subject, detail) VALUES (?, ?, ?, ?, ?)",
        (now_iso(), actor, action, subject, detail),
    )


# ── Categories ───────────────────────────────────────────────────────────────

def ensure_category(db: sqlite3.Connection, name: str, description: str = "") -> int:
    clean = " ".join(name.strip().split())
    if not clean:
        raise ValueError("Category name cannot be empty")
    row = db.execute("SELECT id FROM categories WHERE name = ? COLLATE NOCASE", (clean,)).fetchone()
    if row:
        return int(row["id"])
    cur = db.execute(
        "INSERT INTO categories (name, description, created_at) VALUES (?, ?, ?)",
        (clean, description.strip(), now_iso()),
    )
    return int(cur.lastrowid)


def list_categories(db: sqlite3.Connection) -> list[CategoryOut]:
    rows = db.execute(
        """
        SELECT c.id, c.name, c.description, c.created_at,
               COUNT(cc.container_id) AS container_count
        FROM categories c
        LEFT JOIN container_categories cc ON cc.category_id = c.id
        GROUP BY c.id
        ORDER BY LOWER(c.name)
        """
    ).fetchall()
    return [
        CategoryOut(
            id=int(r["id"]),
            name=r["name"],
            description=r["description"],
            container_count=int(r["container_count"]),
            created_at=r["created_at"],
        )
        for r in rows
    ]


def create_category(db: sqlite3.Connection, name: str, description: str, actor: str) -> CategoryOut:
    clean = " ".join(name.strip().split())
    if not clean:
        raise ValueError("Category name cannot be empty")
    existing = db.execute("SELECT id FROM categories WHERE name = ? COLLATE NOCASE", (clean,)).fetchone()
    if existing:
        raise ValueError(f"Category {clean!r} already exists")
    at = now_iso()
    cur = db.execute(
        "INSERT INTO categories (name, description, created_at) VALUES (?, ?, ?)",
        (clean, description.strip(), at),
    )
    cat_id = int(cur.lastrowid)
    audit(db, actor, "create-category", str(cat_id), clean)
    return CategoryOut(id=cat_id, name=clean, description=description.strip(), container_count=0, created_at=at)


def update_category(db: sqlite3.Connection, cat_id: int, name: str | None, description: str | None, actor: str) -> CategoryOut:
    row = db.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
    if not row:
        raise LookupError("Category not found")
    new_name = " ".join(name.strip().split()) if name is not None else row["name"]
    if not new_name:
        raise ValueError("Category name cannot be empty")
    dup = db.execute("SELECT id FROM categories WHERE name = ? COLLATE NOCASE AND id != ?", (new_name, cat_id)).fetchone()
    if dup:
        raise ValueError(f"Category {new_name!r} already exists")
    new_desc = description.strip() if description is not None else row["description"]
    db.execute("UPDATE categories SET name = ?, description = ? WHERE id = ?", (new_name, new_desc, cat_id))
    audit(db, actor, "update-category", str(cat_id), new_name)
    count = int(db.execute("SELECT COUNT(*) FROM container_categories WHERE category_id = ?", (cat_id,)).fetchone()[0])
    return CategoryOut(id=cat_id, name=new_name, description=new_desc, container_count=count, created_at=row["created_at"])


def merge_category(db: sqlite3.Connection, source_id: int, target_id: int, actor: str) -> CategoryOut:
    if source_id == target_id:
        raise ValueError("Source and target categories must differ")
    src = db.execute("SELECT * FROM categories WHERE id = ?", (source_id,)).fetchone()
    tgt = db.execute("SELECT * FROM categories WHERE id = ?", (target_id,)).fetchone()
    if not src or not tgt:
        raise LookupError("Category not found")
    db.execute(
        """
        INSERT OR IGNORE INTO container_categories (container_id, category_id)
        SELECT container_id, ? FROM container_categories WHERE category_id = ?
        """,
        (target_id, source_id),
    )
    db.execute("DELETE FROM categories WHERE id = ?", (source_id,))
    audit(db, actor, "merge-category", f"{source_id}->{target_id}", f"{src['name']} -> {tgt['name']}")
    count = int(db.execute("SELECT COUNT(*) FROM container_categories WHERE category_id = ?", (target_id,)).fetchone()[0])
    return CategoryOut(id=target_id, name=tgt["name"], description=tgt["description"], container_count=count, created_at=tgt["created_at"])


def delete_category(db: sqlite3.Connection, cat_id: int, actor: str) -> bool:
    row = db.execute("SELECT name FROM categories WHERE id = ?", (cat_id,)).fetchone()
    if not row:
        return False
    db.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
    audit(db, actor, "delete-category", str(cat_id), row["name"])
    return True


# ── Containers ───────────────────────────────────────────────────────────────

def _categories_for_containers(db: sqlite3.Connection) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for r in db.execute(
        """
        SELECT cc.container_id, c.name
        FROM container_categories cc
        JOIN categories c ON c.id = cc.category_id
        ORDER BY LOWER(c.name)
        """
    ).fetchall():
        mapping.setdefault(r["container_id"], []).append(r["name"])
    return mapping


def _row_to_container(row: sqlite3.Row, cats: list[str]) -> ContainerOut:
    spatial = None
    if row["level_id"] is not None and row["x_m"] is not None and row["y_m"] is not None:
        spatial = SpatialInput(
            level_id=row["level_id"],
            x_m=float(row["x_m"]),
            y_m=float(row["y_m"]),
            z_m=float(row["z_m"]) if row["z_m"] is not None else None,
            mount=row["mount"],
        )
    return ContainerOut(
        id=row["id"],
        kind=row["kind"],
        label=row["label"],
        labelled=bool(row["labelled"]),
        status=row["status"],
        categories=cats,
        notes=row["notes"],
        location_segments=json.loads(row["location_segments"] or "[]"),
        location_path=row["location_path"],
        spatial=spatial,
        attrs=json.loads(row["attrs"] or "{}"),
        updated_at=row["updated_at"],
        updated_by=row["updated_by"],
    )


def list_containers(db: sqlite3.Connection) -> list[ContainerOut]:
    cat_map = _categories_for_containers(db)
    rows = db.execute("SELECT * FROM containers ORDER BY location_path, LOWER(kind), id").fetchall()
    return [_row_to_container(r, cat_map.get(r["id"], [])) for r in rows]


def get_container(db: sqlite3.Connection, container_id: str) -> ContainerOut | None:
    row = db.execute("SELECT * FROM containers WHERE id = ?", (container_id,)).fetchone()
    if not row:
        return None
    cats = [
        r["name"]
        for r in db.execute(
            """
            SELECT c.name FROM container_categories cc
            JOIN categories c ON c.id = cc.category_id
            WHERE cc.container_id = ? ORDER BY LOWER(c.name)
            """,
            (container_id,),
        ).fetchall()
    ]
    return _row_to_container(row, cats)


def _normalize_status_and_categories(status: ContainerStatus, categories: list[str]) -> tuple[ContainerStatus, list[str]]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for c in categories:
        name = " ".join(c.strip().split())
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            cleaned.append(name)
    if cleaned:
        return "occupied", cleaned
    if status == "occupied":
        return "unrecorded", []
    return status, []


def create_container(db: sqlite3.Connection, payload: ContainerCreate, actor: str, *, container_id: str | None = None) -> ContainerOut:
    cid = container_id or f"box_{secrets.token_hex(6)}"
    segments = validate_segments(payload.location_segments)
    attrs = normalize_attrs(payload.attrs)
    status, cat_names = _normalize_status_and_categories(payload.status, payload.categories)
    if payload.spatial:
        payload.spatial.validate_finite()
    at = now_iso()
    db.execute(
        """
        INSERT INTO containers
        (id, kind, label, labelled, status, notes, location_segments, location_path,
         level_id, x_m, y_m, z_m, mount, attrs, updated_at, updated_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cid,
            payload.kind.strip(),
            payload.label.strip(),
            1 if payload.labelled else 0,
            status,
            payload.notes.strip(),
            json.dumps(segments),
            ".".join(segments),
            payload.spatial.level_id if payload.spatial else None,
            payload.spatial.x_m if payload.spatial else None,
            payload.spatial.y_m if payload.spatial else None,
            payload.spatial.z_m if payload.spatial else None,
            payload.spatial.mount if payload.spatial else None,
            json.dumps(attrs),
            at,
            actor,
        ),
    )
    for cname in cat_names:
        cat_id = ensure_category(db, cname)
        db.execute("INSERT OR IGNORE INTO container_categories (container_id, category_id) VALUES (?, ?)", (cid, cat_id))
    audit(db, actor, "create-container", cid, payload.kind.strip())
    return get_container(db, cid)  # type: ignore[return-value]


def update_container(db: sqlite3.Connection, container_id: str, payload: ContainerUpdate, actor: str) -> ContainerOut:
    cur = get_container(db, container_id)
    if not cur:
        raise LookupError("Container not found")

    kind = payload.kind.strip() if payload.kind is not None else cur.kind
    label = payload.label.strip() if payload.label is not None else cur.label
    labelled = payload.labelled if payload.labelled is not None else cur.labelled
    notes = payload.notes.strip() if payload.notes is not None else cur.notes
    segments = validate_segments(payload.location_segments) if payload.location_segments is not None else cur.location_segments
    attrs = normalize_attrs(payload.attrs) if payload.attrs is not None else cur.attrs

    if payload.clear_spatial:
        spatial = None
    elif payload.spatial is not None:
        payload.spatial.validate_finite()
        spatial = payload.spatial
    else:
        spatial = cur.spatial

    raw_cats = payload.categories if payload.categories is not None else cur.categories
    raw_status = payload.status if payload.status is not None else cur.status
    # If caller explicitly sets status to empty/unknown/unrecorded without supplying categories, clear categories.
    if payload.status in {"empty", "unknown", "unrecorded"} and payload.categories is None:
        raw_cats = []
    status, cat_names = _normalize_status_and_categories(raw_status, raw_cats)

    at = now_iso()
    db.execute(
        """
        UPDATE containers SET
            kind = ?, label = ?, labelled = ?, status = ?, notes = ?,
            location_segments = ?, location_path = ?,
            level_id = ?, x_m = ?, y_m = ?, z_m = ?, mount = ?,
            attrs = ?, updated_at = ?, updated_by = ?
        WHERE id = ?
        """,
        (
            kind,
            label,
            1 if labelled else 0,
            status,
            notes,
            json.dumps(segments),
            ".".join(segments),
            spatial.level_id if spatial else None,
            spatial.x_m if spatial else None,
            spatial.y_m if spatial else None,
            spatial.z_m if spatial else None,
            spatial.mount if spatial else None,
            json.dumps(attrs),
            at,
            actor,
            container_id,
        ),
    )
    if payload.categories is not None or payload.status in {"empty", "unknown", "unrecorded"}:
        db.execute("DELETE FROM container_categories WHERE container_id = ?", (container_id,))
        for cname in cat_names:
            cat_id = ensure_category(db, cname)
            db.execute("INSERT OR IGNORE INTO container_categories (container_id, category_id) VALUES (?, ?)", (container_id, cat_id))

    audit(db, actor, "update-container", container_id, kind)
    return get_container(db, container_id)  # type: ignore[return-value]


def delete_container(db: sqlite3.Connection, container_id: str, actor: str) -> bool:
    row = db.execute("SELECT kind FROM containers WHERE id = ?", (container_id,)).fetchone()
    if not row:
        return False
    db.execute("DELETE FROM containers WHERE id = ?", (container_id,))
    audit(db, actor, "delete-container", container_id, row["kind"])
    return True


def compute_stats(categories: list[CategoryOut], containers: list[ContainerOut]) -> StorageStats:
    return StorageStats(
        total_containers=len(containers),
        occupied=sum(1 for c in containers if c.status == "occupied"),
        empty=sum(1 for c in containers if c.status == "empty"),
        unknown=sum(1 for c in containers if c.status == "unknown"),
        unrecorded=sum(1 for c in containers if c.status == "unrecorded"),
        labelled=sum(1 for c in containers if c.labelled),
        placed=sum(1 for c in containers if c.spatial is not None),
        categories=len(categories),
    )


# ── SitePlan sync & SQLite cache ─────────────────────────────────────────────

def _load_siteplan_cache(db: sqlite3.Connection) -> dict:
    row = db.execute("SELECT payload FROM siteplan_cache WHERE id = 1").fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["payload"])
    except Exception:
        return {}


def _save_siteplan_cache(db: sqlite3.Connection, data: dict) -> None:
    db.execute(
        "INSERT OR REPLACE INTO siteplan_cache (id, payload) VALUES (1, ?)",
        (json.dumps(data),),
    )


def sync_siteplan(db: sqlite3.Connection, *, force: bool = False, client: httpx.Client | None = None) -> SitePlanState:
    endpoint = upstream_url()
    cached = _load_siteplan_cache(db)
    if not endpoint:
        return SitePlanState(
            plan=cached.get("plan"),
            plan_id=cached.get("plan_id"),
            revision=int(cached.get("revision") or 0),
            updated_at=cached.get("updated_at"),
            synced_at=cached.get("synced_at"),
            editor_url=editor_url(cached.get("plan_id")),
            upstream_configured=False,
        )

    token = os.environ.get("STORAGE_SITEPLAN_TOKEN", "").strip()
    now_mono = time.monotonic()

    with _sync_lock:
        if _sync_state["url"] != endpoint:
            _sync_state.update({"url": endpoint, "last_check": 0.0})

        if not force and cached.get("plan") is not None and (now_mono - float(_sync_state["last_check"])) < SYNC_TTL_SECONDS:
            return SitePlanState(
                plan=cached.get("plan"),
                plan_id=cached.get("plan_id"),
                revision=int(cached.get("revision") or 0),
                updated_at=cached.get("updated_at"),
                synced_at=cached.get("synced_at"),
                editor_url=editor_url(cached.get("plan_id")),
                upstream_configured=True,
            )

        headers: dict[str, str] = {"X-Siteplan-Consumer": "cq_storage"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if cached.get("etag") and cached.get("plan") is not None:
            headers["If-None-Match"] = str(cached["etag"])

        own = client is None
        http = client or httpx.Client(timeout=8.0)
        try:
            resp = http.get(endpoint, headers=headers)
        except Exception as exc:
            return SitePlanState(
                plan=cached.get("plan"),
                plan_id=cached.get("plan_id"),
                revision=int(cached.get("revision") or 0),
                updated_at=cached.get("updated_at"),
                synced_at=cached.get("synced_at"),
                editor_url=editor_url(cached.get("plan_id")),
                upstream_configured=True,
                stale=True,
                error=str(exc),
            )
        finally:
            if own:
                http.close()

        if resp.status_code == 304:
            _sync_state["last_check"] = time.monotonic()
            return SitePlanState(
                plan=cached.get("plan"),
                plan_id=cached.get("plan_id"),
                revision=int(cached.get("revision") or 0),
                updated_at=cached.get("updated_at"),
                synced_at=cached.get("synced_at"),
                editor_url=editor_url(cached.get("plan_id")),
                upstream_configured=True,
            )

        if resp.status_code != 200:
            return SitePlanState(
                plan=cached.get("plan"),
                plan_id=cached.get("plan_id"),
                revision=int(cached.get("revision") or 0),
                updated_at=cached.get("updated_at"),
                synced_at=cached.get("synced_at"),
                editor_url=editor_url(cached.get("plan_id")),
                upstream_configured=True,
                stale=True,
                error=f"Upstream returned HTTP {resp.status_code}",
            )

        body = resp.json()
        if isinstance(body, dict) and "plan" in body:
            raw_plan = body.get("plan")
            plan_id = body.get("id") or body.get("plan_id")
            revision = int(body.get("revision") or 0)
            updated_at = body.get("updated_at")
        else:
            raw_plan = body
            plan_id = None
            revision = int(cached.get("revision") or 0) + 1
            updated_at = now_iso()

        if raw_plan is not None and (not isinstance(raw_plan, dict) or raw_plan.get("format") != "siteplan" or raw_plan.get("version") != 1):
            return SitePlanState(
                plan=cached.get("plan"),
                plan_id=cached.get("plan_id"),
                revision=int(cached.get("revision") or 0),
                updated_at=cached.get("updated_at"),
                synced_at=cached.get("synced_at"),
                editor_url=editor_url(cached.get("plan_id")),
                upstream_configured=True,
                stale=True,
                error="Invalid siteplan.v1 document from upstream",
            )

        next_cache = {
            "plan": raw_plan,
            "plan_id": plan_id,
            "revision": revision,
            "etag": resp.headers.get("etag"),
            "updated_at": updated_at,
            "synced_at": now_iso(),
        }
        _save_siteplan_cache(db, next_cache)
        _sync_state["last_check"] = time.monotonic()
        return SitePlanState(
            plan=raw_plan,
            plan_id=plan_id,
            revision=revision,
            updated_at=updated_at,
            synced_at=next_cache["synced_at"],
            editor_url=editor_url(plan_id),
            upstream_configured=True,
        )
