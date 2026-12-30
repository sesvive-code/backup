"""Deterministic analysis of Guidewire ratebook exports."""
from collections import Counter
from hashlib import sha256
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from db import DATA_DIR

MAX_EXPORT_BYTES = 32 * 1024 * 1024
ENTITIES = {
    "RateBook": "BookCode",
    "RateTableDefinition": "TableCode",
    "CalcRoutineDefinition": "Code",
    "CalcRoutineParameterSet": "Code",
    "CalcRoutineParameter": "Code",
    "DefaultRateFactorRow": None,
}


def local_name(node):
    return node.tag.rsplit("}", 1)[-1]


def fields(node):
    return {local_name(child): (child.text or "").strip() for child in node if not len(child)}


def analyze_export(relative_path):
    relative = PurePosixPath(relative_path)
    root = (DATA_DIR / "ratebooks").resolve()
    if relative.parts[:1] != ("ratebooks",) or len(relative.parts) < 2 or "\\" in relative_path:
        raise ValueError("Provide a ratebooks-relative XML path.")
    path = root.joinpath(*relative.parts[1:]).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".xml":
        raise ValueError("Provide a ratebooks-relative XML path.")
    with path.open("rb") as stream:
        payload = stream.read(MAX_EXPORT_BYTES + 1)
    if len(payload) > MAX_EXPORT_BYTES:
        raise ValueError("Ratebook XML exceeds the analysis size limit.")
    # Guidewire exports do not require DTDs or entity declarations.
    if b"<!DOCTYPE" in payload.replace(b"\0", b"").upper():
        raise ValueError("XML document type declarations are unsupported.")
    try:
        tree = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError("The file is not well-formed XML.") from exc

    entities, edges, findings = {}, [], []
    counters = Counter()
    for node in tree:
        kind = local_name(node)
        if kind not in ENTITIES:
            continue
        counters[kind] += 1
        attributes = fields(node)
        public_id = node.get("public-id")
        identity = public_id or attributes.get(ENTITIES[kind]) or str(counters[kind])
        key = f"{kind}:{identity}"
        location = f"/{local_name(tree)}/{kind}[{counters[kind]}]"
        if key in entities:
            findings.append({"code": "DUPLICATE_ID", "entity": key, "location": location})
            continue
        serialized = ET.tostring(node, encoding="unicode")
        canonical = ET.canonicalize(serialized, strip_text=True)
        entities[key] = {"kind": kind, "id": identity, "fields": attributes,
                         "location": location, "digest": sha256(canonical.encode()).hexdigest()}
        for reference in node.iter():
            target = reference.get("public-id") if reference is not node else None
            if target and local_name(reference) in ENTITIES:
                edges.append({"source": key, "target": f"{local_name(reference)}:{target}",
                              "relation": "references", "location": location})
    if not counters["RateBook"]:
        findings.append({"code": "RATEBOOK_MISSING", "location": f"/{local_name(tree)}"})
    for edge in edges:
        if edge["target"] not in entities:
            findings.append({"code": "REFERENCE_NOT_IN_EXPORT", "entity": edge["source"],
                             "target": edge["target"], "location": edge["location"]})
    return {"path": relative_path, "sha256": sha256(payload).hexdigest(), "counts": dict(counters),
            "entities": entities, "edges": edges, "findings": findings}


def compare_exports(before, after):
    old, new = before["entities"], after["entities"]
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(key for key in old.keys() & new.keys() if old[key]["digest"] != new[key]["digest"])
    impacted = set(added + removed + changed)
    dependents = {}
    for edge in before["edges"] + after["edges"]:
        dependents.setdefault(edge["target"], set()).add(edge["source"])
    pending = list(impacted)
    while pending:
        for dependent in dependents.get(pending.pop(), ()):
            if dependent not in impacted:
                impacted.add(dependent)
                pending.append(dependent)
    return {"before": before["path"], "after": after["path"], "before_sha256": before["sha256"],
            "after_sha256": after["sha256"], "added": added, "removed": removed, "changed": changed,
            "affected": sorted(impacted), "findings": after["findings"]}
