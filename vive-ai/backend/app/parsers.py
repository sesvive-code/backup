from dataclasses import dataclass, field
from fnmatch import fnmatch
from html.parser import HTMLParser
from io import BytesIO
import csv
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from zipfile import ZipFile

from lxml import etree

SUFFIXES = set(".xml .gs .gsx .gsp .java .pcf .eti .etx .ttx .tti .tix .properties .pdf .docx .pptx .xlsx .csv .json .zip .txt .md .html".split())
EXCLUDE = {".git", "build", "target", "bin", ".gradle", "node_modules", "javadoc", "licenses", "logs", "tmp"}
SENSITIVE = re.compile(r"(?i)(password|passwd|credential|secret|private[-_ ]?key|access[-_ ]?token|api[-_ ]?key|oauth[-_ ]?token|connectionstring|databaseurl|keystore)")
PRIVATE_KEY = re.compile(r"-----BEGIN [^\r\n]*PRIVATE KEY-----.*?(?:-----END [^\r\n]*PRIVATE KEY-----|\Z)", re.S)
TOKEN = re.compile(r"\b(?:AKIA[A-Z0-9]{16}|eyJ[\w-]+\.[\w-]+\.[\w-]+|gh[pousr]_[A-Za-z0-9_]{20,})\b")
CODE = re.compile(r"\.(?:gs|gsx|gsp|java)$", re.I)
DECL = re.compile(r"(?m)^[ \t]*(?:(?:public|private|protected|internal|static|abstract|final|override|default)\s+)*(class|interface|enhancement|enum|function|construct|property\s+(?:get|set))\s*([A-Za-z_$][\w$]*)?")
JAVA_METHOD = re.compile(r"(?m)^[ \t]*(?:(?:public|private|protected|static|abstract|final|synchronized|native|default)\s+)+[\w$.<>, ?\[\]]+\s+([A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*(?:throws [^{;]+)?[{;]")
CALL = re.compile(r"\b([A-Za-z_$][\w$.]*)\s*\(")
LITERAL = re.compile(r"(?m)//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'")
IMPORT = re.compile(r"(?m)^\s*(?:uses|import|extends|implements)\s+([\w.]+)")
EXIM = "{http://guidewire.com/pc/exim/import}"


@dataclass
class Entity:
    kind: str
    ref: str
    code: str
    name: str
    location: dict
    data: dict
    parent: str | None = None
    ordinal: int = 0
    content: str = ""
    links: list[tuple[str, str, str, str]] = field(default_factory=list)


def redact(text):
    text = text.replace("\x00", "")
    text = TOKEN.sub("[REDACTED]", PRIVATE_KEY.sub("[REDACTED]", text))
    text = re.sub(r"(?i)(://)[^/\s:@]+:[^/\s@]+@", r"\1[REDACTED]@", text)
    return "\n".join("[REDACTED]" if SENSITIVE.search(line) else line for line in text.splitlines())


def is_link(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0)
                                    & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def discover(root, include, max_bytes, scope=None):
    if is_link(root) or not root.is_dir():
        raise ValueError("Source must be a real directory")
    def fail(error):
        raise error
    for directory, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        folder = Path(directory)
        dirs[:] = sorted(name for name in dirs if name.lower() not in EXCLUDE
                         and not name.startswith(".") and not is_link(folder / name))
        for name in sorted(names):
            path = folder / name
            rel = path.relative_to(root).as_posix()
            if (path.suffix.lower() in SUFFIXES and not name.startswith(".")
                and (scope != "code" or path.suffix.lower() != ".zip")
                and not SENSITIVE.search(rel) and any(fnmatch(rel, p.strip()) for p in include.split(","))
                and not is_link(path) and path.is_file() and path.stat().st_size <= max_bytes):
                yield rel


def read_source(root, relative, max_bytes):
    path = root
    for part in PurePosixPath(relative).parts:
        if part in {"..", "."} or ":" in part or "\\" in part or part.startswith("/"):
            raise ValueError("Invalid source path")
        path = path / part
        if is_link(path):
            raise ValueError("Source links are not supported")
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("File exceeded the ingestion limit")
    return data


def safe_xml(data):
    root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    if root.getroottree().docinfo.doctype:
        raise ValueError("XML document types are unsupported")
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if SENSITIVE.search(etree.QName(node).localname) or any(
                SENSITIVE.search(node.get(key, "")) for key in ("name", "key", "id")):
            node.text = "[REDACTED]"
            for child in list(node):
                node.remove(child)
        elif node.text:
            node.text = redact(node.text)
        if node.tail:
            node.tail = redact(node.tail)
        for key, value in node.attrib.items():
            node.set(key, "[REDACTED]" if SENSITIVE.search(key) else redact(value))
    return root


def fields(node):
    return {etree.QName(child).localname: (child.get("public-id") or (child.text or "").strip() or None)
            for child in node if isinstance(child.tag, str) and len(child) == 0}


def guidewire(root):
    def element(node, selector):
        return node.find("/".join(EXIM + p for p in selector.split("/")))

    def many(node, selector):
        return node.findall("/".join(EXIM + p for p in selector.split("/")))

    def make(kind, node, code=None, name=None, parent=None, ordinal=0, data=None):
        ref = node.get("public-id") or f"line:{node.sourceline}"
        attrs = fields(node) if data is None else data
        location = {"line": node.sourceline, "xml": node.getroottree().getelementpath(node)}
        body = json.dumps(attrs, ensure_ascii=False)
        return Entity(kind, ref, code or ref, name or code or ref, location, attrs, parent, ordinal,
                      "" if kind == "row" else f"{kind} {code or ref} {name or ''}\n{body}")

    def link(entity, kind, target, relation):
        if target:
            entity.links.append((kind, target, relation, "export_reference"))

    book = element(root, "RateBook")
    if book is None or not fields(book).get("BookCode"):
        raise ValueError("Expected a Guidewire RateBook import")
    b = fields(book)
    book_record = make("ratebook", book, b["BookCode"], b.get("BookName"),
                       data={**b, "export_version": root.get("version")})
    link(book_record, "policy_line_code", b.get("PolicyLine"), "applies_to")
    yield book_record
    definitions = {n.get("public-id"): n for n in many(root, "RateTableDefinition")}
    for definition in definitions.values():
        d = fields(definition)
        detail = {**d,
                  "factors": [fields(n) for n in many(definition, "Factors/RateTableColumn")],
                  "conditions": [{**fields(n), "columns": [fields(c) for c in many(n, "Params/RateTableColumn")]}
                                 for n in many(definition, "MatchOps/RateTableMatchOp")],
                  "argument_sets": [{**fields(n), "sources": [fields(c) for c in many(n, "RateTableArgumentSources/RateTableArgumentSource")]}
                                    for n in many(definition, "ArgumentSourceSets/RateTableArgumentSourceSet")]}
        yield make("table_definition", definition, d.get("TableCode"), d.get("TableName"), data=detail)
    for node in many(book, "RateTables/RateTable"):
        attrs = fields(node)
        definition = definitions.get(attrs.get("Definition"))
        d = fields(definition) if definition is not None else {}
        table = make("table", node, d.get("TableCode"), d.get("TableName"), book_record.ref)
        link(table, "table_definition", attrs.get("Definition"), "defined_by")
        link(table, "ratebook", book_record.ref, "belongs_to")
        yield table
    routine_book_ids = {fields(n).get("CalcRoutineDefinition") for n in many(book, "RateBookCalcRoutines/RateBookCalcRoutine")}
    found_routines = set()
    for index, node in enumerate(root, 1):
        if not isinstance(node.tag, str):
            continue
        tag = etree.QName(node).localname
        attrs = fields(node)
        if tag == "CalcRoutineDefinition":
            routine = make("routine", node, attrs.get("Code"), attrs.get("Name"), book_record.ref)
            found_routines.add(routine.ref)
            if routine.ref in routine_book_ids:
                link(routine, "ratebook", book_record.ref, "belongs_to")
            link(routine, "parameter_set", attrs.get("ParameterSet"), "uses")
            yield routine
            for pos, step in enumerate(many(node, "Steps/CalcStepDefinition")):
                operands = []
                for operand in many(step, "Operands/CalcStepDefinitionOperand"):
                    operands.append({**fields(operand), "line": operand.sourceline,
                                     "arguments": [fields(a) for a in operand.findall(EXIM + "ArgumentSources/*") if isinstance(a.tag, str)],
                                     "return_factors": [fields(a) for a in operand.findall(EXIM + "ReturnFactorColumns/*") if isinstance(a.tag, str)]})
                operands.sort(key=lambda o: int(o.get("OperandOrder") or 0))
                step_fields = fields(step)
                record = make("step", step, step_fields.get("StepType"), parent=routine.ref,
                              ordinal=int(step_fields.get("SortOrder") or pos),
                              data={**step_fields, "operands": operands})
                link(record, "routine", routine.ref, "belongs_to")
                for operand in operands:
                    link(record, "table_code", operand.get("TableCode"), "looks_up")
                    link(record, "symbol_code", operand.get("FunctionName"), "calls")
                yield record
        elif tag == "CalcRoutineParameterSet":
            yield make("parameter_set", node, attrs.get("Code"), attrs.get("Name"), book_record.ref)
        elif tag == "CalcRoutineParameter":
            yield make("parameter", node, attrs.get("Code"), parent=attrs.get("CalcRoutineParameterSet"))
        elif attrs.get("RateTable") and (attrs.get("Subtype") or tag.endswith("RateFactor")):
            yield make("row", node, parent=attrs["RateTable"], ordinal=index)
    for missing in sorted((routine_book_ids - found_routines) - {None}):
        yield Entity("unresolved", f"routine:{missing}", missing, "Missing exported routine",
                     book_record.location, {"target_kind": "routine"}, book_record.ref)


def text_pages(path, data):
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        for index, page in enumerate(PdfReader(BytesIO(data)).pages, 1):
            yield {"page": index}, page.extract_text() or ""
    elif suffix in {".docx", ".pptx", ".xlsx"}:
        with ZipFile(BytesIO(data)) as archive:
            validate_zip(archive, 128 * 1024 * 1024)
            if suffix == ".xlsx":
                from openpyxl import load_workbook
                workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
                try:
                    for sheet in workbook:
                        for index, row in enumerate(sheet.values, 1):
                            if any(value is not None for value in row):
                                yield {"sheet": sheet.title, "row": index}, json.dumps(row, default=str)
                finally:
                    workbook.close()
            else:
                entries = ["word/document.xml"] if suffix == ".docx" else sorted(
                    (name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
                    key=lambda name: int(re.search(r"(\d+)\.xml$", name)[1]))
                for entry in entries:
                    root = safe_xml(archive.read(entry))
                    for index, para in enumerate(root.xpath("//*[local-name()='p']"), 1):
                        value = "".join(n.text or "" for n in para.xpath(".//*[local-name()='t']"))
                        if value.strip():
                            location = {"entry": entry, "paragraph": index}
                            if suffix == ".pptx":
                                location["page"] = int(re.search(r"(\d+)\.xml$", entry)[1])
                            yield location, value
    elif suffix == ".html":
        class VisibleText(HTMLParser):
            ignored = 0
            chunks = []

            def handle_starttag(self, tag, attrs):
                if tag in {"script", "style"}:
                    self.ignored += 1

            def handle_endtag(self, tag):
                if tag in {"script", "style"}:
                    self.ignored = max(0, self.ignored - 1)

            def handle_data(self, value):
                if not self.ignored:
                    self.chunks.append(value)
        parser = VisibleText()
        parser.feed(decode(data))
        yield {}, "\n".join(parser.chunks)
    else:
        value = decode(data)
        if suffix == ".csv":
            for i, row in enumerate(csv.reader(value.splitlines(keepends=True)), 1):
                yield {"row": i}, json.dumps(row)
        else:
            yield {"line": 1}, value


def decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def validate_zip(archive, limit):
    entries = archive.infolist()
    if len(entries) > 5000 or sum(info.file_size for info in entries) > limit:
        raise ValueError("Archive exceeded expansion limits")
    seen = set()
    for info in entries:
        path = PurePosixPath(info.orig_filename)
        if (path.is_absolute() or any(p == ".." or ":" in p or "\\" in p for p in path.parts)
            or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1 or str(path) in seen
            or info.file_size > max(1024 * 1024, info.compress_size * 500)):
            raise ValueError("Unsupported archive member")
        seen.add(str(path))


def code_entities(path, raw):
    source = redact(decode(raw))
    masked = LITERAL.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), source)
    package = re.search(r"(?m)^\s*package\s+([\w.]+)", masked)
    package_name = package[1] if package else ""
    matches = [(m, m[1], m[2]) for m in DECL.finditer(masked)]
    if path.lower().endswith(".java"):
        matches += [(m, "function", m[1]) for m in JAVA_METHOD.finditer(masked)]
    matches = sorted(matches, key=lambda item: item[0].start())
    owner = Path(path).stem
    if not matches:
        yield Entity("document", "file", owner, path, {"line": 1}, {}, content=source)
    for i, (match, kind, name) in enumerate(matches):
        if kind in {"class", "interface", "enhancement", "enum"} and name:
            owner = name
        name = name or owner
        end = matches[i + 1][0].start() if i + 1 < len(matches) else len(source)
        start = 0 if i == 0 else match.start()
        line = source.count("\n", 0, match.start()) + 1
        qualified = ".".join(s for s in (package_name, owner, name if name != owner else "") if s)
        snippet = source[start:end]
        record = Entity("symbol", f"{qualified}:{line}", name, qualified, {"line": source.count("\n", 0, start) + 1},
                        {"declaration_line": line, "kind": kind, "package": package_name,
                         "signature": source[match.start():].splitlines()[0].strip()}, content=snippet)
        for target in sorted(set(IMPORT.findall(masked[start:end]))):
            record.links.append(("symbol_code", target, "references", "syntactic"))
        for target in sorted(set(CALL.findall(masked[match.end():end]))):
            if target not in {"if", "for", "while", "switch", "catch", name}:
                record.links.append(("symbol_code", target.rsplit(".", 1)[-1], "calls", "syntactic"))
        yield record


def configuration_entities(path, root):
    if "/productmodel/" in path:
        kind = {"Product": "product", "PolicyLinePattern": "policy_line",
                "CoveragePattern": "coverage", "ConditionPattern": "condition",
                "ExclusionPattern": "exclusion", "Offering": "offering"}.get(root.tag)
        code = root.get("codeIdentifier")
        if kind and code:
            attrs = dict(root.attrib)
            lines = [n.get("policyLinePattern") for n in root.findall("ProductPolicyLinePatterns/ProductPolicyLinePattern")]
            if attrs.get("policyLinePattern"):
                lines.append(attrs["policyLinePattern"])
            attrs["policy_lines"] = [line for line in lines if line]
            if kind in {"coverage", "condition", "exclusion"}:
                attrs["terms"] = [dict(child.attrib) for child in root.findall("CovTerms/*")]
            yield Entity(kind, code, code, code, {"xml": ".", "line": root.sourceline}, attrs,
                         content=etree.tostring(root, encoding="unicode", with_tail=False),
                         links=[("policy_line_code", line, "applies_to", "configuration_reference")
                                for line in attrs["policy_lines"]])
    elif path.endswith("/systables/territory_codes.xml") and root.tag == "import":
        for index, node in enumerate(root.findall("DBTerritory")):
            attrs = fields(node)
            code = attrs.get("Code")
            if not code:
                continue
            line = attrs.get("PolicyLinePatternCode")
            yield Entity("territory", node.get("public-id") or str(index), code, code,
                         {"xml": node.getroottree().getelementpath(node), "line": node.sourceline},
                         attrs, ordinal=index, content=json.dumps(attrs),
                         links=[("policy_line_code", line, "applies_to", "configuration_reference")] if line else [])


def parse(path, data, scope, archive_limit=100 * 1024 * 1024):
    suffix = Path(path).suffix.lower()
    if suffix == ".zip":
        with ZipFile(BytesIO(data)) as archive:
            validate_zip(archive, archive_limit)
            for entry in archive.infolist():
                if Path(entry.filename).suffix.lower() not in SUFFIXES - {".zip"} or SENSITIVE.search(entry.filename):
                    continue
                prefix = entry.filename + "!"
                for record in parse(entry.filename, archive.read(entry), scope):
                    record.ref = prefix + record.ref
                    record.parent = prefix + record.parent if record.parent else None
                    record.location["entry"] = entry.filename
                    record.links = [(k, prefix + r if not k.endswith("_code") else r, t, c)
                                    for k, r, t, c in record.links]
                    yield record
        return
    if suffix in {".xml", ".pcf", ".eti", ".etx", ".tti", ".ttx", ".tix"}:
        root = safe_xml(data)
        if scope == "ratebooks" and root.tag == EXIM + "import" and root.find(EXIM + "RateBook") is not None:
            yield from guidewire(root)
            return
        if scope == "code":
            configuration = list(configuration_entities(path.replace("\\", "/"), root))
            if configuration:
                yield from configuration
                return
        def xml_sections():
            for node in root:
                if isinstance(node.tag, str):
                    yield {"line": node.sourceline, "xml": node.getroottree().getelementpath(node)}, etree.tostring(node, encoding="unicode", with_tail=False)
            if not len(root):
                yield {"line": root.sourceline, "xml": "."}, etree.tostring(root, encoding="unicode")
        pages = xml_sections()
    elif CODE.search(path):
        yield from code_entities(path, data)
        return
    else:
        pages = text_pages(path, data)
    for i, (location, content) in enumerate(pages):
        cleaned = redact(content)
        if cleaned.strip():
            yield Entity("document", str(i), Path(path).name, path, location, {}, ordinal=i, content=cleaned)


def chunks(content, location, size=2400, overlap=280):
    lines = content.splitlines()
    start = 0
    while start < len(lines):
        end = start
        length = 0
        while end < len(lines) and (length < size or end == start):
            length += len(lines[end]) + 1
            end += 1
        excerpt = "\n".join(lines[start:end])
        loc = dict(location)
        if "line" in loc and "xml" not in loc:
            loc["line"] += start
            loc["line_end"] = loc["line"] + end - start - 1
        for i in range(0, len(excerpt), size - overlap):
            block = excerpt[i:i + size]
            if block.strip():
                yield block, loc
            if i + size >= len(excerpt):
                break
        start = end

