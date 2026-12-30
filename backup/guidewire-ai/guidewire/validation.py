"""Source-backed rating scenarios and read-only validation."""
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal

import httpx
from fastapi import HTTPException
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field

from .change_impact import compare_editions, dependencies, inspect_gosu, load_book, rows_for_tables, source, tables_by_code
from .models import ModelUnavailable
from .parsers import tag
from .ratebook_sync import destination_url
from .rating import child, export_members, ref, table_columns, value


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    edition: int = Field(gt=0)
    comparison: int | None = Field(None, gt=0)
    target: Literal['destination'] | None = None
    receipt: str | None = Field(None, pattern=r'^[a-f0-9]{64}$')


def destination_get(path):
    try:
        response = httpx.get(destination_url() + path, timeout=8, trust_env=False, follow_redirects=False)
        response.raise_for_status()
        return response
    except (httpx.HTTPError, RuntimeError) as error:
        raise HTTPException(503, 'The saved destination export is unavailable.') from error


def baseline(book, receipt):
    if not receipt:
        raise HTTPException(422, 'Select a received export as the target baseline.')
    record = book[0]
    registry = destination_get('/api/ratebooks').json()['items']
    item = next((item for item in registry if item['id'] == receipt), None)
    if not item or any(item[key] != record[key] for key in ('name','product','jurisdiction')):
        raise HTTPException(422, 'Select a received export for the same ratebook, product, and jurisdiction.')
    try:
        root = etree.fromstring(destination_get('/api/ratebooks/' + receipt + '/xml').content,
                                etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    except etree.XMLSyntaxError as error:
        raise HTTPException(422, 'The received export is not readable XML.') from error
    books = [node for node in root.iter() if tag(node) == 'RateBook' and len(node)]
    if len(books) != 1:
        raise HTTPException(422, 'The received export needs to identify a single ratebook.')
    return dict(item, file_id=None, line=books[0].sourceline), root.getroottree(), books[0]


def row_source(record, row):
    return dict(source(record), line=row['line'])


def table_data(book):
    record, tree, node = book
    tables = tables_by_code(tree, node)
    rows = rows_for_tables(tree, tables, tables)
    for key, items in tables.items():
        for name, table, definition in items:
            yield key, name, table, definition, rows[table.get('public-id')], len(items)


def range_pairs(definition):
    operations = child(definition, 'MatchOps')
    for operation in operations if operations is not None else ():
        if 'RangeMatchOpDef' not in ref(operation, 'MatchOpDefinition'):
            continue
        params = child(operation, 'Params')
        columns = [item for item in params if tag(item) == 'RateTableColumn'] if params is not None else []
        if len(columns) == 2:
            yield tuple({'name':value(item,'ColumnName'), 'physical':value(item,'PhysicalColumnName'),
                         'type':value(item,'ColumnType')} for item in columns)


def findings(db, settings, book, target):
    record = book[0]
    issues = []
    catalog = {}
    def add(severity, name, message, *refs):
        issues.append(dict(severity=severity, record=name, message=message, sources=list(refs)))
    mappings = settings.impact_mappings.get(target, {})
    for key, name, table, definition, rows, count in table_data(book):
        catalog[key] = count
        if count > 1:
            add('Error', name, 'More than one table uses this table code.', source(record, table))
        if definition is None:
            add('Error', name, 'Table definition is missing.', source(record, table))
        if ref(table, 'BasedOnTable'):
            add('Warning', name, 'Inherited rows require the based-on export to validate effective lookups.', source(record, table))
        columns = table_columns(definition)
        params = [column for column in columns if column['role'] == 'Parameter']
        ranges = list(range_pairs(definition))
        groups = defaultdict(list)
        for row in rows:
            values = row['values']
            required = [column for column in columns if column['role'] == 'Factor']
            for low, high in ranges:
                if bool(values.get(low['physical'])) != bool(values.get(high['physical'])):
                    required.extend((low, high))
            missing = [column['name'] for column in required if not values.get(column['physical'])]
            if missing:
                add('Error', name, 'Missing exported values: ' + ', '.join(missing), row_source(record, row))
            if definition is not None:
                groups[tuple(values.get(column['physical']) for column in params)].append(row)
        for group in groups.values():
            if len(group) > 1:
                add('Error', name, f'{len(group)} exported rows share a lookup key.', *(row_source(record, row) for row in group))
        if target and name not in mappings:
            add('Warning', name, 'No saved destination table mapping.', source(record, table))
        elif target:
            mapping = mappings[name]
            missing = {column['name'] for column in columns} - mapping.fields.keys()
            if missing:
                add('Warning', name, 'No destination mapping for ' + ', '.join(sorted(missing)), source(record, table))
    # Include references absent from the edition as candidates so they can be reported.
    table_codes = {
        operand.text.strip()
        for routine in export_members(book[1].getroot(), book[2], {'CalcRoutineDefinition','RateRoutine'})
        for operand in routine.iter() if tag(operand) == 'TableCode' and operand.text and operand.text.strip()
    }
    candidates = [{'table': name} for name in sorted(table_codes | set(catalog))]
    affected, pending = dependencies([book], candidates or [{'table': ''}])
    for entry in affected:
        if catalog.get(entry['table'].casefold()) != 1:
            add('Warning', entry['routine'], 'Unresolved table reference: ' + entry['table'], *entry['sources'])
    for entry in inspect_gosu(db, settings, pending, candidates, affected):
        add('Warning', entry['routine'], entry['subject'] + ' — ' + entry['reason'], *entry['sources'])
    return issues


def scenarios(db, settings, model, book, changes):
    record = book[0]
    data = sorted(table_data(book), key=lambda item: item[0])
    candidates = [{'table': item[1]} for item in data]
    affected, pending = dependencies([book], candidates)
    inspect_gosu(db, settings, pending, candidates, affected)
    routines = defaultdict(list)
    for entry in affected:
        routines[entry['table'].casefold()].append(entry)
    changed = {change['table'].casefold(): {
        row['line'] for row in change['rows']['added']
    } | {row['after']['line'] for row in change['rows']['updated']} for change in changes}
    cases = []
    prioritized = sorted(data, key=lambda item: (item[0] not in changed, not bool(routines[item[0]]), item[0]))
    for key, name, table, definition, rows, count in prioritized:
        if definition is None or count != 1:
            continue
        columns = table_columns(definition)
        params = [column for column in columns if column['role'] == 'Parameter']
        factors = [column for column in columns if column['role'] == 'Factor']
        if not params or not factors:
            continue
        def fields(row, columns):
            return {column['name']: row['values'][column['physical']] for column in columns
                    if column['physical'] in row['values']}
        def row_key(row):
            return tuple(row['values'].get(column['physical']) for column in params)
        counts = Counter(map(row_key, rows))
        usable = [row for row in rows if fields(row, params) and len(fields(row, factors)) == len(factors)]
        row = min(usable, key=lambda row: (row['line'] not in changed.get(key, ()),
                                           -len(fields(row, params)), row['line']), default=None)
        if not row:
            continue
        inputs = fields(row, params)
        expected = fields(row, factors)
        linked = routines[key]
        coverage = {column: text for column, text in inputs.items() if 'cov' in column.casefold()}
        refs = [row_source(record, row)] + [ref for entry in linked[:3] for ref in entry['sources']]
        exact = [column for column in params if column['match'].split(':')[-1] == 'ExactMatchOpDef']
        verified = len(exact) == len(params) == len(inputs) and counts[row_key(row)] == 1 and not ref(table, 'BasedOnTable')
        base = dict(table=name, coverage=coverage, routines=sorted({entry['routine'] for entry in linked}),
                    sources=refs, affected=row['line'] in changed.get(key, ()))
        test_inputs = {column['name']: inputs.get(column['name'], '(blank in export)') for column in params}
        applicable_bounds = [(low, high) for low, high in range_pairs(definition)
                             if low['name'] in inputs and high['name'] in inputs]
        for low, high in applicable_bounds:
            test_inputs.pop(low['name'])
            test_inputs.pop(high['name'])
            lower, upper = inputs[low['name']], inputs[high['name']]
            entry = lower
            try:
                start, end = Decimal(lower), Decimal(upper)
                midpoint = (start + end) / 2
                if low['type'].casefold() in {'integer', 'long'}:
                    midpoint = midpoint // 1
                if start <= midpoint < end:
                    entry = format(midpoint, 'f')
            except InvalidOperation:
                pass
            test_inputs[low['name'] + ' / ' + high['name']] = entry
        cases.append(dict(base, name='Exact lookup' if verified else 'Exported row lookup',
                          why='Check the factor used for these exported inputs.',
                          inputs=test_inputs, expected=expected, verified=verified, check=(
                              'Compare the looked-up factor with the exported value.' if verified else
                              'Run the selected edition in the rating engine and confirm row selection and the returned factor. '
                              'The values shown are the exported row factors. A final premium requires executing the routine.')))
        if applicable_bounds:
            low, high = applicable_bounds[0]
            boundary = dict(test_inputs)
            boundary[low['name'] + ' / ' + high['name']] = inputs[high['name']]
            cases.append(dict(base, name='Upper range boundary', why='Check which row owns the boundary.',
                              inputs=boundary, expected={}, verified=False,
                              check='Run a rating trace at this boundary and inspect the selected row and factor.'))
        string_key = next((column for column in reversed(exact)
                           if column['type'].casefold() == 'string' and column['name'] in inputs), None)
        if string_key:
            missing = dict(test_inputs)
            absent = '__missing_lookup_key__'
            present = {item['values'].get(string_key['physical']) for item in rows}
            while absent in present:
                absent += '_'
            missing[string_key['name']] = absent
            cases.append(dict(base, name='Missing lookup key', why='Check fallback behavior for a key absent from the export.',
                              inputs=missing, expected={}, verified=False,
                              check='Run a rating trace with these inputs to determine whether a default row, an inherited row, or an error is returned.'))
        if len(cases) >= 15:
            break
    try:
        effective = date.fromisoformat(record['effective'][:10])
    except ValueError:
        effective = None
    if effective and cases:
        lookup = next((case for case in cases if case['affected'] and case['expected']), cases[0])
        cases.append(dict(lookup, name='Effective-date transition',
                          why='Check which edition is selected across its effective date.',
                          inputs=dict(lookup['inputs'], **{'Effective dates': f'{effective - timedelta(days=1)} and {effective}'}),
                          verified=False, check='Run both dates with the same inputs and confirm edition selection and the selected factor. '
                          'The expectation shown is the proposed export row factor. Confirm the prior edition and policy dates in the rating engine.',
                          sources=lookup['sources'] + [source(record)]))
    for index, case in enumerate(cases):
        case['id'] = index + 1
    if not cases or model is None:
        return {'items': cases, 'planner': 'export'}
    # Ollama may prioritize cases. The backend owns the inputs, values and evidence.
    try:
        raw, _ = model.chat('quick_document' if settings.ollama.get('quick_document') else 'reasoning', [
            {'role': 'system', 'content': 'Prioritize rating test cases by risk. Preserve changed rows first. Return only an object with an order array of supplied integer IDs.'},
            {'role': 'user', 'content': json.dumps([{k: case[k] for k in ('id','name','table','affected')} for case in cases])},
        ], schema={'type':'object','properties':{'order':{'type':'array','items':{'type':'integer'}}},
                   'required':['order']}, num_predict=120, wait_for_slot=1, request_timeout=6)
        order = json.loads(raw)['order']
        if type(order) is list and all(type(item) is int for item in order) and sorted(order) == list(range(1, len(cases)+1)):
            ranks = {item: index for index, item in enumerate(order)}
            return {'items': sorted(cases, key=lambda case: (not case['affected'], ranks[case['id']])), 'planner':'ollama'}
    except (ModelUnavailable, httpx.HTTPError, ValueError, KeyError, TypeError, TimeoutError):
        pass
    return {'items': cases, 'planner': 'export'}


def dry_run(settings, proposed, receipt):
    registry = settings.impact_mappings.get('destination', {})
    if not registry:
        raise HTTPException(422, 'Configure saved destination table and field mappings to enable a dry run.')
    previous = baseline(proposed, receipt)
    changes, unresolved, _ = compare_editions(previous, proposed, '', '', full_rows=True)
    gaps = [{'table': entry['subject'], 'reason': entry['reason'], 'sources': entry['sources']}
            for entry in unresolved]
    operations = []
    skipped = []
    ambiguous = set()
    for book in (previous, proposed):
        for _, name, _, definition, rows, _ in table_data(book):
            params = [column['physical'] for column in table_columns(definition) if column['role'] == 'Parameter']
            keys = Counter(tuple(row['values'].get(column) for column in params) for row in rows)
            if definition is None or any(count > 1 for count in keys.values()):
                ambiguous.add(name.casefold())
    seen_target_tables = Counter(mapping.destination_table for mapping in registry.values())
    for change in changes:
        name = change['table']
        mapping = registry.get(name)
        reason = ''
        sources = [ref for ref in (change['source'], change['proposed']) if ref]
        if not mapping:
            reason = 'No saved destination table mapping.'
        elif seen_target_tables[mapping.destination_table] != 1:
            reason = 'Multiple source tables map to this destination table.'
        elif name.casefold() in ambiguous:
            reason = 'A table has missing definitions or duplicate lookup keys.'
        elif any(change['based_on'].values()) or change['warning']:
            reason = change['warning'] or 'Inherited rows require the based-on export.'
        elif change['schema_changed'] and change['table_change'] == 'modified':
            reason = 'Table definition changed. Review the target schema before applying row operations.'
        if reason:
            gaps.append(dict(table=name, reason=reason, sources=sources))
        for operation, rows in change['rows'].items():
            for item in rows:
                before = item['before'] if operation == 'updated' else item if operation == 'removed' else None
                after = item['after'] if operation == 'updated' else item if operation == 'added' else None
                old_values = before['values'] if before else {}
                new_values = after['values'] if after else {}
                missing = (old_values.keys() | new_values.keys()) - mapping.fields.keys() if mapping else set()
                row_refs = ([row_source(previous[0], before)] if before else []) + (
                    [row_source(proposed[0], after)] if after else [])
                if reason or missing:
                    skipped.append(dict(table=name, operation=operation, before=old_values, after=new_values,
                                        reason=reason or 'Unmapped fields: ' + ', '.join(sorted(missing)), sources=row_refs))
                    continue
                operations.append(dict(table=mapping.destination_table, operation=operation,
                                       before={mapping.fields[key]: value for key, value in old_values.items()},
                                       after={mapping.fields[key]: value for key, value in new_values.items()},
                                       sources=row_refs))
    return dict(baseline=previous[0]['edition'], operations=operations, skipped=skipped, gaps=gaps)


def execute_samples(db, settings, book):
    cases = scenarios(db, settings, None, book, [])['items']
    tables = {name: (definition, rows, table) for _, name, table, definition, rows, count in table_data(book)
              if count == 1}
    results = []
    for case in cases:
        definition, rows, table = tables[case['table']]
        actual, matches = {}, []
        result = 'Needs Verification'
        note = 'A PolicyCenter rating trace is needed for this scenario.'
        columns = table_columns(definition)
        params = [column for column in columns if column['role'] == 'Parameter']
        exact = [column for column in params if column['match'].split(':')[-1] == 'ExactMatchOpDef']
        ranges = list(range_pairs(definition))
        supported = len(exact) + 2 * len(ranges) == len(params) and all(
            column['match'].split(':')[-1] in {'ExactMatchOpDef', 'RangeMatchOpDefMaxExcl'} for column in params)
        if supported and not ref(table, 'BasedOnTable') and case['name'] != 'Effective-date transition':
            def matches_input(row):
                values = row['values']
                for column in exact:
                    entered = case['inputs'][column['name']]
                    expected = values.get(column['physical'])
                    if entered == '(blank in export)':
                        entered = None
                    if entered != expected:
                        return False
                for low, high in ranges:
                    try:
                        entered = Decimal(case['inputs'][low['name'] + ' / ' + high['name']])
                        if not Decimal(values[low['physical']]) <= entered < Decimal(values[high['physical']]):
                            return False
                    except (KeyError, InvalidOperation):
                        return False
                return True
            matches = [row for row in rows if matches_input(row)]
            if len(matches) == 1:
                row = matches[0]
                actual = {column['name']:row['values'][column['physical']] for column in columns
                          if column['role'] == 'Factor' and column['physical'] in row['values']}
                if case['expected'] and actual:
                    result = 'Pass' if actual == case['expected'] else 'Fail'
                    note = 'Compared the simulated table factor with the cited export row.'
                else:
                    note = 'Found an exported row. Confirm the expected result in a PolicyCenter rating trace.'
            elif matches:
                note = 'Multiple exported rows matched. Confirm lookup precedence in PolicyCenter.'
            else:
                note = 'No direct export row matched. Confirm fallback behavior in PolicyCenter.'
        results.append(dict(case, actual=actual, result=result, execution_note=note,
                            actual_sources=[row_source(book[0], row) for row in matches[:1]]))
    return {'items':results}
