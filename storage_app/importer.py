"""Lossless Markdown importer for Inventory Storage.md."""
from __future__ import annotations

import re
import sqlite3

from . import store
from .schema import ContainerCreate, ContainerStatus, MarkdownImportResult

RESERVED_STATUS: dict[str, ContainerStatus] = {
    "EMPTY": "empty",
    "UNKNOWN": "unknown",
    "UNRECORDED": "unrecorded",
}


def _slugify(raw: str) -> str:
    s = raw.strip().lower()
    s = re.sub(r"[()]+", " ", s)
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return s.strip("_") or "area"


def _heading_to_segments(h2: str, h3: str | None = None) -> list[str]:
    """Convert Storage.md headings like 'Garage office' + 'Shelves (white back)' to pure segments."""
    h2_clean = h2.strip()
    parts: list[str] = []
    # Match known top-level areas ("Garage ...", "House ...", "Garden ...")
    m = re.match(r"^(House|Garage|Garden)\s+(.+)$", h2_clean, re.IGNORECASE)
    if m:
        root = m.group(1).capitalize()
        rest = _slugify(m.group(2))
        parts = [root, rest]
    else:
        parts = [_slugify(h2_clean)]
    if h3 and h3.strip():
        parts.append(_slugify(h3))
    return parts


def parse_storage_markdown(markdown: str) -> tuple[list[str], list[ContainerCreate]]:
    """Parse YAML front matter categories and all container table rows from Storage.md."""
    categories: list[str] = []
    containers: list[ContainerCreate] = []

    lines = markdown.splitlines()
    idx = 0
    # Parse YAML front matter if present
    if lines and lines[0].strip() == "---":
        idx = 1
        in_cats = False
        while idx < len(lines) and lines[idx].strip() != "---":
            line = lines[idx]
            if re.match(r"^\s*storage_categories\s*:", line):
                in_cats = True
            elif re.match(r"^\s*[a-zA-Z0-9_-]+\s*:", line):
                in_cats = False
            elif in_cats:
                m = re.match(r"^\s*-\s*(.+?)\s*$", line)
                if m:
                    val = m.group(1).strip().strip("'\"")
                    if val:
                        categories.append(val)
            idx += 1
        idx += 1  # skip closing ---

    current_h2: str | None = None
    current_h3: str | None = None
    in_table = False

    while idx < len(lines):
        raw = lines[idx].strip()
        idx += 1

        if raw.startswith("## "):
            current_h2 = raw[3:].strip()
            current_h3 = None
            in_table = False
            continue
        if raw.startswith("### "):
            current_h3 = raw[4:].strip()
            in_table = False
            continue
        if not raw.startswith("|"):
            in_table = False
            continue

        cells = [c.strip() for c in raw.strip("|").split("|")]
        if len(cells) < 3:
            continue
        # Header or separator row
        if cells[0].lower() == "container" or all(set(c) <= {"-", ":", " "} for c in cells):
            in_table = True
            continue
        if not in_table or not current_h2:
            continue

        kind = cells[0].strip()
        if not kind:
            continue
        label_cell = cells[1].strip().lower() if len(cells) > 1 else ""
        labelled = label_cell in {"[x]", "x", "yes", "true"}
        contents_cell = cells[2].strip() if len(cells) > 2 else ""
        notes_cell = cells[3].strip() if len(cells) > 3 else ""

        upper = contents_cell.upper()
        if not contents_cell:
            status: ContainerStatus = "unrecorded"
            row_cats: list[str] = []
        elif upper in RESERVED_STATUS:
            status = RESERVED_STATUS[upper]
            row_cats = []
        else:
            status = "occupied"
            row_cats = [
                part.strip()
                for part in re.split(r"<br\s*/?>", contents_cell, flags=re.IGNORECASE)
                if part.strip()
            ]

        segments = _heading_to_segments(current_h2, current_h3)
        containers.append(
            ContainerCreate(
                kind=kind,
                labelled=labelled,
                status=status,
                categories=row_cats,
                notes=notes_cell,
                location_segments=segments,
            )
        )

    return categories, containers


def import_storage_markdown(
    db: sqlite3.Connection,
    markdown: str,
    *,
    actor: str = "import",
    replace_existing: bool = False,
) -> MarkdownImportResult:
    categories, containers = parse_storage_markdown(markdown)
    if replace_existing:
        db.execute("DELETE FROM container_categories")
        db.execute("DELETE FROM containers")
    for cat in categories:
        store.ensure_category(db, cat)
    added = 0
    for item in containers:
        store.create_container(db, item, actor)
        added += 1
    total_cats = int(db.execute("SELECT COUNT(*) FROM categories").fetchone()[0])
    total_boxes = int(db.execute("SELECT COUNT(*) FROM containers").fetchone()[0])
    store.audit(db, actor, "import-markdown", "storage.md", f"added={added} categories={total_cats}")
    return MarkdownImportResult(
        categories_total=total_cats,
        containers_added=added,
        containers_total=total_boxes,
    )
