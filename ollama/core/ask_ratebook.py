#!/usr/bin/env python3
"""
ask_ratebook.py
===============
Ask questions about the Guidewire PolicyCenter ratebooks (PA CW ratebook
export XML files) that live in the `ratebooks/` folder of your codebase.

Uses LangGraph for question routing and a local Ollama server for explanations.

How it works
------------
1. Every *.xml in the ratebooks folder is parsed into: rate books (editions),
   rate tables (columns, match operations, rows) and calc routines (steps).
2. Exact answers (lookups, edition comparison, routine formulas) are computed
   in plain Python - the LLM never has to do table matching.
3. For free-text questions, the most relevant tables/routines are retrieved and
   sent to the Ollama model as context, and the model explains the answer.

Folder layout (example)
-----------------------
    your-codebase/
        ratebooks/
            PA_CW_Ratebook_-_1.xml
            PA_CW_Ratebook_-_2.xml
        ask_ratebook.py          <- this file (or anywhere; see RATEBOOKS_DIR)

Environment variables (all optional)
------------------------------------
    RATEBOOKS_DIR   folder holding the XML files (default: ./data/ratebooks)
    OLLAMA_HOST     default http://localhost:11434
    OLLAMA_MODEL    optional model override
    OLLAMA_NUM_CTX  default 8192

CLI
---
    python -m core.ask_ratebook               # continuous chat (default)
    python -m core.ask_ratebook ask "What is the base rate for Collision?"
    python -m core.ask_ratebook chat
    python -m core.ask_ratebook books
    python -m core.ask_ratebook tables [--edition 2]
    python -m core.ask_ratebook table DriverAgeFactor
    python -m core.ask_ratebook routine Collision_PC_RR
    python -m core.ask_ratebook lookup DriverAgeFactor DriverAge=22
    python -m core.ask_ratebook lookup CollisionDriverVehicleFactor DriverAge=22 VehicleAge=5 Deductible=250
    python -m core.ask_ratebook compare            # latest two editions
    python -m core.ask_ratebook compare 1 2
    python -m core.ask_ratebook context "question"  # shows what would be sent to the LLM

Use from your agent
-------------------
    from core.ask_ratebook import ask_ratebook, RATEBOOK_TOOLS, handle_ratebook_tool_call
    answer = ask_ratebook("Which tables changed between edition 1 and 2?")
"""
from __future__ import annotations

import argparse
import hashlib
import threading
import time
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from core.ratebook_excel import workbook_routine_search, workbook_routine_answer

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
from project_paths import PROJECT_ROOT, RATING_DIR, RATEBOOKS_DIR

HERE = PROJECT_ROOT
from rag.config import load_config
_RAG_CONFIG = load_config()
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", _RAG_CONFIG.general_model)
DEFAULT_HOST = os.environ.get("OLLAMA_HOST", _RAG_CONFIG.ollama_base_url)
DEFAULT_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))
MAX_CONTEXT_CHARS = int(os.environ.get("RATEBOOK_MAX_CONTEXT_CHARS", "12000"))
MAX_ROWS_PER_TABLE = 40


class RatebookError(Exception):
    """Raised for user-facing problems (missing folder, unknown table, Ollama down...)."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class Column:
    name: str
    ctype: str          # Decimal | Integer | String | Boolean | Date ...
    physical: str       # dec1 / int1 / str1 / bit1 ...
    sort: int = 0


@dataclass
class MatchOp:
    name: str
    kind: str           # exact | range | lte | gte
    columns: list[Column]


@dataclass
class Table:
    pid: str
    code: str
    name: str
    factors: list[Column]
    matchops: list[MatchOp]
    rows: list[dict[str, Any]] = field(default_factory=list)
    based_on: Optional[str] = None

    @property
    def param_names(self) -> list[str]:
        return [m.name for m in self.matchops]


@dataclass
class Routine:
    code: str
    name: str
    lines: list[str]
    tables: set[str]
    source_xml: str = ""
    public_id: str = ""
    parameter_set: str = ""
    parameters: dict[str, str] = field(default_factory=dict)
    includes_cost: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@dataclass
class RateBook:
    code: str
    name: str
    edition: int
    effective: str
    status: str
    source_file: str
    tables: dict[str, Table] = field(default_factory=dict)
    routines: dict[str, Routine] = field(default_factory=dict)

    @property
    def book_id(self):
        return hashlib.sha256(f'{self.code}\0{self.edition}'.encode()).hexdigest()[:24]

    @property
    def label(self) -> str:
        return f"Edition {self.edition} | {self.status or 'unknown status'}"


# --------------------------------------------------------------------------- #
# XML helpers
# --------------------------------------------------------------------------- #
def _strip_ns(root: ET.Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def _txt(el: Optional[ET.Element], tag: str) -> str:
    if el is None:
        return ""
    c = el.find(tag)
    return (c.text or "").strip() if c is not None and c.text else ""


def _ref(el: Optional[ET.Element], tag: str) -> Optional[str]:
    if el is None:
        return None
    c = el.find(tag)
    return c.get("public-id") if c is not None else None


def _to_int(s: str, default: int = 0) -> int:
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def _col(el: ET.Element) -> Column:
    return Column(
        name=_txt(el, "ColumnName"),
        ctype=_txt(el, "ColumnType") or "String",
        physical=_txt(el, "PhysicalColumnName"),
        sort=_to_int(_txt(el, "SortOrder")),
    )


def _kind(def_id: str) -> str:
    d = (def_id or "").lower()
    if "range" in d:
        return "range"
    if "lessorequal" in d:
        return "lte"
    if "greaterorequal" in d:
        return "gte"
    return "exact"


def _decode(text: Optional[str], ctype: str) -> Any:
    if text is None:
        return None
    t = text.strip()
    if t == "":
        return None
    try:
        if ctype == "Decimal":
            return Decimal(t)
        if ctype == "Integer":
            return int(Decimal(t))
        if ctype == "Boolean":
            return t.lower() in ("true", "1", "t", "y", "yes")
    except (InvalidOperation, ValueError):
        return t
    return t


def fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v.normalize(), "f")
        return s
    return str(v)


# --------------------------------------------------------------------------- #
# Calc routine rendering
# --------------------------------------------------------------------------- #
_OPS = {"multiplication": "*", "addition": "+", "subtraction": "-", "division": "/"}


def _render_operand(o: ET.Element) -> str:
    otype = _txt(o, "OperandType")
    if otype in {"ratetable", "ratefunc"}:
        args = []
        for a in o.findall("ArgumentSources/CalcStepDefinitionArgument"):
            param = _txt(a, "Parameter")
            at = _txt(a, "OperandType")
            if at in {"inscope", "constant", "localvar"}:
                src = _render_operand(a)
            elif at == "covterm":
                src = f"covterm:{_txt(a, 'CovTermCode')}"
            else:
                src = at or "?"
            args.append(f"{param}={src}")
        if otype == "ratefunc":
            name = _txt(o, "FunctionName") or "unresolved"
            return f"ratefunc[{name}]({', '.join(args)})"
        return f"rate[{_txt(o, 'TableCode')}]({', '.join(args)})"
    if otype == "localvar":
        v = _txt(o, "VariableName")
        f = _txt(o, "VariableFieldName")
        return (f"{v}.{f}" if f else v) if v else "?"
    if otype == "constant":
        return _txt(o, "ConstantValue") or "?"
    if otype == "inscope":
        param, value = _txt(o, "InScopeParam"), _txt(o, "InScopeValue")
        return (f"{param}.{value}" if value else param) if param else "?"
    if otype == "rounding":
        return f"ROUND_{(_txt(o, 'OperatorType') or 'halfup').upper()}(scale={_txt(o, 'RoundingScaleType') or '0'})"
    return otype or "?"


def _render_routine(rt: ET.Element) -> tuple[list[str], set[str]]:
    steps = sorted(rt.findall("Steps/CalcStepDefinition"), key=lambda s: _to_int(_txt(s, "SortOrder")))
    lines: list[str] = []
    tables: set[str] = set()
    target: Optional[str] = None
    expr: Optional[str] = None

    def flush() -> None:
        nonlocal target, expr
        if target is not None and expr is not None and not (target == "(unnamed)" and expr == "?"):
            lines.append(f"{target} = {expr}")
        target, expr = None, None

    for s in steps:
        stype = _txt(s, "StepType")
        operands = sorted(s.findall("Operands/CalcStepDefinitionOperand"), key=lambda o: _to_int(_txt(o, "OperandOrder")))
        for o in operands:
            if _txt(o, "OperandType") == "ratetable" and _txt(o, "TableCode"):
                tables.add(_txt(o, "TableCode"))
        if stype == "assignment":
            flush()
            store = _txt(s, "StoreLocation")
            if store:
                target = f"var {store}"
            elif _txt(s, "InScopeParam"):
                target = f"{_txt(s, 'InScopeParam')}.{_txt(s, 'InScopeValue')}"
            else:
                target = "(unnamed)"
            expr = None
        for o in operands:
            opr = _txt(o, "OperatorType")
            if _txt(o, "OperandType") == "rounding":
                expr = f"{_render_operand(o)}({expr})" if expr else _render_operand(o)
            elif opr in ("", "store"):
                expr = _render_operand(o)
            else:
                sym = _OPS.get(opr, opr)
                expr = f"({expr} {sym} {_render_operand(o)})" if expr else f"{sym} {_render_operand(o)}"
    flush()
    return lines, tables


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def parse_ratebook_file(path: Path) -> RateBook:
    root = ET.parse(path).getroot()
    _strip_ns(root)
    rb = root.find("RateBook")
    if rb is None:
        raise RatebookError(f"{path.name}: no <RateBook> element found (is this a ratebook export?)")

    book = RateBook(
        code=_txt(rb, "BookCode") or path.stem,
        name=_txt(rb, "BookName") or _txt(rb, "BookDesc") or path.stem,
        edition=_to_int(_txt(rb, "BookEdition"), 1),
        effective=_txt(rb, "EffectiveDate")[:10],
        status=_txt(rb, "Status"),
        source_file=path.name,
    )

    # table definitions
    defs: dict[str, tuple[str, str, list[Column], list[MatchOp]]] = {}
    for d in root.findall("RateTableDefinition"):
        factors = sorted((_col(c) for c in d.findall("Factors/RateTableColumn")), key=lambda c: c.sort)
        ops: list[MatchOp] = []
        for m in d.findall("MatchOps/RateTableMatchOp"):
            cols = sorted((_col(c) for c in m.findall("Params/RateTableColumn")), key=lambda c: c.sort)
            ops.append(MatchOp(_txt(m, "Name"), _kind(_ref(m, "MatchOpDefinition") or ""), cols))
        ops.sort(key=lambda m: min((c.sort for c in m.columns), default=0))
        defs[d.get("public-id", "")] = (_txt(d, "TableCode"), _txt(d, "TableName") or _txt(d, "TableCode"), factors, ops)

    # tables in this book
    by_pid: dict[str, Table] = {}
    for rt in rb.findall("RateTables/RateTable"):
        did = _ref(rt, "Definition") or ""
        if did not in defs:
            continue
        code, name, factors, ops = defs[did]
        t = Table(pid=rt.get("public-id", ""), code=code, name=name, factors=factors, matchops=ops,
                  based_on=_ref(rt, "BasedOnTable"))
        by_pid[t.pid] = t
        book.tables[code] = t

    # rows
    for el in root:
        if not (isinstance(el.tag, str) and el.tag.endswith("RateFactorRow")):
            continue
        t = by_pid.get(_ref(el, "RateTable") or "")
        if t is None:
            continue
        cols = list(t.factors) + [c for m in t.matchops for c in m.columns]
        row: dict[str, Any] = {}
        for c in cols:
            child = el.find(c.physical)
            row[c.name] = _decode(child.text if child is not None else None, c.ctype)
        t.rows.append(row)

    # Calc routine parameter definitions are separate from expression operands.
    parameter_sets = {item.get("public-id"): item for item in root.findall("CalcRoutineParameterSet")}
    for r in root.findall("CalcRoutineDefinition"):
        lines, tables = _render_routine(r)
        code = _txt(r, "Code")
        parameter_set = parameter_sets.get(_ref(r, "ParameterSet"))
        parameters = {} if parameter_set is None else {
            _txt(p, "Code"): _txt(p, "ParamType")
            for p in parameter_set.findall("Parameters/CalcRoutineParameter") if _txt(p, "Code")
        }
        book.routines[code] = Routine(code=code, name=_txt(r, "Name") or code, lines=lines,
            tables=tables, source_xml=ET.tostring(r, encoding="unicode").strip(),
            public_id=r.get("public-id", ""), parameter_set=_txt(parameter_set, "Code") if parameter_set is not None else "",
            parameters=parameters, includes_cost=parameter_set is not None and _txt(parameter_set, "IncludesCost") == "true")

    return book


class RatebookStore:
    """All ratebooks found in one folder."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.books: list[RateBook] = []
        self.errors: list[str] = []
        for p in sorted(directory.glob("*.xml")):
            try:
                self.books.append(parse_ratebook_file(p))
            except (ET.ParseError, RatebookError) as e:
                self.errors.append(f"{p.name}: {e}")
        if not self.books:
            raise RatebookError(f"No usable ratebook XML files in {directory}. {' '.join(self.errors)}")
        self.books.sort(key=lambda b: (b.code, b.edition))
        self._mtimes = {p: p.stat().st_mtime for p in directory.glob("*.xml")}

    # ---- selection -------------------------------------------------------
    def is_stale(self) -> bool:
        cur = {p: p.stat().st_mtime for p in self.directory.glob("*.xml")}
        return cur != self._mtimes

    def editions(self) -> list[int]:
        return sorted({b.edition for b in self.books})

    def default_book(self) -> RateBook:
        """The Active edition with the highest number, else the highest edition."""
        active = [b for b in self.books if b.status.lower() == "active"]
        pool = active or self.books
        return max(pool, key=lambda b: b.edition)

    def get_book(self, edition: Optional[int] = None, book_id: Optional[str] = None) -> RateBook:
        if book_id is not None:
            matches = [b for b in self.books if b.book_id == book_id]
        elif edition is None:
            return self.default_book()
        else:
            matches = [b for b in self.books if b.edition == edition]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise RatebookError('Edition is ambiguous across book families; select a book ID.')
        raise RatebookError(f"Edition {edition} not found. Available editions: {self.editions()}")

    def resolve_table(self, code: str, edition: Optional[int] = None) -> tuple[Table, RateBook, bool]:
        """Find a table by code (case-insensitive). If the requested edition has no rows
        for it, fall back to the nearest earlier edition that has rows (cascaded lookup)."""
        book = self.get_book(edition)
        t = _find_ci(book.tables, code)
        if t is None:
            names = ", ".join(sorted(book.tables))
            raise RatebookError(f"Table '{code}' not found in edition {book.edition}. Tables: {names}")
        if t.rows:
            return t, book, False
        for earlier in sorted((b for b in self.books if b.code == book.code and b.edition < book.edition), key=lambda b: -b.edition):
            et = _find_ci(earlier.tables, t.code)
            if et is not None and et.rows:
                return et, earlier, True
        return t, book, False


def _find_ci(d: dict[str, Any], key: str) -> Any:
    k = re.sub(r"[^a-z0-9]", "", key.lower())
    for name, v in d.items():
        if re.sub(r"[^a-z0-9]", "", name.lower()) == k:
            return v
    return None


# --------------------------------------------------------------------------- #
# Row rendering and lookup
# --------------------------------------------------------------------------- #
def row_text(t: Table, row: dict[str, Any]) -> str:
    parts = []
    for op in t.matchops:
        vals = [row.get(c.name) for c in op.columns]
        if all(v is None for v in vals):
            continue
        if op.kind == "range" and len(vals) >= 2:
            lo, hi = vals[0], vals[1]
            if lo is not None and hi is not None:
                s = f"{fmt(lo)}-{fmt(hi)}"
            elif lo is not None:
                s = f"{fmt(lo)}+"
            else:
                s = f"<={fmt(hi)}"
        elif op.kind == "lte":
            s = f"<={fmt(vals[0])}"
        elif op.kind == "gte":
            s = f">={fmt(vals[0])}"
        else:
            s = fmt(vals[0])
        parts.append(f"{op.name}={s}")
    cond = ", ".join(parts) or "(default - applies when nothing else matches)"
    facs = ", ".join(f"{c.name}={fmt(row.get(c.name))}" for c in t.factors if row.get(c.name) is not None)
    return f"{cond} -> {facs}"


def _num(v: Any) -> Optional[Decimal]:
    if isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None


def _norm_arg(args: dict[str, Any]) -> dict[str, Any]:
    return {re.sub(r"[^a-z0-9]", "", k.lower()): v for k, v in args.items()}


def _eq(row_v: Any, arg: Any) -> bool:
    if isinstance(row_v, bool):
        return str(arg).strip().lower() in (("true", "1", "yes", "y") if row_v else ("false", "0", "no", "n"))
    a, b = _num(row_v), _num(arg)
    if a is not None and b is not None:
        return a == b
    return str(row_v).strip().lower() == str(arg).strip().lower()


def _op_match(op: MatchOp, row: dict[str, Any], args: dict[str, Any]) -> tuple[bool, bool, Decimal]:
    """Returns (matches, constrained, closeness). Smaller closeness = tighter match."""
    vals = [row.get(c.name) for c in op.columns]
    if all(v is None for v in vals):
        return True, False, Decimal(0)
    key = re.sub(r"[^a-z0-9]", "", op.name.lower())
    if key not in args:
        return False, True, Decimal(0)
    arg = args[key]
    if op.kind == "exact":
        return _eq(vals[0], arg), True, Decimal(0)
    a = _num(arg)
    if a is None:
        return False, True, Decimal(0)
    big = Decimal(10) ** 9
    if op.kind == "range" and len(vals) >= 2:
        lo, hi = _num(vals[0]), _num(vals[1])
        ok = (lo is None or a >= lo) and (hi is None or a <= hi)
        width = (hi - lo) if (lo is not None and hi is not None) else big
        return ok, True, width
    v = _num(vals[0])
    if v is None:
        return False, True, Decimal(0)
    if op.kind == "lte":
        return a <= v, True, v - a
    if op.kind == "gte":
        return a >= v, True, a - v
    return False, True, Decimal(0)


def lookup(store: RatebookStore, table: str, args: dict[str, Any], edition: Optional[int] = None) -> dict[str, Any]:
    """Deterministic rate-table lookup. Rows with an empty parameter act as wildcards;
    the most specific matching row wins; a row with all parameters empty is the default."""
    t, book, fell_back = store.resolve_table(table, edition)
    nargs = _norm_arg(args)
    known = {re.sub(r"[^a-z0-9]", "", n.lower()): n for n in t.param_names}
    unknown = [k for k in args if re.sub(r"[^a-z0-9]", "", k.lower()) not in known]
    missing = [n for k, n in known.items() if k not in nargs]

    candidates = []
    for row in t.rows:
        total_ok, constrained, closeness = True, 0, Decimal(0)
        for op in t.matchops:
            ok, con, close = _op_match(op, row, nargs)
            if not ok:
                total_ok = False
                break
            constrained += 1 if con else 0
            closeness += close
        if total_ok:
            candidates.append((-constrained, closeness, row))
    candidates.sort(key=lambda c: (c[0], c[1]))

    result = {
        "table": t.code,
        "edition": book.edition,
        "status": book.status,
        "requested_edition": edition if edition is not None else store.default_book().edition,
        "used_earlier_edition_because_no_rows": fell_back,
        "inputs": {k: v for k, v in args.items()},
        "unknown_inputs": unknown,
        "inputs_not_supplied": missing,
        "match": None,
        "match_text": None,
        "other_candidates": [],
    }
    if candidates:
        best = candidates[0][2]
        result["match"] = {c.name: fmt(best.get(c.name)) for c in t.factors}
        result["match_text"] = row_text(t, best)
        result["other_candidates"] = [row_text(t, c[2]) for c in candidates[1:4]]
    return result


# --------------------------------------------------------------------------- #
# Edition comparison
# --------------------------------------------------------------------------- #
def _row_key(t: Table, row: dict[str, Any]) -> tuple:
    return tuple(fmt(row.get(c.name)) for m in t.matchops for c in m.columns)


def compare_books(a: RateBook, b: RateBook) -> str:
    out = [f"Comparing Edition {a.edition} ({a.status}, effective {a.effective}) -> "
           f"Edition {b.edition} ({b.status}, effective {b.effective})"]
    added_t = sorted(set(b.tables) - set(a.tables))
    removed_t = sorted(set(a.tables) - set(b.tables))
    if added_t:
        out.append("New tables in edition %d: %s" % (b.edition, ", ".join(f"{c} ({len(b.tables[c].rows)} rows)" for c in added_t)))
    if removed_t:
        out.append("Tables only in edition %d: %s" % (a.edition, ", ".join(removed_t)))

    inherited, same, changed_lines = [], [], []
    for code in sorted(set(a.tables) & set(b.tables)):
        ta, tb = a.tables[code], b.tables[code]
        if ta.rows and not tb.rows:
            inherited.append(code)
            continue
        if not ta.rows and not tb.rows:
            continue
        ka = {_row_key(ta, r): r for r in ta.rows}
        kb = {_row_key(tb, r): r for r in tb.rows}
        add = [k for k in kb if k not in ka]
        rem = [k for k in ka if k not in kb]
        chg = []
        for k in ka:
            if k in kb:
                fa = {c.name: fmt(ka[k].get(c.name)) for c in ta.factors}
                fb = {c.name: fmt(kb[k].get(c.name)) for c in tb.factors}
                if fa != fb:
                    chg.append((k, fa, fb))
        if not (add or rem or chg):
            same.append(code)
            continue
        changed_lines.append(f"Table {code}: {len(rem)} row(s) removed, {len(add)} added, {len(chg)} factor change(s)")
        for k in rem[:8]:
            changed_lines.append(f"    removed: {row_text(ta, ka[k])}")
        for k in add[:8]:
            changed_lines.append(f"    added:   {row_text(tb, kb[k])}")
        for k, fa, fb in chg[:8]:
            deltas = ", ".join(f"{n} {fa[n]} -> {fb.get(n, '')}" for n in fa if fa[n] != fb.get(n))
            changed_lines.append(f"    changed: {row_text(ta, ka[k]).split(' -> ')[0]}: {deltas}")
    if changed_lines:
        out.append("Row-level changes:")
        out.extend(changed_lines)
    if same:
        out.append("Identical tables: " + ", ".join(same))
    if inherited:
        out.append(f"Tables with rows in edition {a.edition} but no rows exported in edition {b.edition} "
                   f"(edition {b.edition} appears to reuse/inherit them): " + ", ".join(inherited))

    # routines
    ra, rb_ = a.routines, b.routines
    new_r = sorted(set(rb_) - set(ra))
    gone_r = sorted(set(ra) - set(rb_))
    diff_r = sorted(c for c in set(ra) & set(rb_) if ra[c].text != rb_[c].text)
    if new_r:
        out.append("New calc routines: " + ", ".join(new_r))
    if gone_r:
        out.append("Removed calc routines: " + ", ".join(gone_r))
    if diff_r:
        out.append("Calc routines with changed steps: " + ", ".join(diff_r))
    if not (new_r or gone_r or diff_r):
        out.append("Calc routines: no differences.")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Text views (also used as LLM context)
# --------------------------------------------------------------------------- #
def table_view(store: RatebookStore, code: str, edition: Optional[int] = None, max_rows: int = 200) -> str:
    t, book, fell_back = store.resolve_table(code, edition)
    head = f"[{book.label}] Table {t.code}"
    if fell_back:
        head += f"  (requested edition has no rows; showing edition {book.edition})"
    ops = "; ".join(f"{m.name} [{m.kind}] on {', '.join(c.name for c in m.columns)}" for m in t.matchops) or "none"
    lines = [head,
             f"  lookup parameters: {ops}",
             f"  factor columns: {', '.join(c.name for c in t.factors)}",
             f"  rows: {len(t.rows)}"]
    for r in t.rows[:max_rows]:
        lines.append("  - " + row_text(t, r))
    if len(t.rows) > max_rows:
        lines.append(f"  ... {len(t.rows) - max_rows} more rows")
    return "\n".join(lines)


def routine_view(store: RatebookStore, code: str, edition: Optional[int] = None) -> str:
    book = store.get_book(edition)
    r = _find_ci(book.routines, code)
    if r is None:
        matches = [r for r in book.routines.values() if _find_ci({r.name: r}, code)]
        if len(matches) == 1:
            r = matches[0]
    if r is None:
        raise RatebookError(f"Routine '{code}' not found in edition {book.edition}. Routines: {', '.join(sorted(book.routines))}")
    return f"[{book.label}] Calc routine {r.code} - {r.name}\n  rate tables used: {', '.join(sorted(r.tables)) or 'none'}\n" + \
        "\n".join("  " + ln for ln in r.lines) + "\n\nRoutine XML definition:\n" + r.source_xml


def routine_search(store: RatebookStore, question: str) -> list[dict[str, Any]]:
    """Resolve routine codes/names in a query without asking the model to rewrite code."""
    normalize = lambda text: re.sub(r"[^a-z0-9]", "", text.lower())
    query = normalize(question)
    editions = [int(n) for n in re.findall(r"\b(?:edition|ed|version|v)\.?\s*#?\s*(\d+)", question.lower())]
    books = [store.get_book(e) for e in sorted(set(editions))] if editions else [store.default_book()]
    results = []
    for book in books:
        exact, mentioned = [], []
        for routine in book.routines.values():
            names = {normalize(routine.code), normalize(routine.name)} - {""}
            if query in names:
                exact.append(routine)
            elif any(re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", question.lower())
                     or (len(normalize(name)) >= 4 and normalize(name) in query)
                     for name in (routine.code.lower(), routine.name.lower())):
                mentioned.append(routine)
        for routine in exact or mentioned:
            results.append({'code': routine.code, 'name': routine.name, 'edition': book.edition,
                            'status': book.status, 'file': book.source_file,
                            'steps': routine.text, 'xml': routine.source_xml})
    return results


def routine_search_answer(results: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[Edition {r['edition']} | {r['status']}] {r['code']} - {r['name']}\n"
        f"Source: {r['file']}\n\nCalculation steps (rendered from XML):\n{r['steps']}\n\n"
        f"Routine XML definition:\n{r['xml']}" for r in results)


def rating_source_search(store: RatebookStore, question: str) -> list[dict[str, Any]]:
    """Return actual Gosu files containing a requested routine identifier."""
    routines = routine_search(store, question)
    codes = {r['code'] for r in routines}
    # Also find routines that are only present in another edition or in source.
    codes.update(re.findall(r"\b[A-Za-z0-9_]+_RR\b", question, re.IGNORECASE))
    directory = Path(os.environ.get('RATING_DIR', str(RATING_DIR)))
    results = []
    if not directory.is_dir():
        return results
    for path in sorted(directory.rglob('*')):
        if not path.is_file() or path.suffix.lower() not in {'.gs', '.gsx'}:
            continue
        source = path.read_text(encoding='utf-8')
        lines = source.splitlines()
        matched = [i for i, line in enumerate(lines, 1)
                   if any(re.search(r'(?<![A-Za-z0-9_])' + re.escape(code) + r'(?![A-Za-z0-9_])',
                                    line, re.IGNORECASE) for code in codes)]
        if matched:
            results.append({'file': str(path.relative_to(directory.parent)),
                            'lines': matched, 'code': source})
    return results


def rating_source_answer(results: list[dict[str, Any]]) -> str:
    return ('Matching Gosu source files (a reference to a routine name may be a mapping, '
            'rather than its implementation):\n\n' + '\n\n'.join(
                f"File: {r['file']} (matching lines: {', '.join(map(str, r['lines']))})\n{r['code']}"
                for r in results))


def books_view(store: RatebookStore) -> str:
    out = []
    for b in store.books:
        out.append(f"{b.name} ({b.code}) - Edition {b.edition}, status {b.status or 'n/a'}, effective {b.effective}, "
                   f"{len(b.tables)} tables, {sum(len(t.rows) for t in b.tables.values())} rows, "
                   f"{len(b.routines)} calc routines, file {b.source_file}")
    return "\n".join(out)


def tables_view(store: RatebookStore, edition: Optional[int] = None) -> str:
    b = store.get_book(edition)
    out = [f"[{b.label}] {len(b.tables)} tables"]
    for t in sorted(b.tables.values(), key=lambda x: x.code.lower()):
        out.append(f"  {t.code}: {len(t.rows)} rows | params: {', '.join(t.param_names) or '-'} | factors: {', '.join(c.name for c in t.factors)}")
    out.append(f"Calc routines: {', '.join(sorted(b.routines))}")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Retrieval for the LLM
# --------------------------------------------------------------------------- #
_STOP = set("""a an and are as at be by can do does for from has have how i in is it its me my of on or our
should show tell that the their there these this to us use used using was we what when where which who why will
with you your please give list get find about rate rates ratebook ratebooks factor factors value values table tables""".split())


def _split_name(s: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if w]


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def _tokens(text: str) -> list[str]:
    return [_stem(w) for w in _split_name(text) if w not in _STOP]


def _table_score(t: Table, qtok: set[str]) -> int:
    score = 0
    name_tok = {_stem(w) for w in _split_name(t.code) + _split_name(t.name)}
    col_tok = {_stem(w) for c in t.factors for w in _split_name(c.name)}
    col_tok |= {_stem(w) for m in t.matchops for w in _split_name(m.name)}
    score += 4 * len(qtok & name_tok)
    score += 2 * len(qtok & col_tok)
    vals: set[str] = set()
    for r in t.rows:
        for m in t.matchops:
            if m.kind == "exact":
                v = r.get(m.columns[0].name) if m.columns else None
                if isinstance(v, str):
                    vals |= {_stem(w) for w in _split_name(v)}
    score += 3 * len(qtok & vals)
    return score


def _routine_score(r: Routine, qtok: set[str]) -> int:
    name_tok = {_stem(w) for w in _split_name(r.code) + _split_name(r.name)}
    tbl_tok = {_stem(w) for c in r.tables for w in _split_name(c)}
    return 4 * len(qtok & name_tok) + len(qtok & tbl_tok)


def _wanted_editions(question: str, store: RatebookStore) -> list[int]:
    found = {int(n) for n in re.findall(r"\b(?:edition|ed|version|v)\.?\s*#?\s*(\d+)", question.lower())}
    return sorted(e for e in found if e in store.editions())


def overview_text(store: RatebookStore) -> str:
    lines = ["RATEBOOKS AVAILABLE:", books_view(store)]
    default = store.default_book()
    lines.append(f"Default (live) edition = {default.edition} (status {default.status}). "
                 "Editions whose status is not Active are not live yet.")
    for b in store.books:
        lines.append(f"Edition {b.edition} tables (rows): " + ", ".join(f"{t.code}({len(t.rows)})" for t in sorted(b.tables.values(), key=lambda x: x.code.lower())))
        lines.append(f"Edition {b.edition} calc routines: " + ", ".join(sorted(b.routines)))
    return "\n".join(lines)


def build_context(store: RatebookStore, question: str, max_chars: int = MAX_CONTEXT_CHARS) -> str:
    qtok = set(_tokens(question))
    wanted = _wanted_editions(question, store)
    books = [store.get_book(e) for e in wanted] if wanted else list(store.books)
    parts = [overview_text(store)]
    used = len(parts[0])

    ql = question.lower()
    if re.search(r"compar|differ|diff\b|changed|change|between|versus|\bvs\b|new in|what.?s new", ql) and len(store.books) >= 2:
        eds = wanted if len(wanted) >= 2 else [store.books[-2].edition, store.books[-1].edition]
        parts.append("EDITION COMPARISON:\n" + compare_books(store.get_book(eds[0]), store.get_book(eds[1])))
        used += len(parts[-1])

    # tables
    all_codes = {c for b in books for c in b.tables}
    scored = []
    for code in all_codes:
        best = max(_table_score(b.tables[code], qtok) for b in books if code in b.tables)
        if best > 0:
            scored.append((best, code))
    scored.sort(key=lambda x: (-x[0], x[1].lower()))
    for _, code in scored[:4]:
        for b in books:
            t = b.tables.get(code)
            if t is None:
                continue
            if not t.rows:
                block = f"[{b.label}] Table {t.code}: no rows exported in this edition (it reuses the earlier edition's rows)."
            else:
                rows = list(t.rows)
                if len(rows) > MAX_ROWS_PER_TABLE:
                    hit = [r for r in rows if qtok & {_stem(w) for v in r.values() if isinstance(v, str) for w in _split_name(v)}]
                    rest = [r for r in rows if r not in hit]
                    rows = (hit + rest)[:MAX_ROWS_PER_TABLE]
                ops = "; ".join(f"{m.name} [{m.kind}]" for m in t.matchops) or "none"
                block = (f"[{b.label}] Table {t.code} (lookup parameters: {ops}; factors: "
                         f"{', '.join(c.name for c in t.factors)}; {len(t.rows)} rows)\n" +
                         "\n".join("  - " + row_text(t, r) for r in rows))
                if len(t.rows) > len(rows):
                    block += f"\n  ... {len(t.rows) - len(rows)} more rows not shown"
            if used + len(block) > max_chars:
                break
            parts.append(block)
            used += len(block)

    # routines (dedupe identical text across editions)
    rscored = []
    for code in {c for b in books for c in b.routines}:
        best = max(_routine_score(b.routines[code], qtok) for b in books if code in b.routines)
        if best > 0:
            rscored.append((best, code))
    rscored.sort(key=lambda x: (-x[0], x[1].lower()))
    for _, code in rscored[:2]:
        groups: dict[str, list[int]] = {}
        for b in books:
            if code in b.routines:
                groups.setdefault(b.routines[code].text, []).append(b.edition)
        for text, eds in groups.items():
            r = next(b.routines[code] for b in books if code in b.routines and b.routines[code].text == text)
            block = f"Calc routine {r.code} - {r.name} (editions {', '.join(map(str, eds))}); steps, in order:\n" + \
                    "\n".join("  " + ln for ln in r.lines)
            if used + len(block) > max_chars:
                break
            parts.append(block)
            used += len(block)

    return "\n\n".join(parts)


# --------------------------------------------------------------------------- #
# Ollama
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = """You are a rating analyst for a Guidewire PolicyCenter Personal Auto (PA CW) ratebook.
Answer ONLY from the CONTEXT below. Never invent numbers.

Rules:
- Always say which edition (and its status) a number comes from. If editions differ, show both.
- Rows are matched like this: an age/vehicle-age range "18-20" is inclusive on both ends; "66+" has no upper bound;
  "<=N" rows (accidents/violations) match the smallest row value that is >= the input; a row marked "(default ...)"
  applies when no other row matches; a blank parameter means "any value".
- When asked for a premium or combined factor, multiply the relevant factors in the order of the calc routine steps and show the arithmetic.
- If an edition shows "no rows exported", it reuses the earlier edition's rows.
- If the answer is not in the context, say so and name the table or calc routine that would hold it.
- Be concise."""


def call_ollama(messages: list[dict[str, str]], model: str = DEFAULT_MODEL, host: str = DEFAULT_HOST,
                num_ctx: int = DEFAULT_NUM_CTX, timeout: int = 600, output_schema: Optional[dict] = None,
                keep_alive: str | int | None = None, num_predict: int | None = None) -> str:
    from backend.llm.reasoning_service import generate
    try:
        return generate(messages, model=model, host=host, num_ctx=num_ctx, timeout=timeout,
                        keep_alive=keep_alive, num_predict=num_predict, output_schema=output_schema)
    except (ConnectionError, OSError) as exc:
        raise RatebookError(f"Could not reach Ollama at {host} ({exc}).") from exc
    except Exception as exc:
        raise RatebookError(f"Ollama request failed for {model}: {exc}") from exc


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
_STORE: Optional[RatebookStore] = None


def find_ratebooks_dir(explicit: Optional[str] = None) -> Path:
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit))
    if os.environ.get("RATEBOOKS_DIR"):
        cands.append(Path(os.environ["RATEBOOKS_DIR"]))
    cands += [RATEBOOKS_DIR, HERE / "ratebooks", Path.cwd() / "ratebooks", HERE.parent / "ratebooks", HERE.parent.parent / "ratebooks"]
    for c in cands:
        if c.is_dir() and any(c.glob("*.xml")):
            return c.resolve()
    raise RatebookError("Could not find a 'ratebooks' folder containing XML files. "
                        "Put the XMLs in ./data/ratebooks or set RATEBOOKS_DIR. Looked in: " + ", ".join(str(c) for c in cands))


def get_store(ratebooks_dir: Optional[str] = None) -> RatebookStore:
    """Cached store; automatically reloads if an XML file changed."""
    global _STORE
    if ratebooks_dir is None:
        from rag.config import load_config
        configured=load_config().projects.get('ratebooks')
        d=Path(configured) if configured else find_ratebooks_dir()
    else:
        d=find_ratebooks_dir(ratebooks_dir)
    if _STORE is None or _STORE.directory != d or _STORE.is_stale():
        _STORE = RatebookStore(d)
    return _STORE


def ask_ratebook(question: str, history: Optional[list[dict[str, str]]] = None, model: Optional[str] = None,
                 host: Optional[str] = None, ratebooks_dir: Optional[str] = None,
                 return_context: bool = False) -> str:
    """Answer a free-text question about the ratebooks. Returns the answer text."""
    from agent_framework.ratebook_graph import build_ratebook_graph
    graph = build_ratebook_graph(sys.modules[__name__], get_store(ratebooks_dir),
                                 history, model, host, return_context)
    return graph.invoke({"question": question})["answer"]


# --- tool wrappers for an agent (Ollama /api/chat "tools" format) ---------- #
RATEBOOK_TOOLS = [
    {"type": "function", "function": {
        "name": "ask_ratebook",
        "description": "Answer any question about the PA CW insurance ratebooks (rate tables, factors, base rates, "
                       "calc routines, differences between ratebook editions).",
        "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "ratebook_lookup",
        "description": "Exact deterministic lookup of a factor in one rate table, e.g. table=DriverAgeFactor, inputs={DriverAge: 22}.",
        "parameters": {"type": "object", "properties": {
            "table": {"type": "string"},
            "inputs": {"type": "object", "description": "parameter name -> value"},
            "edition": {"type": "integer", "description": "optional ratebook edition; default = live edition"}},
            "required": ["table", "inputs"]}}},
    {"type": "function", "function": {
        "name": "ratebook_compare",
        "description": "Summarise differences between two ratebook editions (tables, rows, calc routines).",
        "parameters": {"type": "object", "properties": {"edition_a": {"type": "integer"}, "edition_b": {"type": "integer"}}}}},
]


def handle_ratebook_tool_call(name: str, arguments: dict[str, Any] | str) -> str:
    """Execute a tool call coming from the model and return a string result."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            return "Invalid tool arguments"
    try:
        store = get_store()
        if name == "ask_ratebook":
            return ask_ratebook(arguments.get("question", ""))
        if name == "ratebook_lookup":
            return json.dumps(lookup(store, arguments["table"], arguments.get("inputs") or {}, arguments.get("edition")), indent=2)
        if name == "ratebook_compare":
            eds = store.editions()
            a = arguments.get("edition_a") or eds[-2 if len(eds) > 1 else -1]
            b = arguments.get("edition_b") or eds[-1]
            return compare_books(store.get_book(a), store.get_book(b))
    except RatebookError as e:
        return f"Ratebook error: {e}"
    return f"Unknown ratebook tool: {name}"


def looks_like_ratebook_question(text: str) -> bool:
    """Cheap keyword router so an agent can decide when to call ask_ratebook()."""
    return bool(re.search(r"rate\s*-?book|rating|base rate|rate table|factor|surcharge|discount|edition|calc routine|"
                          r"premium|deductible|coverage rate|guidewire|policycenter|pa cw", text.lower()))


def is_ratebook_inventory_question(question: str) -> bool:
    text = question.lower()
    return bool(re.search(r'\brate\s*[-_]?books?\b', text) and
                (re.search(r'\b(list|available|present|exist|which|inventory)\b', text) or
                 re.search(r'\b(show|give|get)\b.*\brate\s*[-_]?books\b', text) or
                 re.search(r'\bwhat\b.*\brate\s*[-_]?books\b.*\b(have|there|code|project|folder)\b', text)))


def ratebook_inventory() -> str:
    try:
        store = get_store()
        lines = [f'ACTUAL LOCAL RATEBOOKS — folder: {store.directory}']
        for book in store.books:
            lines.append(f'Name: {book.name}\nCode: {book.code}\nEdition: {book.edition}\n'
                         f'Status: {book.status}\nEffective: {book.effective}\n'
                         f'Tables: {len(book.tables)} | Routines: {len(book.routines)}\nXML file: {book.source_file}\n')
        lines.append('Excel exports in the same folder:')
        exports = [p.name for p in sorted(store.directory.glob('*.xlsx')) if not p.name.startswith('~$')]
        lines.extend(exports or ['None'])
        lines.extend(store.errors)
        return '\n'.join(lines)
    except (RatebookError, OSError) as exc:
        return f'Local ratebook inventory unavailable: {exc}'


def register_ratebook_tools(mcp) -> None:
    """Expose local data to MCP without launching a second Ollama request."""
    @mcp.tool()
    def list_ratebooks() -> str:
        """List actual ratebooks in the local project: names, codes, editions, statuses, XML source files and Excel exports. Use when asked which ratebooks exist in the code or are available; do not substitute tutorial examples."""
        return ratebook_inventory()

    @mcp.tool(name="ask_ratebook")
    def ratebook_context(question: str) -> str:
        """Retrieve local ratebook data: Excel routine instructions, matching Gosu source, or XML tables/routines/editions. Cite the returned file, sheet or edition. Use ratebook_lookup for exact factors. Never invent missing code."""
        try:
            store = get_store()
            workbook = workbook_routine_search(store.directory, question)
            if workbook:
                return workbook_routine_answer(workbook)
            source = rating_source_search(store, question)
            if source:
                return rating_source_answer(source)
            routines = routine_search(store, question)
            if routines:
                return routine_search_answer(routines)
            sources = "\n".join(f"Edition {b.edition}: {b.source_file}" for b in store.books)
            return sources + "\n\n" + build_context(store, question)
        except (RatebookError, OSError) as exc:
            return f"Ratebook error: {exc}"

    @mcp.tool()
    def ratebook_lookup(table: str, inputs: dict[str, Any], edition: Optional[int] = None) -> str:
        """Look up an exact ratebook factor using the real table code and named inputs. Discover table/parameter names with ask_ratebook first. Edition defaults to the active edition."""
        return handle_ratebook_tool_call("ratebook_lookup", {"table": table, "inputs": inputs, "edition": edition})

    @mcp.tool()
    def ratebook_compare(edition_a: Optional[int] = None, edition_b: Optional[int] = None) -> str:
        """Compare local ratebook editions, including tables, rows and calc routines. Defaults to the latest two editions."""
        return handle_ratebook_tool_call("ratebook_compare", {"edition_a": edition_a, "edition_b": edition_b})


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parse_kv(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for it in items:
        if "=" not in it:
            raise RatebookError(f"Expected key=value, got '{it}'")
        k, v = it.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Ask questions about the ratebooks in ./data/ratebooks")
    ap.add_argument("--dir", help="ratebooks folder (default: ./data/ratebooks or $RATEBOOKS_DIR)")
    ap.add_argument("--model", help=f"Ollama model (default {DEFAULT_MODEL})")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("ask"); p.add_argument("question", nargs="+")
    sub.add_parser("chat")
    sub.add_parser("books")
    p = sub.add_parser("tables"); p.add_argument("--edition", type=int)
    p = sub.add_parser("table"); p.add_argument("name"); p.add_argument("--edition", type=int)
    p = sub.add_parser("routine"); p.add_argument("code"); p.add_argument("--edition", type=int)
    p = sub.add_parser("lookup"); p.add_argument("table"); p.add_argument("inputs", nargs="*"); p.add_argument("--edition", type=int)
    p = sub.add_parser("compare"); p.add_argument("editions", nargs="*", type=int)
    p = sub.add_parser("context"); p.add_argument("question", nargs="+")

    args, extra = ap.parse_known_args(argv)
    try:
        if args.cmd is None:
            if not extra:
                args.cmd = "chat"
            else:
                args.cmd, args.question = "ask", extra
        store = get_store(args.dir)

        if args.cmd == "ask":
            print(ask_ratebook(" ".join(args.question), model=args.model, ratebooks_dir=args.dir))
        elif args.cmd == "chat":
            print(books_view(store))
            print("\nAsk about the ratebooks ('exit' or 'quit' to stop).")
            history: list[dict[str, str]] = []
            while True:
                try:
                    q = input("\nratebook> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if q.lower() in ("exit", "quit"):
                    break
                if not q:
                    continue
                try:
                    a = ask_ratebook(q, history=history, model=args.model, ratebooks_dir=args.dir)
                except (RatebookError, OSError) as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    continue
                print("\n" + a)
                history += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
                history = history[-6:]
        elif args.cmd == "books":
            print(books_view(store))
        elif args.cmd == "tables":
            print(tables_view(store, args.edition))
        elif args.cmd == "table":
            print(table_view(store, args.name, args.edition))
        elif args.cmd == "routine":
            print(routine_view(store, args.code, args.edition))
        elif args.cmd == "lookup":
            print(json.dumps(lookup(store, args.table, _parse_kv(args.inputs), args.edition), indent=2))
        elif args.cmd == "compare":
            eds = args.editions or store.editions()[-2:]
            if len(eds) < 2:
                raise RatebookError("Need two editions to compare.")
            print(compare_books(store.get_book(eds[0]), store.get_book(eds[1])))
        elif args.cmd == "context":
            print(build_context(store, " ".join(args.question)))
        return 0
    except RatebookError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
