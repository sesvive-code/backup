"""Structured RateBook inventory for the Rating Insights dashboard."""
from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

from core.catalog import Catalog

_lock = threading.RLock()
_catalogs: dict[str, Catalog] = {}


def _ratebook_roots(workspace: Path, state: dict) -> list[Path]:
    candidates = [workspace / "data" / "ratebooks"]
    for project, root in state.get("projects", {}).items():
        source_type = state.get("project_source_types", {}).get(project)
        if source_type == "ratebook" or "ratebook" in project.lower():
            candidates.append(Path(root))
    roots = []
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve(strict=True)
        except OSError:
            continue
        if resolved.is_dir() and resolved not in roots:
            roots.append(resolved)
    return roots


def _catalog(root: Path, app_dir: Path) -> Catalog:
    key = str(root)
    with _lock:
        catalog = _catalogs.get(key)
        if catalog is None:
            digest = hashlib.sha256(key.encode()).hexdigest()[:16]
            catalog = Catalog(root, dataset=root.name.lower(), cache_path=app_dir / "data" / "catalog" / f"{digest}-v2.sqlite3")
            _catalogs[key] = catalog
        return catalog


def ratebook_insights(workspace: Path, app_dir: Path, state: dict) -> dict:
    records: dict[str, dict] = {}
    warnings = []
    root_summaries = []
    for root in _ratebook_roots(workspace, state):
        try:
            catalog = _catalog(root, app_dir)
            result = catalog.query(page=1, page_size=100, sort="effective_desc")
            for book in result["books"]:
                record = {**book, "source_root": root.name}
                records.setdefault(book["book_id"], record)
            for page in range(2, result["pages"] + 1):
                for book in catalog.query(page=page, page_size=100, sort="effective_desc")["books"]:
                    records.setdefault(book["book_id"], {**book, "source_root": root.name})
            warnings.extend(f"{root.name}: {warning}" for warning in result["warnings"])
            root_summaries.append({"name": root.name, "path": str(root), "books": result["summary"]["total_books"]})
        except Exception as exc:
            warnings.append(f"{root.name}: {type(exc).__name__}: {exc}")

    books = list(records.values())
    books.sort(key=lambda item: (item.get("status", "").lower() == "active", item.get("effective", ""), item.get("edition", 0)), reverse=True)
    summary = {
        "files": len({(book.get("source_root"), book.get("source_file")) for book in books}),
        "books": len(books),
        "families": len({book.get("code", "") for book in books}),
        "editions": len({(book.get("code", ""), book.get("edition")) for book in books}),
        "tables": sum(int(book.get("table_count", 0)) for book in books),
        "factor_rows": sum(int(book.get("row_count", 0)) for book in books),
        "routines": sum(int(book.get("routine_count", 0)) for book in books),
        "active": sum(book.get("status", "").lower() == "active" for book in books),
    }
    return {"summary": summary, "books": books[:100], "roots": root_summaries, "warnings": warnings[:40]}


def dataset_catalog(workspace: Path, app_dir: Path, state: dict, force: bool = False) -> dict:
    """Return selectable dataset roots, catalog revisions and their ratebooks."""
    datasets = []
    warnings = []
    for root in _ratebook_roots(workspace, state):
        try:
            catalog = _catalog(root, app_dir)
            if force:
                catalog.refresh(force=True)
            result = catalog.query(page=1, page_size=100, sort="effective_desc")
            books = list(result["books"])
            for page in range(2, result["pages"] + 1):
                books.extend(catalog.query(page=page, page_size=100, sort="effective_desc")["books"])
            datasets.append({"dataset_id": hashlib.sha256(str(root).encode()).hexdigest()[:20],
                "name": root.name, "path": str(root), "revision": result["generation"],
                "synthetic": result["synthetic"], "books": books})
            warnings.extend(f"{root.name}: {warning}" for warning in result["warnings"])
        except Exception as exc:
            warnings.append(f"{root.name}: {type(exc).__name__}: {exc}")
    return {"datasets": datasets, "warnings": warnings[:40]}


def selected_book_detail(workspace: Path, app_dir: Path, state: dict,
                         dataset_id: str, book_id: str, expected_revision: str = "", *,
                         timings: dict | None = None, include_routine_facts: bool = False) -> dict:
    """Load table/routine facts for one catalog dataset and one book only."""
    roots = _ratebook_roots(workspace, state)
    root = next((candidate for candidate in roots
                 if hashlib.sha256(str(candidate).encode()).hexdigest()[:20] == dataset_id), None)
    if root is None:
        raise ValueError("Selected ratebook dataset is no longer available; refresh the catalog")
    catalog = _catalog(root, app_dir)
    started = time.perf_counter()
    catalog.refresh()
    revision = catalog.generation()
    if timings is not None:
        timings["catalog_seconds"] = time.perf_counter() - started
    if expected_revision and revision != expected_revision:
        raise RuntimeError("Catalog revision changed; refresh the catalog and select the book again")
    record = catalog.record(book_id)
    selection, book = catalog.selected_store(book_id)
    tables = []
    normalized = lambda value: ''.join(ch.lower() for ch in value if ch.isalnum())
    by_code = {}
    for table in book.tables.values():
        resolved, resolved_book, inherited = selection.resolve_table(table.code)
        item = {"code": table.code, "name": table.name, "row_count": len(resolved.rows),
            "inherited": inherited, "edition": book.edition, "row_source_edition": resolved_book.edition,
            "dimensions": [column.name for op in table.matchops for column in op.columns],
            "factors": [column.name for column in table.factors]}
        tables.append(item)
        by_code[normalized(table.code)] = item
    routines = []
    unresolved = set()
    for routine in book.routines.values():
        refs = []
        for code in sorted(routine.tables):
            table = by_code.get(normalized(code))
            if table:
                refs.append({"code": code, "name": table["name"], "row_count": table["row_count"],
                             "inherited": table["inherited"], "resolved": True})
            else:
                refs.append({"code": code, "name": "", "row_count": 0, "inherited": False, "resolved": False})
                unresolved.add(code)
        routines.append({"code": routine.code, "name": routine.name, "step_count": len(routine.lines),
                         "steps": routine.lines, "references": refs})
    detail = {"dataset_id": dataset_id, "dataset_name": root.name, "revision": revision, "book": record,
        "tables": tables, "routines": routines, "unresolved_references": sorted(unresolved),
        "tables_with_inherited_rows": sum(item["inherited"] for item in tables),
        "resolved_rows": sum(item["row_count"] for item in tables),
        "warnings": catalog.warnings()[:20]}
    if include_routine_facts:
        detail["parsed_routines"] = book.routines
    return detail
