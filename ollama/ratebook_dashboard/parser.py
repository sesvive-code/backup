"""Memory-bounded Guidewire ratebook XML parser and incremental folder scanner."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import time

from lxml import etree

from .config import MAX_FILE_BYTES


KNOWN_TAGS = set("""
import RateBook BookCode BookDesc BookEdition BookGroup BookJurisdiction BookName BookOffering
CascadedLookup EffectiveDate ExpirationDate LastStatusChangeDate LastTableRowEdit PolicyLine
RateBookCalcRoutines RateBookCalcRoutine RateTables RateTable BasedOnTable Checksum Definition
NormalizedRowCount QueryStrategy RenewalEffectiveDate Status UWCompany TableCode TableDesc TableName
ArgumentSourceSets RateTableArgumentSourceSet CalcRoutineParameterSet Code Name IncludesCost Parameters
CalcRoutineParameter CoveragePattern ParamType UseWrapper WrapperClass Writable EntityName Factors
RateTableColumn ColumnLabel ColumnName ColumnScale ColumnType DefinitionForFactor DefinitionForParam
DependsOn DisplayType MatchOp MultiSelect PhysicalColumnName SortOrder ValueProvider MatchOps
RateTableMatchOp DisplayText MatchOpDefinition Params RateFactorRow DefaultRateFactorRow
CalcRoutineDefinition Description Jurisdiction Steps CalcStepDefinition InScopeParam InScopeValue
Notes Operands CalcStepDefinitionOperand ArgumentSourceSetCode ArgumentSources CalcStepDefinitionArgument
ConstantValue CovTermCode Operand OperandType OverrideSource Parameter ParameterType VariableFieldName
VariableName CalcStep LeftParenthesisGroup LogicalNot OperandOrder ReturnFactorColumns RightParenthesisGroup
RoundingScaleType StoreLocation StoreType StepType SectionComment OperatorType FunctionName
PolicyLinePatternCode State StateCode LineOfBusiness LOB ProductCode Version ExpirationDate
BookVersion TableCode TableName TableDesc RateBook RateTable Factors MatchOps Rows Row
""".split())
OPS = {"addition": "+", "subtraction": "-", "multiplication": "*", "division": "/"}


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].split(":")[-1] if isinstance(tag, str) else ""


def text(node, *names: str, default: str = "") -> str:
    wanted = {name.lower() for name in names}
    for element in node.iter():
        if local_name(element.tag).lower() in wanted and element.text and element.text.strip():
            return element.text.strip()
    return default


def ref_id(node) -> str:
    return node.get("public-id", "") if node is not None else ""


def _number(value: str | None):
    if value is None or not value.strip():
        return None
    try:
        result = float(value.strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _warn(conn, book_id, source_path, tag, message, context=None):
    conn.execute("""INSERT INTO parse_warnings(ratebook_id,file_path,tag,message,context_json)
                     VALUES(?,?,?,?,?)""",
                 (book_id, str(source_path), tag or "", message, _json(context or {})))


def _known(tag: str) -> bool:
    return (tag in KNOWN_TAGS or tag.endswith("_L10N_ARRAY") or tag.endswith("RateFactorRow")
            or bool(re.fullmatch(r"(?:dec|int|str|bit|date|bool)\d+", tag, re.I)))


def _columns(definition):
    factors, dimensions = [], []
    for element in definition.iter():
        if local_name(element.tag) != "RateTableColumn":
            continue
        ancestors = []
        parent = element.getparent()
        while parent is not None and parent is not definition:
            ancestors.append(local_name(parent.tag))
            parent = parent.getparent()
        role = "factor" if "Factors" in ancestors else "parameter"
        column = {
            "name": text(element, "ColumnName", "ColumnLabel"),
            "label": text(element, "ColumnLabel", "ColumnName"),
            "type": text(element, "ColumnType", default="String"),
            "physical": text(element, "PhysicalColumnName"),
            "sort": int(_number(text(element, "SortOrder", default="0")) or 0),
            "role": role,
            "match_op": text(element, "MatchOp"),
            "value_provider": text(element, "ValueProvider"),
        }
        if column["name"]:
            (factors if role == "factor" else dimensions).append(column)
    factors.sort(key=lambda item: item["sort"])
    dimensions.sort(key=lambda item: item["sort"])
    matchops = []
    for operation in definition.iter():
        if local_name(operation.tag) != "RateTableMatchOp":
            continue
        operation_columns = []
        for column in operation.iter():
            if local_name(column.tag) == "RateTableColumn":
                name = text(column, "ColumnName")
                if name:
                    operation_columns.append(name)
        matchops.append({"name": text(operation, "Name", "DisplayText"),
                         "kind": text(operation, "MatchOpDefinition"), "columns": operation_columns})
    return factors, dimensions, matchops


def _field_values(row, columns):
    raw = {}
    for element in row:
        name = local_name(element.tag)
        if len(element) == 0 and element.text and element.text.strip():
            raw[name] = element.text.strip()
    result = {}
    for column in columns:
        physical = column["physical"]
        if physical in raw:
            value = raw[physical]
            number = _number(value) if column["type"].lower() in {"decimal", "integer", "number", "double", "float"} else None
            result[column["name"]] = number if number is not None else value
        else:
            result[column["name"]] = None
    return result, raw


def _operand_expression(operand) -> str:
    kind = text(operand, "OperandType").lower()
    if kind == "ratetable":
        args = []
        for arg in operand.iter():
            if local_name(arg.tag) != "CalcStepDefinitionArgument":
                continue
            param = text(arg, "Parameter")
            arg_type = text(arg, "OperandType").lower()
            value = (text(arg, "InScopeParam") + "." + text(arg, "InScopeValue")).strip(".") if arg_type == "inscope" else \
                    text(arg, "ConstantValue") if arg_type == "constant" else \
                    text(arg, "VariableName") if arg_type == "localvar" else \
                    text(arg, "CovTermCode") if arg_type == "covterm" else arg_type
            args.append(f"{param}={value}")
        return f"rate[{text(operand, 'TableCode')}]({', '.join(args)})"
    if kind == "constant":
        return text(operand, "ConstantValue", default="?")
    if kind == "inscope":
        return ".".join(part for part in (text(operand, "InScopeParam"), text(operand, "InScopeValue")) if part)
    if kind == "localvar":
        return ".".join(part for part in (text(operand, "VariableName"), text(operand, "VariableFieldName")) if part)
    if kind == "covterm":
        return "covterm:" + text(operand, "CovTermCode", default="?")
    return kind or "?"


def _routine_steps(routine):
    steps = []
    step_nodes = [node for node in routine.iter() if local_name(node.tag) == "CalcStepDefinition"]
    for node in step_nodes:
        order = int(_number(text(node, "SortOrder", default="0")) or 0)
        operands = [item for item in node.iter() if local_name(item.tag) == "CalcStepDefinitionOperand"]
        operands.sort(key=lambda item: int(_number(text(item, "OperandOrder", default="0")) or 0))
        expr = ""
        tables, factors = [], []
        for operand in operands:
            table_code = text(operand, "TableCode")
            if table_code:
                tables.append(table_code)
            # Guidewire exports the returned columns as RateTableColumn nodes
            # under ReturnFactorColumns, rather than a dedicated rate-factor tag.
            return_columns = False
            for item in operand.iter():
                item_tag = local_name(item.tag)
                if item_tag == "ReturnFactorColumns":
                    return_columns = True
                elif item_tag == "RateTableColumn" and return_columns:
                    factor_name = text(item, "ColumnName")
                    if factor_name:
                        factors.append(factor_name)
                elif item is not operand and item_tag == "ReturnFactorColumns":
                    return_columns = False
            piece = _operand_expression(operand)
            operator = text(operand, "OperatorType").lower()
            if not expr or operator in {"store", ""}:
                expr = piece
            else:
                expr = f"({expr} {OPS.get(operator, operator)} {piece})"
        conditions = []
        for item in node.iter():
            tag = local_name(item.tag)
            if ("condition" in tag.lower() or tag.lower() in {"if", "when", "logicalnot"}) and item.text and item.text.strip():
                conditions.append(f"{tag}: {item.text.strip()}")
        notes = text(node, "Notes", "SectionComment")
        if notes:
            conditions.append("Notes: " + notes)
        target = text(node, "StoreLocation") or ".".join(
            part for part in (text(node, "InScopeParam"), text(node, "InScopeValue")) if part)
        steps.append({"sort_order": order, "step_type": text(node, "StepType"),
                      "name": target or f"Step {order}", "expression": expr,
                      "conditions": conditions, "tables": list(dict.fromkeys(tables)),
                      "factors": list(dict.fromkeys(factors)),
                      "raw": {"store_type": text(node, "StoreType"), "in_scope": text(node, "InScopeParam")}})
    return sorted(steps, key=lambda item: item["sort_order"])


def parse_into_database(conn, path: str | Path, content_hash: str, modified_ns: int,
                        size_bytes: int) -> dict:
    """Parse a single file, writing each completed top-level XML object promptly."""
    path = Path(path).resolve()
    source_path = str(path)
    conn.execute("DELETE FROM ratebooks WHERE source_path=?", (source_path,))
    conn.execute("DELETE FROM parse_warnings WHERE file_path=?", (source_path,))
    ratebook_id = None
    metadata = {}
    root = None
    table_refs = {}
    definition_to_tables = {}
    table_by_public_id = {}
    table_columns = {}
    table_codes = {}
    parameter_sets = {}
    routine_parameter_ids = {}
    factor_stats = {}
    row_counts = Counter()
    unknown_tags = Counter()
    structure = set()
    top_routine_ids = {}
    table_rows_written = 0

    context = etree.iterparse(str(path), events=("end",), recover=True, huge_tree=True, no_network=True,
                              resolve_entities=False, remove_comments=True)
    for _, element in context:
        tag = local_name(element.tag)
        structure.add(tag)
        if not _known(tag):
            unknown_tags[tag] += 1
        if root is None:
            root = element.getroottree().getroot()
        parent = element.getparent()
        is_top_level = parent is root

        if is_top_level and tag == "RateBook":
            values = {local_name(child.tag): (child.text or "").strip() for child in element if len(child) == 0}
            metadata = {
                "name": values.get("BookName") or values.get("BookDesc") or path.stem,
                "version": values.get("BookEdition") or root.get("version", ""),
                "line_of_business": values.get("LineOfBusiness") or values.get("LOB") or values.get("BookGroup", ""),
                "policy_line": values.get("PolicyLine") or values.get("PolicyLinePatternCode", ""),
                "state": values.get("State") or values.get("StateCode", ""),
                "jurisdiction": values.get("BookJurisdiction") or values.get("Jurisdiction", ""),
                "effective_date": values.get("EffectiveDate", "")[:10],
                "expiration_date": values.get("ExpirationDate", "")[:10],
                "status": values.get("Status", ""),
            }
            ratebook_id = conn.execute("""INSERT INTO ratebooks(
                source_path,file_name,content_hash,modified_ns,size_bytes,name,version,line_of_business,
                policy_line,state,jurisdiction,effective_date,expiration_date,status)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (source_path, path.name, content_hash, modified_ns, size_bytes,
                 metadata["name"], metadata["version"], metadata["line_of_business"],
                 metadata["policy_line"], metadata["state"], metadata["jurisdiction"],
                 metadata["effective_date"], metadata["expiration_date"], metadata["status"])).lastrowid
            tables_node = next((child for child in element if local_name(child.tag) == "RateTables"), None)
            if tables_node is not None:
                for table_ref in tables_node:
                    if local_name(table_ref.tag) == "RateTable":
                        definition = next((child for child in table_ref if local_name(child.tag) == "Definition"), None)
                        table_refs.setdefault(ref_id(definition), []).append(ref_id(table_ref))
            routines_node = next((child for child in element if local_name(child.tag) == "RateBookCalcRoutines"), None)
            if routines_node is not None:
                for routine_ref in routines_node:
                    if local_name(routine_ref.tag) == "RateBookCalcRoutine":
                        definition = next((child for child in routine_ref if local_name(child.tag) == "CalcRoutineDefinition"), None)
                        routine_parameter_ids[ref_id(definition)] = True

        elif is_top_level and tag == "CalcRoutineParameterSet":
            code = text(element, "Code", "Name")
            params = []
            for item in element.iter():
                if local_name(item.tag) == "CalcRoutineParameter":
                    param = {"code": text(item, "Code"), "type": text(item, "ParamType"),
                             "name": text(item, "Code")}
                    if param["code"]:
                        params.append(param)
                        routine_parameter_ids[ref_id(item)] = param
            if code:
                parameter_sets[ref_id(element)] = params

        elif is_top_level and tag == "RateTableDefinition" and ratebook_id is not None:
            definition_id = ref_id(element)
            factors, dimensions, matchops = _columns(element)
            code = text(element, "TableCode")
            name = text(element, "TableName", default=code)
            description = text(element, "TableDesc", "Description")
            public_ids = table_refs.get(definition_id) or [definition_id]
            for public_id in public_ids:
                cursor = conn.execute("""INSERT OR IGNORE INTO rate_tables
                    (ratebook_id,public_id,code,name,description,dimensions_json,factors_json,based_on)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (ratebook_id, public_id, code, name, description, _json({"columns": dimensions, "match_ops": matchops}),
                     _json(factors), text(element, "BasedOnTable")))
                table_row = conn.execute("SELECT id FROM rate_tables WHERE ratebook_id=? AND public_id=?",
                                         (ratebook_id, public_id)).fetchone()
                table_id = table_row[0]
                table_by_public_id[public_id] = table_id
                definition_to_tables.setdefault(definition_id, []).append(table_id)
                table_codes.setdefault(code.casefold(), []).append(table_id)
                table_columns[table_id] = {"dimensions": dimensions, "factors": factors}
                for column in dimensions + factors:
                    factor_id = conn.execute("""INSERT OR IGNORE INTO factors
                        (ratebook_id,table_id,name,data_type,role)
                        VALUES(?,?,?,?,?)""", (ratebook_id, table_id, column["name"], column["type"], column["role"])).lastrowid
                    factor_row = conn.execute("SELECT id FROM factors WHERE ratebook_id=? AND table_id=? AND name=? AND role=?",
                                              (ratebook_id, table_id, column["name"], column["role"])).fetchone()
                    factor_stats[factor_row[0]] = {"count": 0, "mean": 0.0, "m2": 0.0, "min": None, "max": None}
                    if column["role"] == "factor":
                        table_columns[table_id].setdefault("factor_ids", {})[column["name"].casefold()] = factor_row[0]
                conn.execute("UPDATE rate_tables SET complexity=? WHERE id=?",
                             (len(dimensions) * max(1, len(factors)), table_id))

        elif is_top_level and tag.endswith("RateFactorRow") and ratebook_id is not None:
            table_ref = next((child for child in element if local_name(child.tag) == "RateTable"), None)
            table_id = table_by_public_id.get(ref_id(table_ref))
            if table_id is None:
                _warn(conn, ratebook_id, source_path, "RateFactorRow", "Row references an unknown RateTable public-id",
                      {"rate_table_public_id": ref_id(table_ref), "row_public_id": ref_id(element)})
            else:
                cols = table_columns[table_id]
                dimensions, raw_dimensions = _field_values(element, cols["dimensions"])
                factor_values, raw_factors = _field_values(element, cols["factors"])
                raw = {**raw_dimensions, **raw_factors}
                row_hash = hashlib.sha256(_json({"dimensions": dimensions, "factors": factor_values}).encode()).hexdigest()
                row_index = row_counts[table_id]
                conn.execute("""INSERT INTO table_rows(table_id,row_index,dimensions_json,factor_values_json,raw_json,row_hash)
                    VALUES(?,?,?,?,?,?)""", (table_id, row_index, _json(dimensions), _json(factor_values), _json(raw), row_hash))
                row_counts[table_id] += 1
                table_rows_written += 1
                for name, value in factor_values.items():
                    fid = cols.get("factor_ids", {}).get(name.casefold())
                    number = _number(str(value)) if value is not None else None
                    if fid is None or number is None:
                        continue
                    stats = factor_stats[fid]
                    stats["count"] += 1
                    delta = number - stats["mean"]
                    stats["mean"] += delta / stats["count"]
                    stats["m2"] += delta * (number - stats["mean"])
                    stats["min"] = number if stats["min"] is None else min(stats["min"], number)
                    stats["max"] = number if stats["max"] is None else max(stats["max"], number)

        elif is_top_level and tag == "CalcRoutineDefinition" and ratebook_id is not None:
            code = text(element, "Code")
            name = text(element, "Name", default=code)
            steps = _routine_steps(element)
            if code or name:
                parameter_ref = next((child for child in element if local_name(child.tag) == "ParameterSet"), None)
                inputs = parameter_sets.get(ref_id(parameter_ref), [])
                outputs = list(dict.fromkeys(
                    ".".join(part for part in (step["raw"].get("in_scope", ""), step["name"]) if part)
                    for step in steps if step["name"]))
                routine_id = conn.execute("""INSERT INTO routines(ratebook_id,public_id,code,name,description,inputs_json,outputs_json)
                    VALUES(?,?,?,?,?,?,?)""", (ratebook_id, ref_id(element), code, name,
                    text(element, "Description"), _json(inputs), _json(outputs))).lastrowid
                top_routine_ids[code.casefold()] = routine_id
                routine_params = {}
                for param in inputs:
                    if not param.get("code"):
                        continue
                    conn.execute("INSERT OR IGNORE INTO factors(ratebook_id,routine_id,name,data_type,role) VALUES(?,?,?,?,?)",
                                 (ratebook_id, routine_id, param["code"], param.get("type", ""), "parameter"))
                    row = conn.execute("SELECT id FROM factors WHERE ratebook_id=? AND routine_id=? AND name=? AND role='parameter'",
                                       (ratebook_id, routine_id, param["code"])).fetchone()
                    routine_params[param["code"].casefold()] = row[0]
                for step in steps:
                    step_id = conn.execute("""INSERT INTO routine_steps
                        (routine_id,sort_order,step_type,name,expression,conditions_json,tables_json,factors_json,raw_json)
                        VALUES(?,?,?,?,?,?,?,?,?)""", (routine_id, step["sort_order"], step["step_type"], step["name"],
                        step["expression"], _json(step["conditions"]), _json(step["tables"]),
                        _json(step["factors"]), _json(step["raw"]))).lastrowid
                    for table_code in step["tables"]:
                        table_id = next(iter(table_codes.get(table_code.casefold(), [])), None)
                        conn.execute('''INSERT INTO "references"(ratebook_id,routine_id,step_id,table_id,reference_type,target_name,details_json)
                            VALUES(?,?,?,?,?,?,?)''', (ratebook_id, routine_id, step_id, table_id,
                            "routine_table" if table_id else "unresolved_table", table_code,
                            _json({"step": step["sort_order"]})))
                        if table_id is None:
                            _warn(conn, ratebook_id, source_path, "TableCode", "Routine references a table code not found in this ratebook",
                                  {"routine": code, "table_code": table_code})
                    for factor_name in step["factors"]:
                        factor_id = routine_params.get(factor_name.casefold())
                        if factor_id is None:
                            for table_id in table_codes.values():
                                for candidate_table in table_id:
                                    factor_row = conn.execute("SELECT id FROM factors WHERE table_id=? AND lower(name)=lower(?) AND role='factor'",
                                                              (candidate_table, factor_name)).fetchone()
                                    if factor_row:
                                        factor_id = factor_row[0]
                                        break
                                if factor_id:
                                    break
                        conn.execute('''INSERT INTO "references"(ratebook_id,routine_id,step_id,factor_id,reference_type,target_name,details_json)
                            VALUES(?,?,?,?,?,?,?)''', (ratebook_id, routine_id, step_id, factor_id,
                            "routine_factor" if factor_id else "unresolved_factor", factor_name,
                            _json({"step": step["sort_order"]})))

        if is_top_level and element is not root:
            element.clear()
            while element.getprevious() is not None:
                del element.getparent()[0]

    for table_id, count in row_counts.items():
        conn.execute("UPDATE rate_tables SET row_count=? WHERE id=?", (count, table_id))
    for factor_id, stats in factor_stats.items():
        count = stats["count"]
        stddev = math.sqrt(stats["m2"] / count) if count else None
        conn.execute("UPDATE factors SET min_value=?,max_value=?,mean_value=?,stddev=?,value_count=? WHERE id=?",
                     (stats["min"], stats["max"], stats["mean"] if count else None, stddev, count, factor_id))
    if ratebook_id is None:
        _warn(conn, None, source_path, "RateBook", "No RateBook element was found", {"tags": sorted(structure)[:200]})
    for tag, count in sorted(unknown_tags.items()):
        _warn(conn, ratebook_id, source_path, tag, f"Unrecognized XML tag '{tag}' ({count} occurrence(s))",
              {"count": count})
    errors = [str(entry) for entry in context.error_log]
    for error in errors:
        _warn(conn, ratebook_id, source_path, "xml_parser", error, {"line": error.line, "column": error.column})
    print(f"[ratebook-dashboard] {path.name} tag structure: " + " > ".join(sorted(structure)))
    return {"ratebook_id": ratebook_id, "tables": len(definition_to_tables),
            "routines": len(top_routine_ids), "rows": table_rows_written,
            "warnings": len(unknown_tags) + len(errors)}


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def scan_folder(conn, folder: str | Path, progress=None, max_file_bytes: int = MAX_FILE_BYTES) -> dict:
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Ratebook folder does not exist: {root}")
    paths = sorted(path for path in root.rglob("*.xml") if path.is_file() and not path.is_symlink())
    seen = {str(path.resolve()) for path in paths}
    known = {row["source_path"]: dict(row) for row in conn.execute(
        "SELECT source_path,content_hash,modified_ns,size_bytes FROM ratebooks").fetchall()}
    report = {"found": len(paths), "added": 0, "updated": 0, "unchanged": 0,
              "deleted": 0, "skipped": 0, "errors": []}
    for index, path in enumerate(paths, 1):
        source = str(path.resolve())
        try:
            stat = path.stat()
            if stat.st_size > max_file_bytes:
                report["skipped"] += 1
                conn.execute("INSERT INTO parse_warnings(ratebook_id,file_path,tag,message,context_json) VALUES(NULL,?,?,?,?)",
                             (source, "file_size", "File exceeds configured size limit",
                              _json({"size_bytes": stat.st_size, "limit": max_file_bytes})))
                continue
            digest = _hash_file(path)
            prior = known.get(source)
            if prior and prior["content_hash"] == digest:
                report["unchanged"] += 1
            else:
                with conn:
                    parse_into_database(conn, path, digest, stat.st_mtime_ns, stat.st_size)
                report["updated" if prior else "added"] += 1
        except Exception as exc:
            report["errors"].append(f"{path.name}: {type(exc).__name__}: {exc}")
            with conn:
                existing = conn.execute("SELECT id FROM ratebooks WHERE source_path=?", (source,)).fetchone()
                _warn(conn, existing[0] if existing else None, source, "parse_error",
                      f"{type(exc).__name__}: {exc}", {"file": path.name})
        if progress:
            progress(index, len(paths), path.name)
    removed = set(known) - seen
    if removed:
        with conn:
            conn.executemany("DELETE FROM ratebooks WHERE source_path=?", [(item,) for item in removed])
            conn.executemany("DELETE FROM parse_warnings WHERE file_path=?", [(item,) for item in removed])
        report["deleted"] = len(removed)
    return report
