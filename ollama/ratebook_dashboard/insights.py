"""Deterministic analytics calculated from the parsed SQLite data."""
from __future__ import annotations

import json


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _loads(value, fallback=None):
    try:
        return json.loads(value or "null")
    except (TypeError, ValueError):
        return fallback


def key_findings(conn, limit: int = 8) -> list[str]:
    facts = []
    totals = conn.execute("""SELECT (SELECT count(*) FROM ratebooks) books,
        (SELECT count(*) FROM rate_tables) tables,(SELECT count(*) FROM routines) routines,
        (SELECT count(*) FROM factors) factors,(SELECT count(*) FROM table_rows) rows""").fetchone()
    if not totals or not totals["books"]:
        return ["No ratebooks have been parsed yet. Choose a folder and use Re-scan folder."]
    facts.append(f"Parsed {totals['books']:,} ratebooks with {totals['tables']:,} tables and {totals['rows']:,} rows.")
    facts.append(f"Found {totals['routines']:,} routines and {totals['factors']:,} factor/parameter definitions.")
    top = conn.execute("""SELECT t.code,t.name,count(r.id) uses FROM rate_tables t
        LEFT JOIN "references" r ON r.table_id=t.id AND r.reference_type='routine_table'
        GROUP BY t.id ORDER BY uses DESC,t.row_count DESC LIMIT 1""").fetchone()
    if top:
        facts.append(f"Most-referenced table: {top['code'] or top['name']} ({top['uses']} routine references).")
    orphan = conn.execute("""SELECT count(*) FROM rate_tables t WHERE NOT EXISTS
        (SELECT 1 FROM "references" r WHERE r.table_id=t.id AND r.reference_type='routine_table')""").fetchone()[0]
    if orphan:
        facts.append(f"{orphan:,} tables have no routine reference recorded.")
    longest = conn.execute("""SELECT r.name,count(s.id) steps FROM routines r
        LEFT JOIN routine_steps s ON s.routine_id=r.id GROUP BY r.id ORDER BY steps DESC LIMIT 1""").fetchone()
    if longest:
        facts.append(f"Longest routine: {longest['name']} ({longest['steps']} ordered steps).")
    largest = conn.execute("SELECT code,name,row_count FROM rate_tables ORDER BY row_count DESC LIMIT 1").fetchone()
    if largest:
        facts.append(f"Largest table: {largest['code'] or largest['name']} ({largest['row_count']:,} rows).")
    changes = conn.execute("SELECT count(*) FROM parse_warnings").fetchone()[0]
    if changes:
        facts.append(f"Parser recorded {changes:,} warnings for review; unknown tags are retained in Parse warnings.")
    active = conn.execute("SELECT count(*) FROM ratebooks WHERE lower(status)='active'").fetchone()[0]
    facts.append(f"{active:,} parsed ratebooks are marked Active in their XML metadata.")
    return facts[:limit]


def overview_data(conn) -> dict:
    summary = dict(conn.execute("""SELECT count(*) ratebooks,
        (SELECT count(*) FROM rate_tables) rate_tables,
        (SELECT count(*) FROM routines) routines,
        (SELECT count(*) FROM factors) factors,
        (SELECT count(*) FROM table_rows) total_rows,
        count(DISTINCT NULLIF(state,'')) states FROM ratebooks""").fetchone())
    state_values = {row[0] for row in conn.execute("""SELECT DISTINCT CAST(j.value AS TEXT)
        FROM table_rows r, json_each(r.dimensions_json) j
        WHERE lower(j.key) IN ('state','jurisdiction') AND j.value IS NOT NULL AND CAST(j.value AS TEXT)!=''
        LIMIT 10000""")}
    summary["states"] = max(summary.get("states") or 0, len(state_values))
    summary["state_values"] = sorted(state_values)
    by_book = [dict(row) for row in conn.execute("""SELECT b.name,b.file_name,b.state,b.line_of_business,
        count(t.id) tables FROM ratebooks b LEFT JOIN rate_tables t ON t.ratebook_id=b.id
        GROUP BY b.id ORDER BY tables DESC,b.name LIMIT 100""")]
    by_lob = [dict(row) for row in conn.execute("""SELECT coalesce(NULLIF(line_of_business,''),NULLIF(policy_line,''),'Unspecified') line_of_business,
        count(DISTINCT b.id) books,count(t.id) tables FROM ratebooks b LEFT JOIN rate_tables t ON t.ratebook_id=b.id
        GROUP BY line_of_business ORDER BY tables DESC""")]
    coverage = [dict(row) for row in conn.execute("""SELECT id,name,file_name,line_of_business,state,effective_date,expiration_date,status
        FROM ratebooks WHERE effective_date!='' ORDER BY effective_date""")]
    return {"summary": summary, "tables_per_book": by_book, "tables_per_lob": by_lob,
            "effective_coverage": coverage}


def table_complexity(conn, limit: int = 100) -> list[dict]:
    return [dict(row) for row in conn.execute("""SELECT t.id,t.ratebook_id,t.code,t.name,t.row_count,
        (SELECT count(*) FROM json_each(t.dimensions_json,'$.columns')) dimensions,
        (SELECT count(*) FROM json_each(t.factors_json)) factors,
        (SELECT count(*) FROM "references" r WHERE r.table_id=t.id AND r.reference_type='routine_table') references_count,
        ((SELECT count(*) FROM json_each(t.dimensions_json,'$.columns')) * max(1,t.row_count) *
         (SELECT count(*) FROM "references" r WHERE r.table_id=t.id AND r.reference_type='routine_table')) complexity,
        b.name ratebook,b.state,b.line_of_business FROM rate_tables t JOIN ratebooks b ON b.id=t.ratebook_id
        ORDER BY complexity DESC,t.row_count DESC LIMIT ?""", (limit,))]


def data_quality(conn) -> dict:
    duplicate_rows = [dict(row) for row in conn.execute("""SELECT b.name ratebook,t.code,t.name,count(*) copies
        FROM table_rows a JOIN table_rows b_row ON a.table_id=b_row.table_id AND a.row_hash=b_row.row_hash AND a.id<b_row.id
        JOIN rate_tables t ON t.id=a.table_id JOIN ratebooks b ON b.id=t.ratebook_id
        GROUP BY a.table_id,a.row_hash ORDER BY copies DESC LIMIT 300""")]
    orphan_tables = [dict(row) for row in conn.execute("""SELECT b.name ratebook,t.code,t.name,t.row_count
        FROM rate_tables t JOIN ratebooks b ON b.id=t.ratebook_id WHERE NOT EXISTS
        (SELECT 1 FROM "references" r WHERE r.table_id=t.id AND r.reference_type='routine_table')
        ORDER BY t.row_count DESC LIMIT 500""")]
    unresolved = [dict(row) for row in conn.execute("""SELECT b.name ratebook,r.name routine,s.sort_order step,
        s.target_name missing_table FROM "references" s JOIN ratebooks b ON b.id=s.ratebook_id
        LEFT JOIN routines r ON r.id=s.routine_id WHERE s.reference_type='unresolved_table' LIMIT 500""")]
    empty_dimensions = []
    for table in conn.execute("SELECT id,code,name,dimensions_json FROM rate_tables"):
        schema = _loads(table[3], {}) or {}
        for col in schema.get("columns", []):
            col_name = col.get("name")
            if not col_name:
                continue
            missing = conn.execute("""SELECT count(*) FROM table_rows r
                WHERE r.table_id=? AND (json_extract(r.dimensions_json, ?) IS NULL OR json_extract(r.dimensions_json, ?)='')""",
                (table[0], f'$."{col_name}"', f'$."{col_name}"')).fetchone()[0]
            if missing:
                empty_dimensions.append({"table": table[1] or table[2], "dimension": col_name, "missing_rows": missing})
    date_gaps = []
    books = [dict(row) for row in conn.execute("""SELECT id,name,line_of_business,state,effective_date,expiration_date
        FROM ratebooks WHERE effective_date!='' ORDER BY line_of_business,state,effective_date""")]
    groups = {}
    for book in books:
        groups.setdefault((book["line_of_business"], book["state"]), []).append(book)
    for key, editions in groups.items():
        for previous, current in zip(editions, editions[1:]):
            expiry = previous.get("expiration_date")
            effective = current.get("effective_date")
            if expiry and effective and expiry < effective:
                date_gaps.append({"line_of_business": key[0], "state": key[1], "previous_book": previous["name"],
                                  "next_book": current["name"], "gap_start": expiry, "next_effective": effective})
    outliers = [dict(row) for row in conn.execute("""SELECT b.name ratebook,t.code,f.name factor,f.min_value,f.max_value,
        f.mean_value,f.stddev,f.value_count FROM factors f LEFT JOIN rate_tables t ON t.id=f.table_id
        JOIN ratebooks b ON b.id=f.ratebook_id WHERE f.stddev>0 AND
        (f.min_value < f.mean_value-3*f.stddev OR f.max_value > f.mean_value+3*f.stddev)
        ORDER BY f.value_count DESC LIMIT 300""")]
    return {"duplicates": duplicate_rows, "missing_dimensions": empty_dimensions,
            "date_gaps": date_gaps, "orphan_tables": orphan_tables,
            "unresolved_tables": unresolved, "outliers": outliers}


def compare_books(conn, old_id: int, new_id: int) -> dict:
    old_book = conn.execute("SELECT * FROM ratebooks WHERE id=?", (old_id,)).fetchone()
    new_book = conn.execute("SELECT * FROM ratebooks WHERE id=?", (new_id,)).fetchone()
    if not old_book or not new_book:
        raise ValueError("Choose two parsed ratebooks")

    def entities(table, book_id, key_fields, payload_fields):
        result = {}
        query = f"SELECT {','.join(key_fields + payload_fields)} FROM {table} WHERE ratebook_id=?"
        for row in conn.execute(query, (book_id,)):
            value = dict(row)
            key = "|".join(str(value.get(field) or "") for field in key_fields)
            result[key] = value
        return result

    old_tables = entities("rate_tables", old_id, ["code", "name"], ["row_count", "dimensions_json", "factors_json"])
    new_tables = entities("rate_tables", new_id, ["code", "name"], ["row_count", "dimensions_json", "factors_json"])
    table_changes = _diff_entities(old_tables, new_tables)
    old_routines = entities("routines", old_id, ["code", "name"], ["description", "inputs_json", "outputs_json"])
    new_routines = entities("routines", new_id, ["code", "name"], ["description", "inputs_json", "outputs_json"])
    routine_changes = _diff_entities(old_routines, new_routines)
    old_factors = entities("factors", old_id, ["name", "role", "data_type"], ["min_value", "max_value", "mean_value", "value_count"])
    new_factors = entities("factors", new_id, ["name", "role", "data_type"], ["min_value", "max_value", "mean_value", "value_count"])
    factor_changes = _diff_entities(old_factors, new_factors)
    value_changes = []
    for key in set(old_tables) & set(new_tables):
        old_table = conn.execute("SELECT id FROM rate_tables WHERE ratebook_id=? AND code=? AND name=?", (old_id, *key.split("|", 1))).fetchone()
        new_table = conn.execute("SELECT id FROM rate_tables WHERE ratebook_id=? AND code=? AND name=?", (new_id, *key.split("|", 1))).fetchone()
        if not old_table or not new_table:
            continue
        old_rows = conn.execute("SELECT dimensions_json,factor_values_json FROM table_rows WHERE table_id=? ORDER BY row_index", (old_table[0],))
        new_rows = conn.execute("SELECT dimensions_json,factor_values_json FROM table_rows WHERE table_id=? ORDER BY row_index", (new_table[0],))
        old_by_dimension = {_json(_loads(dims, {})): _loads(vals, {}) for dims, vals in old_rows}
        new_by_dimension = {_json(_loads(dims, {})): _loads(vals, {}) for dims, vals in new_rows}
        for dimensions in set(old_by_dimension) & set(new_by_dimension):
            for factor in set(old_by_dimension[dimensions]) & set(new_by_dimension[dimensions]):
                before, after = old_by_dimension[dimensions][factor], new_by_dimension[dimensions][factor]
                if isinstance(before, (int, float)) and isinstance(after, (int, float)) and before != after:
                    pct = ((after - before) / abs(before) * 100) if before else None
                    value_changes.append({"table": key, "dimensions": _loads(dimensions, {}), "factor": factor,
                                          "old": before, "new": after, "percent_change": pct})
    value_changes.sort(key=lambda item: abs(item["percent_change"] or 0), reverse=True)
    return {"old": dict(old_book), "new": dict(new_book), "tables": table_changes,
            "routines": routine_changes, "factors": factor_changes, "value_changes": value_changes[:1000]}


def _diff_entities(old: dict, new: dict) -> dict:
    added = [{"key": key, **new[key]} for key in new.keys() - old.keys()]
    removed = [{"key": key, **old[key]} for key in old.keys() - new.keys()]
    changed = []
    for key in old.keys() & new.keys():
        if any(old[key].get(field) != new[key].get(field) for field in old[key] if field != "id"):
            changed.append({"key": key, "old": old[key], "new": new[key]})
    return {"added": added, "removed": removed, "changed": changed}
