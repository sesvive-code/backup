from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path

from .database import one, query, rows
from .config import settings
from .parsers import read_source


class NotFound(Exception):
    pass


def entity(conn, id_, kind=None):
    record = one(conn, """SELECT * FROM knowledge.current_entities WHERE id=:id
        AND (CAST(:kind AS text) IS NULL OR kind=:kind)""", id=id_, kind=kind)
    if record is None:
        raise NotFound()
    return record


def verify_active_source(record):
    try:
        actual = read_source(settings.sources[record["scope"]], record["path"], settings.max_file_bytes)
    except (OSError, ValueError) as exc:
        raise ValueError("The original source is unavailable") from exc
    if sha256(actual).hexdigest() != record["digest"]:
        raise ValueError("The original source changed. Reingest it before using version-sensitive results.")


def children(conn, parent, kind, limit=100, offset=0):
    return rows(conn, """SELECT * FROM knowledge.current_entities
        WHERE file_id=:file AND digest=:digest AND parent_ref=:ref AND kind=:kind
        ORDER BY ordinal,id LIMIT :limit OFFSET :offset""", file=parent["file_id"], digest=parent["digest"],
                ref=parent["ref"], kind=kind, limit=limit, offset=offset)


def definition(conn, table):
    result = one(conn, """SELECT * FROM knowledge.current_entities
        WHERE file_id=:file AND digest=:digest AND ref=:ref AND kind='table_definition'""",
                 file=table["file_id"], digest=table["digest"],
                 ref=(table["ref"].rsplit("!", 1)[0] + "!" if "!" in table["ref"] else "") + (table["data"].get("Definition") or ""))
    if not result:
        raise ValueError("Table definition is absent from this export")
    return result


def lookup(conn, id_, values, verify_source=True):
    table = entity(conn, id_, "table")
    if verify_source:
        verify_active_source(table)
    detail = definition(conn, table)["data"]
    conditions = detail["conditions"]
    columns = {c["ColumnName"]: (c, rule.get("MatchOpDefinition"))
               for rule in conditions for c in rule["columns"]}
    if set(values) != set(columns):
        raise ValueError(f"Provide every lookup argument: {', '.join(columns)}")
    clauses = []
    params = {"file": table["file_id"], "digest": table["digest"], "ref": table["ref"]}
    for i, (key, value) in enumerate(values.items()):
        config, operator = columns[key]
        if operator != "rtm:ExactMatchOpDef" or not config.get("PhysicalColumnName") or config.get("MultiSelect") == "true":
            raise ValueError(f"Exact lookup cannot resolve the exported match operator for {key}")
        if value is None:
            raise ValueError(f"Lookup argument {key} requires a value")
        expr = f"(data->>CAST(:key{i} AS text))"
        params[f"key{i}"] = config["PhysicalColumnName"]
        params[f"val{i}"] = value
        if config.get("ColumnType") in {"Decimal", "Integer", "Long"}:
            try:
                if not Decimal(value).is_finite():
                    raise InvalidOperation()
            except InvalidOperation as exc:
                raise ValueError(f"{key} must be a finite decimal value") from exc
            clauses.append(f"CAST({expr} AS numeric)=CAST(:val{i} AS numeric)")
        else:
            clauses.append(f"{expr}=:val{i}")
    found = rows(conn, """SELECT id,path,location,data FROM knowledge.current_entities
        WHERE file_id=:file AND digest=:digest AND parent_ref=:ref AND kind='row'"""
                 + "".join(" AND " + clause for clause in clauses) + " ORDER BY ordinal,id LIMIT 2", **params)
    if len(found) != 1:
        return {"status": "ambiguous" if found else "missing", "matches": found}
    row = found[0]
    factors = {c["ColumnName"]: row["data"].get(c["PhysicalColumnName"]) for c in detail["factors"]}
    complete = factors and all(v is not None for v in factors.values())
    return {"status": "verified" if complete else "incomplete", "factors": factors, "source": row}


def comparison(conn, left, right):
    a, b = [entity(conn, id_, "ratebook") for id_ in (left, right)]
    for book in (a, b):
        verify_active_source(book)

    def items(book):
        related = rows(conn, """SELECT id,kind,code,ref,parent_ref,path,location,ordinal,data FROM knowledge.current_entities
            WHERE file_id=:file AND digest=:digest AND
            (parent_ref=:ref OR kind IN ('table_definition','row','step','parameter'))
            AND coalesce(location->>'entry','')=:entry ORDER BY ordinal,id""",
                       file=book["file_id"], digest=book["digest"], ref=book["ref"],
                       entry=book["location"].get("entry", ""))
        table_codes = {i["ref"]: i["code"] for i in related if i["kind"] == "table"}
        routine_codes = {i["ref"]: i["code"] for i in related if i["kind"] == "routine"}
        grouped = defaultdict(list)
        for row in related:
            kind = row["kind"]
            key = row["code"]
            if kind == "row":
                key = table_codes.get(row["parent_ref"], row["parent_ref"])
            elif kind == "step":
                key = f"{routine_codes.get(row['parent_ref'], row['parent_ref'])}:{row['ordinal']}"
            grouped[(kind, key)].append(row)
        return grouped

    def values(group, kind):
        return [{k: v for k, v in item["data"].items()
                 if (kind, k) not in {("row", "RateTable"), ("step", "CalcRoutineDefinition"), ("table", "RateBook")}}
                for item in group or []]
    l, r = items(a), items(b)
    differences = []
    for key in sorted(l.keys() | r.keys()):
        old, new = l.get(key), r.get(key)
        if values(old, key[0]) != values(new, key[0]):
            differences.append({"kind": key[0], "code": key[1], "change": "added" if not old else "removed" if not new else "changed",
                                "before_count": len(old or []), "after_count": len(new or []),
                                "before": (old or [])[:25], "after": (new or [])[:25]})
    if a["data"] != b["data"]:
        differences.insert(0, {"kind": "ratebook", "code": a["code"], "change": "changed", "before": [a], "after": [b]})
    return {"left": a, "right": b, "change_count": len(differences), "changes": differences[:200],
            "alignment": "Table and routine codes, source row order, and exported step order",
            "truncated": len(differences) > 200}


def validation(conn, id_):
    book = entity(conn, id_, "ratebook")
    selected = rows(conn, """SELECT id,kind,ref,code,path,location FROM knowledge.current_entities
        WHERE file_id=:file AND digest=:digest AND coalesce(location->>'entry','')=:entry
        AND (kind IN ('table','routine','step','unresolved','parameter_set')) ORDER BY id""",
                    file=book["file_id"], digest=book["digest"], entry=book["location"].get("entry", ""))
    findings = [{"severity": "error", "issue": "Missing exported routine", "source": s}
                for s in selected if s["kind"] == "unresolved"]
    metadata = book["data"]
    try:
        start = datetime.fromisoformat(metadata["EffectiveDate"]) if metadata.get("EffectiveDate") else None
        end = datetime.fromisoformat(metadata["ExpirationDate"]) if metadata.get("ExpirationDate") else None
        if start and end and end <= start:
            findings.append({"severity": "error", "issue": "Expiration must follow the effective date", "source": book["location"]})
    except (ValueError, TypeError):
        findings.append({"severity": "error", "issue": "Invalid or incompatible export dates", "source": book["location"]})
    if not metadata.get("BookEdition"):
        findings.append({"severity": "error", "issue": "Missing ratebook edition", "source": book["location"]})
    checked = {s["id"]: s for s in selected if s["kind"] in {"table", "routine", "step"}}
    unresolved = rows(conn, """SELECT r.source_id AS source, r.target_ref, r.target_kind, r.relation, r.certainty,
                CAST(NULL AS bigint) AS target
        FROM knowledge.references r
        WHERE r.source_id=ANY(CAST(:ids AS bigint[]))
          AND r.target_kind IN ('table_definition','ratebook','parameter_set','table_code')
          AND NOT EXISTS (
              SELECT 1 FROM knowledge.current_entities t
              WHERE t.file_id=:file AND t.digest=:digest AND coalesce(t.location->>'entry','')=:entry
                AND ((t.kind=r.target_kind AND t.ref=r.target_ref)
                  OR (r.target_kind='table_code' AND t.kind='table' AND t.code=r.target_ref))
          )
        ORDER BY r.source_id,r.target_ref,r.relation""",
                      ids=list(checked), file=book["file_id"], digest=book["digest"],
                      entry=book["location"].get("entry", ""))
    for edge in unresolved:
        item = checked[edge["source"]]
        if item["kind"] in {"table", "routine"}:
            findings.append({"severity": "error", "issue": "Unresolved export reference", "reference": edge})
        elif edge["target_kind"] == "table_code":
            findings.append({"severity": "warning", "issue": "Table lookup could not be resolved within this export",
                             "reference": edge, "source": item["location"]})
    return {"ratebook": book["id"], "checks": ["Edition and dates", "Exported routine links", "Table definitions",
                                                "Routine parameter sets", "Step table references"],
            "ready_for_local_snapshot": not any(f["severity"] == "error" for f in findings), "findings": findings}


def scenarios(conn, id_, limit):
    table = entity(conn, id_, "table")
    verify_active_source(table)
    d = definition(conn, table)["data"]
    columns = [c for op in d["conditions"] for c in op["columns"]]
    items = []
    for row in children(conn, table, "row", limit):
        values = {c["ColumnName"]: row["data"].get(c["PhysicalColumnName"]) for c in columns}
        result = {"status": "unverified"}
        if all(v is not None for v in values.values()):
            try:
                result = lookup(conn, id_, values, verify_source=False)
            except ValueError:
                pass
        items.append({"title": f"Exact factor lookup from row {row['ordinal']}", "inputs": values,
                      "expected_factors": result.get("factors"), "status": result["status"],
                      "source": {"id": row["id"], "path": row["path"], "location": row["location"]}})
    return {"items": items}


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class LocalSnapshotAdapter:
    target = "local-snapshot"

    def __init__(self):
        self.directory = Path(__file__).resolve().parents[2] / "artifacts" / "migration"

    def verify(self, id_, fingerprint):
        path = self.directory / f"{id_}-{fingerprint}.json"
        if path.is_file() and sha256(path.read_bytes()).hexdigest() == fingerprint:
            return {"verified": True, "artifact": path.name, "sha256": fingerprint}
        return {"verified": False}

    def apply(self, id_, snapshot, fingerprint):
        import os
        from tempfile import NamedTemporaryFile

        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{id_}-{fingerprint}.json"
        if not self.verify(id_, fingerprint)["verified"]:
            temp_path = None
            try:
                with NamedTemporaryFile(dir=self.directory, delete=False) as temp:
                    temp_path = Path(temp.name)
                    temp.write(encoded(snapshot).encode("utf-8"))
                    temp.flush()
                    os.fsync(temp.fileno())
                temp_path.replace(path)
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
        return self.verify(id_, fingerprint)


adapter = LocalSnapshotAdapter()


def audit(conn, actor, action, subject):
    query(conn, "INSERT INTO audit.events(actor,action,subject) VALUES(:actor,:action,:subject)",
          actor=actor, action=action, subject=str(subject))


def create_plan(conn, id_, owner):
    book = entity(conn, id_, "ratebook")
    report = validation(conn, id_)
    items = rows(conn, """SELECT kind,ref,parent_ref,ordinal,code,name,location,data
        FROM knowledge.current_entities WHERE file_id=:file AND digest=:digest
        AND coalesce(location->>'entry','')=:entry ORDER BY ordinal,id""",
                 file=book["file_id"], digest=book["digest"], entry=book["location"].get("entry", ""))
    snapshot = {"target": adapter.target, "digest": book["digest"], "path": book["path"], "entities": items, "validation": report}
    payload = encoded(snapshot)
    fingerprint = sha256(payload.encode()).hexdigest()
    plan = one(conn, """INSERT INTO migration.plans(entity_id,owner,snapshot,fingerprint)
        VALUES(:id,:owner,CAST(:snapshot AS jsonb),:fingerprint)
        RETURNING id,entity_id,owner,status,fingerprint""", id=id_, owner=owner, snapshot=payload, fingerprint=fingerprint)
    audit(conn, owner, "migration.plan", plan["id"])
    return {**plan, "validation": report, "items": len(items)}


def transition(conn, id_, action, actor, role, fingerprint):
    plan = one(conn, "SELECT * FROM migration.plans WHERE id=:id FOR UPDATE", id=id_)
    if not plan:
        raise NotFound()
    if fingerprint != plan["fingerprint"]:
        raise ValueError("Plan fingerprint changed")
    source = entity(conn, plan["entity_id"], "ratebook")
    states = {"dry-run": ("planned", "previewed"), "approve": ("previewed", "approved"),
              "reject": ("previewed", "rejected"), "execute": ("approved", "verified")}
    current, next_state = states[action]
    if plan["status"] != current:
        if action == "execute" and plan["status"] == "verified" and actor == plan["owner"]:
            return {"id": id_, "status": "verified", "fingerprint": fingerprint,
                    "result": adapter.verify(id_, fingerprint)}
        raise ValueError(f"Plan must be in state {current}")
    if action in {"approve", "reject"} and (role != "approver" or actor == plan["owner"]):
        raise PermissionError()
    if action in {"dry-run", "execute"} and actor != plan["owner"]:
        raise PermissionError()
    verify_active_source(source)
    report = plan["snapshot"]["validation"]
    if action in {"approve", "execute"} and not report["ready_for_local_snapshot"]:
        raise ValueError("Validation findings block approval and execution")
    result = {"items": len(plan["snapshot"]["entities"]), "validation": report}
    if action == "execute":
        result = adapter.apply(id_, plan["snapshot"], fingerprint)
        if not result["verified"]:
            raise ValueError("Local snapshot verification failed")
    query(conn, """UPDATE migration.plans SET status=:status,approver=coalesce(:approver,approver),
        result=CAST(:result AS jsonb) WHERE id=:id""", status=next_state,
          approver=actor if action in {"approve", "reject"} else None, result=encoded(result), id=id_)
    audit(conn, actor, "migration." + action, id_)
    return {"id": id_, "status": next_state, "fingerprint": fingerprint, "result": result}
