from collections import Counter, defaultdict, deque
from hashlib import sha256
from pathlib import PurePosixPath
from xml.etree.ElementTree import canonicalize, tostring

from defusedxml.ElementTree import fromstring

from .config import SOURCES

KINDS = {
    "RateBook": "BookCode", "RateTableDefinition": "TableCode",
    "CalcRoutineDefinition": "Code", "CalcRoutineParameterSet": "Code",
    "CalcRoutineParameter": "Code", "DefaultRateFactorRow": None, "RateTable": None,
    "RateBookCalcRoutine": None,
}
NESTED_ENTITIES = {"RateTable", "RateBookCalcRoutine"}
MAX_EXPORT = 32 * 1024 * 1024


def source_path(folder, name, suffixes=None):
    root = SOURCES[folder].resolve()
    relative = PurePosixPath(name)
    if not name or relative.is_absolute() or "\\" in name or ":" in name or ".." in relative.parts:
        raise ValueError("Provide a source-relative path.")
    path = root.joinpath(*relative.parts).resolve()
    if not path.is_relative_to(root) or (suffixes and path.suffix.lower() not in suffixes):
        raise ValueError("Invalid source path or type.")
    return path


def tag(node):
    return node.tag.rsplit("}", 1)[-1]


def elements(parent, location):
    sibling_counts = Counter()
    for node in parent:
        kind = tag(node)
        sibling_counts[kind] += 1
        path = f"{location}/{kind}[{sibling_counts[kind]}]"
        yield node, path
        yield from elements(node, path)


def parse_ratebook(name):
    path = source_path("ratebooks", name, {".xml"})
    with path.open("rb") as file:
        data = file.read(MAX_EXPORT + 1)
    if len(data) > MAX_EXPORT:
        raise ValueError("Ratebook export exceeds the analysis size limit.")
    root = fromstring(data, forbid_dtd=True)
    counts = Counter()
    entities, findings, aliases, refs = {}, [], defaultdict(list), []
    for node, location in elements(root, f"/{tag(root)}"):
        kind = tag(node)
        if kind not in KINDS or (location.count("/") > 2 and (kind not in NESTED_ENTITIES or not len(node))):
            continue
        counts[kind] += 1
        fields = {tag(child): (child.text or "").strip() for child in node if not len(child)}
        public_id = node.get("public-id")
        code = fields.get(KINDS[kind])
        identity = f"{code}@{public_id}" if code and public_id else code or public_id or str(counts[kind])
        key = f"{kind}:{identity}"
        if key in entities:
            findings.append({"code": "duplicate_entity", "source": location, "entity": key})
            continue
        if public_id:
            aliases[(kind, public_id)].append(key)
        if code:
            aliases[(kind, "code:" + code)].append(key)
        structure = canonicalize(tostring(node, encoding="unicode"), strip_text=True)
        entities[key] = {"type": kind, "location": location, "fields": fields,
                         "hash": sha256(structure.encode()).hexdigest()}
        for child, child_path in elements(node, location):
            child_kind = tag(child)
            target = child.get("public-id")
            if kind == "RateTable" and child_kind == "Definition":
                child_kind = "RateTableDefinition"
            if target and child_kind in KINDS and child_kind != "RateBook":
                refs.append((key, child_kind, target, child_path))
            if kind == "CalcRoutineDefinition" and child_kind == "TableCode" and (child.text or "").strip():
                refs.append((key, "RateTableDefinition", "code:" + child.text.strip(), child_path))
    edges = []
    for owner, kind, target, location in dict.fromkeys(refs):
        targets = aliases.get((kind, target), ())
        if len(targets) == 1:
            edges.append({"source": owner, "target": targets[0], "location": location})
        else:
            findings.append({"code": "ambiguous_reference" if targets else "reference_outside_export",
                             "source": location, "entity": owner, "reference": f"{kind}:{target}"})
    if not counts["RateBook"]:
        findings.append({"code": "ratebook_missing", "source": f"/{tag(root)}"})
    return {"path": name, "digest": sha256(data).hexdigest(), "entities": entities,
            "counts": dict(counts), "edges": edges, "findings": findings}


def affected(edges, initial):
    reverse = defaultdict(set)
    for edge in edges:
        reverse[edge["target"]].add(edge["source"])
    seen = set(initial)
    pending = deque(initial)
    while pending:
        for dependent in reverse[pending.popleft()] - seen:
            seen.add(dependent)
            pending.append(dependent)
    return sorted(seen)


def compare(before, after):
    left, right = before["entities"], after["entities"]
    added, removed = sorted(right.keys() - left.keys()), sorted(left.keys() - right.keys())
    changed = sorted(key for key in left.keys() & right.keys() if left[key]["hash"] != right[key]["hash"])
    return {"before": before["path"], "after": after["path"], "before_digest": before["digest"],
            "after_digest": after["digest"], "added": added, "removed": removed, "changed": changed,
            "affected": affected(before["edges"] + after["edges"], added + removed + changed),
            "findings": after["findings"]}
