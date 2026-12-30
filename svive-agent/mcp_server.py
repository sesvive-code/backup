"""Read-only insurance knowledge tools over MCP stdio."""

import json
import logging
from functools import wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import gmtime, perf_counter
from typing import Any

import psycopg
from psycopg import sql
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import StrictInt, StrictStr

from calculator import calculate as evaluate_calculation
from db import FOLDERS, INDEX_EMPTY, chunk_relation, connect, has_chunks, indexed_files, read_index_status
from search import hybrid_search, validate_folder
from ratebook_service import analyze_export, compare_exports

audit = logging.getLogger("insurance_mcp.audit")
audit.setLevel(logging.INFO)
audit.propagate = False


class InsuranceMCP(FastMCP):
    async def call_tool(self, name, arguments):
        started = perf_counter()
        try:
            return await super().call_tool(name, arguments)
        finally:
            audit.info(json.dumps({
                "tool": name, "arguments": arguments,
                "duration_ms": round((perf_counter() - started) * 1000, 3),
            }))


mcp = InsuranceMCP("insurance-knowledge-base")
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def tool_errors(function):
    @wraps(function)
    def run(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        except psycopg.errors.UndefinedTable:
            raise ToolError("The index tables are missing. Check PGDATABASE and the database schema.") from None
        except psycopg.OperationalError:
            raise ToolError("PostgreSQL could not complete the request. Check the connection settings and database availability.") from None
        except psycopg.Error:
            raise ToolError("PostgreSQL could not read the index. Check schema, pgvector, and permissions.") from None
        except Exception:
            raise ToolError("The tool could not complete the request.") from None
    return run


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def search_documents(query: StrictStr, folder: StrictStr | None = None, k: StrictInt = 5) -> dict[str, Any]:
    """Search insurance documents with vector and keyword retrieval. k is capped at 20."""
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer.")
    results = hybrid_search(query, folder, min(k, 20))
    for hit in results.get("results", []):
        hit.pop("sources", None)
    return results


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def get_index_status() -> dict[str, Any]:
    """Report index counts, most recent file update and active indexing state."""
    with connect() as conn:
        return read_index_status(conn)


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def get_chunk(chunk_id: StrictInt, folder: StrictStr | None = None) -> dict[str, Any]:
    """Fetch a chunk's complete text and document metadata by ID."""
    if type(chunk_id) is not int or not 1 <= chunk_id <= 2**63 - 1:
        raise ValueError("Chunk ID must be a positive PostgreSQL bigint.")
    validate_folder(folder)
    with connect() as conn:
        if not has_chunks(conn):
            return INDEX_EMPTY.copy()
        row = conn.execute(
            sql.SQL("""SELECT id, chunk_key, folder, file_name, path, file_type, location, content
               FROM {} WHERE id = %s AND (%s::text IS NULL OR folder = %s)""").format(chunk_relation(conn, folder)),
            (chunk_id, folder, folder),
        ).fetchone()
    if row is None:
        raise ValueError("Chunk was not found.")
    return dict(zip(("chunk_id", "chunk_key", "folder", "file", "path", "type", "location", "content"), row))


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def list_files(folder: StrictStr | None = None) -> list[dict[str, Any]] | dict[str, str]:
    """List indexed files and chunk counts, optionally within ratebooks or rating_docs."""
    validate_folder(folder)
    with connect() as conn:
        if not has_chunks(conn):
            return INDEX_EMPTY.copy()
        rows = indexed_files(conn, folder)
    return [
        {"file": Path(path).name, "path": path, "folder": path.split("/", 1)[0],
         "type": Path(path).suffix.lower().lstrip("."), "chunk_count": count}
        for path, count in rows
    ]


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def get_table_rows(file: StrictStr, sheet: StrictStr, start_row: StrictInt, end_row: StrictInt,
                   folder: StrictStr | None = None) -> dict[str, Any]:
    """Read an indexed spreadsheet by relative path or unique basename. Rows are inclusive and start at 1 after the header."""
    validate_folder(folder)
    if not isinstance(file, str) or not file.strip() or len(file) > 1024 or "\x00" in file:
        raise ValueError("File must be a relative indexed path or a unique filename.")
    if not isinstance(sheet, str) or len(sheet) > 255 or "\x00" in sheet:
        raise ValueError("Sheet must be a valid worksheet name.")
    if (type(start_row) is not int or type(end_row) is not int
            or not 1 <= start_row <= end_row <= 1_048_575 or end_row - start_row >= 200):
        raise ValueError("Provide an inclusive range of up to 200 data rows, starting at row 1.")
    file = file.replace(chr(92), "/")
    with connect() as conn:
        if not has_chunks(conn):
            return INDEX_EMPTY.copy()
        matches = conn.execute(
            """SELECT path, mtime, size FROM indexed_files
               WHERE split_part(path, '/', 1) = ANY(%s)
               AND (%s::text IS NULL OR split_part(path, '/', 1) = %s)
               AND (path = %s OR regexp_replace(path, '^.*/', '') = %s)
               ORDER BY path LIMIT 2""",
            (list(FOLDERS), folder, folder, file, file),
        ).fetchall()
    if not matches:
        raise ValueError("Indexed spreadsheet was not found.")
    if len(matches) > 1:
        raise ValueError("Multiple indexed files match. Supply the full indexed relative path.")
    from table_rows import read_rows, source_path

    indexed_path, mtime, size = matches[0]
    path = source_path(indexed_path, mtime, size)
    rows = read_rows(path, sheet, start_row, end_row)
    return {"file": path.name, "path": indexed_path, "sheet": sheet, "rows": rows}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def analyze_ratebook(path: StrictStr) -> dict[str, Any]:
    """Inspect a Guidewire XML export by ratebooks-relative path, including explicit references."""
    report = analyze_export(path)
    return {key: report[key] for key in ("path", "sha256", "counts", "findings", "edges")}


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def compare_ratebooks(before: StrictStr, after: StrictStr) -> dict[str, Any]:
    """Compare two ratebook XML exports and trace affected entities through their references."""
    return compare_exports(analyze_export(before), analyze_export(after))


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def calculate(expression: StrictStr) -> dict[str, str | int | float]:
    """Evaluate arithmetic with numbers, +, -, *, /, **, %, parentheses, and round()."""
    return evaluate_calculation(expression)


if __name__ == "__main__":
    handler = RotatingFileHandler(
        Path(__file__).with_name("mcp_calls.log"), maxBytes=5_000_000, backupCount=3, encoding="utf-8",
    )
    formatter = logging.Formatter('{"timestamp":"%(asctime)sZ","call":%(message)s}', "%Y-%m-%dT%H:%M:%S")
    formatter.converter = gmtime
    handler.setFormatter(formatter)
    audit.addHandler(handler)
    mcp.run(transport="stdio")
