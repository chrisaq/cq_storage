from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, Field

ContainerStatus = Literal["occupied", "empty", "unknown", "unrecorded"]
MountKind = Literal["floor", "shelf", "rack", "wall", "ceiling", "desk", "outdoor"]

ATTR_KEY_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def validate_segment(segment: str) -> str:
    if (
        not isinstance(segment, str)
        or not segment
        or segment.strip() != segment
        or len(segment.encode("utf-8")) > 128
        or "." in segment
        or segment in {"*", "**"}
        or any(unicodedata.category(ch).startswith("C") for ch in segment)
    ):
        raise ValueError(f"Invalid location segment {segment!r}")
    return segment


def validate_segments(segments: list[str]) -> list[str]:
    if len(segments) > 32:
        raise ValueError("Location path supports at most 32 segments")
    return [validate_segment(s) for s in segments]


def normalize_attrs(attrs: dict[str, str] | None) -> dict[str, str]:
    if not attrs:
        return {}
    out: dict[str, str] = {}
    for raw_k, raw_v in attrs.items():
        if not isinstance(raw_k, str) or not isinstance(raw_v, str):
            raise ValueError("Attributes must be string key/value pairs")
        k = raw_k.strip()
        v = raw_v.strip()
        if not v:
            continue
        if not ATTR_KEY_RE.match(k):
            raise ValueError(f"Invalid attribute key {raw_k!r}")
        if len(v.encode("utf-8")) > 128 or any(unicodedata.category(ch).startswith("C") for ch in v):
            raise ValueError(f"Invalid attribute value for {k!r}")
        out[k] = v
    if len(out) > 32:
        raise ValueError("At most 32 attributes are supported")
    return out


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)


class CategoryMerge(BaseModel):
    target_id: int


class CategoryOut(BaseModel):
    id: int
    name: str
    description: str
    container_count: int = 0
    created_at: str


class SpatialInput(BaseModel):
    level_id: str = Field(min_length=1, max_length=120)
    x_m: float
    y_m: float
    z_m: float | None = Field(default=None, ge=-20, le=100)
    mount: MountKind | None = None

    def validate_finite(self) -> None:
        if not (math.isfinite(self.x_m) and math.isfinite(self.y_m)):
            raise ValueError("Coordinates must be finite numbers")
        if self.z_m is not None and not math.isfinite(self.z_m):
            raise ValueError("z_m must be finite")


class ContainerCreate(BaseModel):
    kind: str = Field(min_length=1, max_length=160)
    label: str = Field(default="", max_length=160)
    labelled: bool = False
    status: ContainerStatus = "unrecorded"
    categories: list[str] = Field(default_factory=list, max_length=32)
    notes: str = Field(default="", max_length=2000)
    location_segments: list[str] = Field(default_factory=list, max_length=32)
    spatial: SpatialInput | None = None
    attrs: dict[str, str] = Field(default_factory=dict)


class ContainerUpdate(BaseModel):
    kind: str | None = Field(default=None, min_length=1, max_length=160)
    label: str | None = Field(default=None, max_length=160)
    labelled: bool | None = None
    status: ContainerStatus | None = None
    categories: list[str] | None = Field(default=None, max_length=32)
    notes: str | None = Field(default=None, max_length=2000)
    location_segments: list[str] | None = Field(default=None, max_length=32)
    spatial: SpatialInput | None = None
    clear_spatial: bool = False
    attrs: dict[str, str] | None = None


class ContainerOut(BaseModel):
    id: str
    kind: str
    label: str
    labelled: bool
    status: ContainerStatus
    categories: list[str]
    notes: str
    location_segments: list[str]
    location_path: str
    spatial: SpatialInput | None = None
    attrs: dict[str, str] = Field(default_factory=dict)
    updated_at: str
    updated_by: str


class SitePlanState(BaseModel):
    plan: dict[str, Any] | None = None
    plan_id: str | None = None
    revision: int = 0
    updated_at: str | None = None
    synced_at: str | None = None
    editor_url: str | None = None
    upstream_configured: bool = False
    stale: bool = False
    error: str | None = None


class StorageStats(BaseModel):
    total_containers: int
    occupied: int
    empty: int
    unknown: int
    unrecorded: int
    labelled: int
    placed: int
    categories: int


class ViewerInfo(BaseModel):
    role: Literal["admin", "viewer"]
    can_edit: bool
    auth_required: bool


class StorageSnapshot(BaseModel):
    categories: list[CategoryOut]
    containers: list[ContainerOut]
    siteplan: SitePlanState
    stats: StorageStats
    viewer: ViewerInfo


class MarkdownImportInput(BaseModel):
    markdown: str = Field(min_length=1)
    replace_existing: bool = False


class MarkdownImportResult(BaseModel):
    categories_total: int
    containers_added: int
    containers_total: int
