from __future__ import annotations

import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import importer, store
from .schema import (
    CategoryCreate,
    CategoryMerge,
    CategoryOut,
    CategoryUpdate,
    ContainerCreate,
    ContainerOut,
    ContainerUpdate,
    MarkdownImportInput,
    MarkdownImportResult,
    SitePlanState,
    StorageSnapshot,
    ViewerInfo,
)

COOKIE = "storage_session"
SESSION_DAYS = 30
bearer = HTTPBearer(auto_error=False)

app = FastAPI(title="Storage Inventory", version="1.0.0", docs_url="/api/v1/docs", openapi_url="/api/v1/openapi.json")


class LoginInput(BaseModel):
    token: str


def _admin_token() -> str:
    return os.environ.get("STORAGE_ADMIN_TOKEN", "").strip()


def _public_read() -> bool:
    return os.environ.get("STORAGE_PUBLIC_READ", "1") == "1"


def _check_secret(provided: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _write_origin_check(request: Request, auth: HTTPAuthorizationCredentials | None) -> None:
    if auth:
        return
    if request.headers.get("X-Storage-Write") != "1" or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Same-origin write required")
    origin = request.headers.get("origin")
    public_origin = os.environ.get("STORAGE_ORIGIN", str(request.base_url).rstrip("/"))
    if origin and origin != public_origin:
        raise HTTPException(403, "Same-origin write required")


def _session_valid(cookie_val: str | None) -> bool:
    if not cookie_val:
        return False
    with store.connect() as db:
        row = db.execute(
            "SELECT 1 FROM sessions WHERE digest = ? AND expires_at > ?",
            (store.digest(cookie_val), store.now_iso()),
        ).fetchone()
        return row is not None


def current_viewer(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> ViewerInfo:
    admin_tok = _admin_token()
    if not admin_tok:
        return ViewerInfo(role="admin", can_edit=True, auth_required=False)
    if auth and _check_secret(auth.credentials, admin_tok):
        return ViewerInfo(role="admin", can_edit=True, auth_required=True)
    if _session_valid(request.cookies.get(COOKIE)):
        return ViewerInfo(role="admin", can_edit=True, auth_required=True)
    if _public_read():
        return ViewerInfo(role="viewer", can_edit=False, auth_required=True)
    raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})


def require_admin(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    admin_tok = _admin_token()
    _write_origin_check(request, auth)
    if not admin_tok:
        return "admin"
    if auth:
        if _check_secret(auth.credentials, admin_tok):
            return "admin"
        raise HTTPException(403, "Admin token required")
    if _session_valid(request.cookies.get(COOKIE)):
        return "admin"
    raise HTTPException(401, "Admin sign-in required")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with store.connect() as db:
            db.execute("SELECT 1 FROM containers LIMIT 1")
    except Exception as exc:
        raise HTTPException(503, f"Database unavailable: {exc}") from exc
    return {"status": "ok"}


@app.get("/api/v1/session")
def get_session(viewer: ViewerInfo = Depends(current_viewer)) -> ViewerInfo:
    return viewer


@app.post("/api/v1/session")
def login(payload: LoginInput, request: Request, response: Response) -> ViewerInfo:
    _write_origin_check(request, None)
    admin_tok = _admin_token()
    if admin_tok and not _check_secret(payload.token.strip(), admin_tok):
        raise HTTPException(401, "Invalid admin token")
    raw = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    with store.connect(write=True) as db:
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (store.now_iso(),))
        db.execute("INSERT INTO sessions (digest, expires_at) VALUES (?, ?)", (store.digest(raw), expires))
    secure = os.environ.get("STORAGE_INSECURE_COOKIE") != "1"
    response.set_cookie(
        COOKIE,
        raw,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=SESSION_DAYS * 86400,
        path="/",
    )
    return ViewerInfo(role="admin", can_edit=True, auth_required=bool(admin_tok))


@app.delete("/api/v1/session")
def logout(request: Request, response: Response):
    _write_origin_check(request, None)
    if cookie := request.cookies.get(COOKIE):
        with store.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE digest = ?", (store.digest(cookie),))
    response.delete_cookie(COOKIE, path="/")
    return {"status": "ok"}


@app.get("/api/v1/snapshot")
def get_snapshot(viewer: ViewerInfo = Depends(current_viewer)) -> StorageSnapshot:
    with store.connect(write=bool(store.upstream_url())) as db:
        sp = store.sync_siteplan(db)
        cats = store.list_categories(db)
        boxes = store.list_containers(db)
        return StorageSnapshot(
            categories=cats,
            containers=boxes,
            siteplan=sp,
            stats=store.compute_stats(cats, boxes),
            viewer=viewer,
        )


@app.get("/api/v1/categories", dependencies=[Depends(current_viewer)])
def list_categories_route() -> list[CategoryOut]:
    with store.connect() as db:
        return store.list_categories(db)


@app.post("/api/v1/categories")
def create_category_route(payload: CategoryCreate, actor: str = Depends(require_admin)) -> CategoryOut:
    try:
        with store.connect(write=True) as db:
            return store.create_category(db, payload.name, payload.description, actor)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.patch("/api/v1/categories/{cat_id}")
def update_category_route(cat_id: int, payload: CategoryUpdate, actor: str = Depends(require_admin)) -> CategoryOut:
    try:
        with store.connect(write=True) as db:
            return store.update_category(db, cat_id, payload.name, payload.description, actor)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/v1/categories/{cat_id}/merge")
def merge_category_route(cat_id: int, payload: CategoryMerge, actor: str = Depends(require_admin)) -> CategoryOut:
    try:
        with store.connect(write=True) as db:
            return store.merge_category(db, cat_id, payload.target_id, actor)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/v1/categories/{cat_id}")
def delete_category_route(cat_id: int, actor: str = Depends(require_admin)):
    with store.connect(write=True) as db:
        if not store.delete_category(db, cat_id, actor):
            raise HTTPException(404, "Category not found")
    return {"status": "ok"}


@app.get("/api/v1/containers", dependencies=[Depends(current_viewer)])
def list_containers_route() -> list[ContainerOut]:
    with store.connect() as db:
        return store.list_containers(db)


@app.post("/api/v1/containers")
def create_container_route(payload: ContainerCreate, actor: str = Depends(require_admin)) -> ContainerOut:
    try:
        with store.connect(write=True) as db:
            return store.create_container(db, payload, actor)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.patch("/api/v1/containers/{container_id}")
def update_container_route(container_id: str, payload: ContainerUpdate, actor: str = Depends(require_admin)) -> ContainerOut:
    try:
        with store.connect(write=True) as db:
            return store.update_container(db, container_id, payload, actor)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/v1/containers/{container_id}")
def delete_container_route(container_id: str, actor: str = Depends(require_admin)):
    with store.connect(write=True) as db:
        if not store.delete_container(db, container_id, actor):
            raise HTTPException(404, "Container not found")
    return {"status": "ok"}


@app.get("/api/v1/siteplan", dependencies=[Depends(current_viewer)])
def get_siteplan_route() -> SitePlanState:
    with store.connect(write=bool(store.upstream_url())) as db:
        return store.sync_siteplan(db)


@app.post("/api/v1/siteplan/sync")
def sync_siteplan_route(_actor: str = Depends(require_admin)) -> SitePlanState:
    with store.connect(write=True) as db:
        sp = store.sync_siteplan(db, force=True)
    if sp.stale and sp.error:
        raise HTTPException(502, f"SitePlan sync failed: {sp.error}")
    return sp


@app.post("/api/v1/import/markdown")
def import_markdown_route(payload: MarkdownImportInput, actor: str = Depends(require_admin)) -> MarkdownImportResult:
    with store.connect(write=True) as db:
        return importer.import_storage_markdown(db, payload.markdown, actor=actor, replace_existing=payload.replace_existing)


# Serve built Svelte SPA if present
_dist = Path(os.environ.get("STORAGE_WEB_DIST", str(Path(__file__).resolve().parent.parent / "web" / "dist")))
if _dist.is_dir():
    _assets = _dist / "assets"
    if _assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets)), name="assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        if full_path.startswith("api/") or full_path.startswith("health/"):
            raise HTTPException(404, "Not found")
        candidate = _dist / full_path
        if full_path and candidate.is_file() and _dist in candidate.resolve().parents:
            return FileResponse(candidate)
        return FileResponse(_dist / "index.html")
