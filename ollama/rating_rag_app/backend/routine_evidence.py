"""Build question evidence from the selected ratebook export."""
import re
import xml.etree.ElementTree as ET
from collections import defaultdict

from core.ask_ratebook import _render_operand, _to_int, _txt


ROUTINE_QUESTION = re.compile(r"\b(routines?|dependenc\w*|invok\w*|call\w*|steps?|parameters?|inputs?|calculat\w*|references|variables?|properties|premium)\b", re.I)
CALL_TYPES = {"routine", "calcroutine", "routinecall", "callroutine"}
KNOWN_OPERANDS = {"ratetable", "ratefunc", "inscope", "localvar", "constant", "rounding"}
SIMPLE_OPERATORS = {"", "store", "multiplication", "addition", "subtraction", "division"}


def citation(detail, location, kind, excerpt):
    return {"project": detail["dataset_name"], "path": detail["book"]["source_file"],
            "location": location, "kind": kind, "excerpt": excerpt}


def matching_routines(routines, text):
    found = []
    for routine in routines:
        names = (routine["code"], routine["name"])
        matches = [re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I) for name in names if name]
        positions = [match.start() for match in matches if match]
        if positions:
            found.append((min(positions), routine))
    return [routine for _, routine in sorted(found, key=lambda match: match[0])]


def routine_answer(detail, routine):
    parsed = detail["parsed_routines"][routine["code"]]
    element = ET.fromstring(parsed.source_xml)
    steps = sorted(element.findall("Steps/CalcStepDefinition"), key=lambda step: _to_int(_txt(step, "SortOrder")))
    resolved_by_id = {item.public_id: item.code for item in detail["parsed_routines"].values() if item.public_id}
    resolved_by_code = {item.code.casefold(): item.code for item in detail["parsed_routines"].values()}
    tables, calls, functions = (defaultdict(list) for _ in range(3))
    reads, writes, locals_ = set(), set(), set()
    reads_local, issues, citations = set(), [], []
    simple_expressions = True
    location = f"CalcRoutineDefinition {parsed.code}"

    for step in steps:
        order = _txt(step, "SortOrder") or "unspecified"
        label = f"XML step {order}"
        step_type = _txt(step, "StepType")
        simple_expressions &= step_type in {"assignment", "continue"}
        destination = _txt(step, "StoreLocation")
        if destination:
            locals_.add(destination)
        elif step_type == "assignment" and _txt(step, "InScopeParam"):
            destination = ".".join(filter(None, (_txt(step, "InScopeParam"), _txt(step, "InScopeValue"))))
            writes.add(destination)
        operands = sorted(step.findall("Operands/CalcStepDefinitionOperand"),
                          key=lambda operand: _to_int(_txt(operand, "OperandOrder")))
        shown = []
        for operand in operands:
            kind = _txt(operand, "OperandType").casefold()
            table = _txt(operand, "TableCode")
            function = _txt(operand, "FunctionName")
            operator = _txt(operand, "OperatorType")
            rendered = _render_operand(operand)
            if ((kind != "rounding" and operator not in SIMPLE_OPERATORS)
                    or any(_txt(operand, tag) for tag in ("LeftParenthesisGroup", "RightParenthesisGroup"))
                    or _txt(operand, "LogicalNot").lower() == "true"):
                simple_expressions = False
            if step_type == "continue" and kind != "rounding" and operator in {"", "store"}:
                simple_expressions = False
            if kind == "ratetable" and table:
                tables[table].append(label)
                factors = [_txt(column, "ColumnName") for column in
                           operand.findall("ReturnFactorColumns/CalcStepDefinitionRateFactor")]
                if any(factors):
                    rendered += f" → {', '.join(filter(None, factors))}"
            elif kind == "ratefunc" and function:
                functions[function].append(label)
            elif kind in CALL_TYPES:
                simple_expressions = False
                target = operand.find("CalcRoutineDefinition")
                target_id = target.get("public-id", "") if target is not None else ""
                code = _txt(operand, "RoutineCode") or _txt(operand, "CalcRoutineCode")
                resolved = resolved_by_code.get(code.casefold()) if code else resolved_by_id.get(target_id)
                if resolved:
                    calls[resolved].append(label)
                    rendered = f"routine call {resolved}"
                else:
                    issues.append(f"{label} has an unresolved routine call target ({code or target_id or 'missing target'}).")
            elif kind not in KNOWN_OPERANDS or kind in {"ratefunc", "ratetable"}:
                simple_expressions = False
                issues.append(f"{label} has an unresolved operand ({kind or 'missing operand type'}).")
            shown.append(f"{operator + ' ' if operator else ''}{rendered}")
            args = operand.findall("ArgumentSources/CalcStepDefinitionArgument")
            for node in [operand, *args]:
                source_kind = _txt(node, "OperandType")
                if source_kind == "inscope" and _txt(node, "InScopeParam"):
                    reads.add(".".join(filter(None, (_txt(node, "InScopeParam"), _txt(node, "InScopeValue")))))
                if source_kind == "localvar" and _txt(node, "VariableName"):
                    reads_local.add(_txt(node, "VariableName"))
                if source_kind in {"constant", "inscope", "localvar"} and _render_operand(node) == "?":
                    issues.append(f"{label} has a missing {source_kind} expression.")
            for arg in args:
                if not _txt(arg, "OperandType"):
                    issues.append(f"{label} exports the `{_txt(arg, 'Parameter') or 'unnamed'}` argument without a source expression.")
        if step_type == "assignment" and (not shown or not destination):
            simple_expressions = False
            issues.append(f"{label} is missing an assignment target or operand.")
        excerpt = f"{step_type or 'unspecified step'}{f' to {destination}' if destination else ''}"
        if shown:
            excerpt += " | " + " | ".join(shown)
        citations.append(citation(detail, f"{location}, {label} ({step.get('public-id', 'no ID')})", "rating_routine_step", excerpt))

    references = {ref["code"]: ref for ref in routine["references"]}
    lines = [f"### {parsed.name}", "#### Direct dependencies"]
    for code, step_labels in tables.items():
        ref = references.get(code, {})
        name = f" ({ref['name']})" if ref.get("name") and ref["name"] != code else ""
        status = "" if ref.get("resolved") else " The table definition could not be resolved in this book."
        lines.append(f"- Rate table `{code}`{name} [{', '.join(step_labels)}].{status}")
    if not tables:
        lines.append("- No direct rate-table reference is present in the exported operands.")
    if calls:
        lines.extend(f"- Routine `{code}` [{', '.join(labels)}]." for code, labels in calls.items())
    else:
        lines.append("- No direct routine invocation can be verified from the exported steps.")
    for name, labels in functions.items():
        lines.append(f"- Rate function `{name}` [{', '.join(labels)}], exported as a function operand.")
    lines.append("\nA table used by multiple routines is a shared table reference. A direct routine call requires its own exported call evidence.")

    def names(values):
        return ", ".join(f"`{value}`" for value in sorted(values)) or "None shown"

    in_scope = {ref.split(".", 1)[0] for ref in reads | writes}
    used_parameters = [code for code in parsed.parameters if code in in_scope]
    lines += ["\n#### Inputs and variables",
              f"- Referenced input parameters: {names(used_parameters)}.",
              f"- Local variables assigned: {names(locals_)}.",
              f"- Exported property reads: {names(reads)}.",
              f"- Exported property writes: {names(writes)}."]
    if parsed.parameter_set:
        description = ", ".join(f"{key} ({parsed.parameters[key] or 'type unspecified'})" for key in used_parameters)
        if parsed.includes_cost and "costdata" in in_scope:
            lines.append("- The parameter set includes cost data. The steps reference `costdata`.")
        citations.insert(0, citation(detail, f"CalcRoutineParameterSet {parsed.parameter_set}",
                                     "routine_parameter_set", description or "No declared parameters are used by these steps."))
    else:
        lines.append("- The input parameter declarations could not be verified from this export.")
    unused = locals_ - reads_local
    if unused:
        lines.append(f"- No exported operand reads {names(unused)}. The export provides no evidence that these assignments affect later calculations.")

    lines.append("\n#### Exported calculation")
    if simple_expressions and parsed.lines:
        lines.extend(["```", *parsed.lines, "```"])
    else:
        lines.append("See the cited operands in export order. A complete expression or execution path could not be verified.")
    if issues:
        lines.append("\n#### Unresolved in the export")
        lines.extend(f"- {issue}" for issue in dict.fromkeys(issues))
    return {"kind": "routine_evidence", "answer": "\n".join(lines), "citations": citations,
            "note": "The expressions describe the XML export. Runtime execution and rating results are unverified."}
