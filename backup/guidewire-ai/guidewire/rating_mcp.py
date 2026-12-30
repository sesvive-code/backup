"""Read-only MCP tools for the indexed Guidewire repository."""
import json
from typing import Literal

from mcp.server.fastmcp import FastMCP

from .config import Settings
from .db import connect
from .intelligence import FACT, retrieval
from .models import Ollama
from .rating import analyze, compare_books, compare_tables, export_members, routine_detail, source_export, table


def describe_step(step):
    fields = step['fields']
    target = fields.get('StoreLocation') or '.'.join(
        fields[key] for key in ('InScopeParam', 'InScopeValue') if fields.get(key))
    descriptions = []
    for operand in step['operands']:
        item = operand['fields']
        member = '.'.join(item[key] for key in ('InScopeParam', 'InScopeValue') if item.get(key))
        if item.get('TableCode'):
            description = f"Looks up a value in the {item['TableCode']} rate table."
        elif item.get('FunctionName'):
            description = f"Calls the exported function {item['FunctionName']}."
        elif member:
            description = f"Reads {member}."
        elif item.get('ConstantValue'):
            description = f"Uses the constant {item['ConstantValue']}."
        else:
            continue
        operator = item.get('OperatorType')
        if operator and operator != 'store':
            description += f" Exported operator is {operator}."
        descriptions.append(description)
    heading = 'Step ' + fields.get('SortOrder', '?')
    if target:
        heading += ' | ' + target
    if fields.get('StepType') == 'assignment' and target:
        descriptions.append(f"Stores the result in {target}.")
    if not descriptions:
        descriptions.append(f"Review the exported {fields.get('StepType') or 'routine'} step and its operands.")
    return {'title': heading, 'description': ' '.join(dict.fromkeys(descriptions))}


def describe_table(name, detail):
    if not detail['definition_found']:
        return f'The export references `{name}`, but its definition is missing. The definition is needed to identify the inputs and factors.'
    exact, ranges, other, factors = [], [], [], []
    for column in detail['columns']:
        label = column['name'] or column['physical'] or 'unnamed column'
        if column['role'] == 'Parameter':
            operation = column['match'].rsplit(':', 1)[-1]
            if operation in {'ExactMatchOpDef', 'exact'}:
                exact.append(f'`{label}`')
            elif operation == 'RangeMatchOpDefMaxExcl':
                ranges.append(f'`{label}`')
            else:
                detail_text = f' uses `{operation}`' if operation else ' has no match rule listed in the export'
                other.append(f'`{label}`{detail_text}.')
        else:
            factors.append(f'`{label}`')

    matching = []
    if exact:
        matching.append(f"A row matches only if its values for {', '.join(exact)} equal the corresponding inputs.")
    if ranges:
        matching.append(f"The range columns ({', '.join(ranges)}) define bounds. The input can equal the lower bound and must be below the upper bound.")
    matching.extend(other)
    if not matching:
        matching.append('The definition lists no matching input columns.')
    output = (f"The lookup returns {', '.join(factors)} from the matching row."
              if factors else 'The definition lists no factor columns to return.')
    return f"### How `{name}` selects a row\n\n{' '.join(matching)}\n\n### What the lookup returns\n\n{output}"


def create_server(settings, model):
    server = FastMCP('guidewire-rating', log_level='WARNING')

    def lookup(db, kind, identifier, book_id):
        row = db.execute(FACT + """
            JOIN facts b ON b.file_id=a.file_id AND b.location=a.parent AND b.kind='book'
            WHERE a.kind=? AND a.id=? AND b.id=?
        """, (kind, identifier, book_id)).fetchone()
        if row is None and kind == 'routine':
            book = db.execute(FACT + " WHERE a.kind='book' AND a.id=?", (book_id,)).fetchone()
            routine = db.execute(FACT + " WHERE a.kind='routine' AND a.id=?", (identifier,)).fetchone()
            if book and routine and book['file_id']==routine['file_id'] and routine['public_id']:
                tree = source_export(db,settings,book)
                node = tree.find(book['location'])
                if node is not None and tree.find(routine['location']) in export_members(
                    tree.getroot(),node,{'CalcRoutineDefinition','RateRoutine'}
                ):
                    row = routine
        if row is None:
            raise ValueError(f'The {kind} is not indexed in the selected Rate Book.')
        return row

    def source(record, line, content):
        return {'project': record['project'], 'path': record['path'], 'kind': 'ratebook',
                'symbol': record['name'], 'location': f'XML line {line}',
                'file_id': record['file_id'], 'line': line,
                'text': json.dumps(content, ensure_ascii=False)[:2400]}

    @server.tool()
    def find_book_items(book_id: int, kind: Literal['routine', 'table'], name: str = '') -> list[dict]:
        """Find indexed routine or table IDs by exact name within this Rate Book. Omit name to list items."""
        with connect(settings) as db:
            rows = db.execute("""SELECT a.id,a.name,a.line FROM facts a
                JOIN facts b ON b.file_id=a.file_id AND b.location=a.parent AND b.kind='book'
                WHERE a.kind=? AND b.id=? AND (?='' OR lower(a.name)=lower(?))
                ORDER BY a.name,a.id LIMIT 12""", (kind, book_id, name[:250], name[:250])).fetchall()
        return [dict(row) for row in rows]

    @server.tool()
    def get_routine_details(book_id: int, routine_id: int, xml_line: int | None = None) -> list[dict]:
        """Read exported routine steps and argument mappings. Supply an XML step or operand line to focus."""
        with connect(settings) as db:
            record = lookup(db, 'routine', routine_id, book_id)
            detail = routine_detail(db, settings, routine_id, allow_gosu_failure=True)
        steps = detail['steps']
        if xml_line is not None:
            steps = [step for step in steps if step['line'] == xml_line
                     or any(operand['line'] == xml_line for operand in step['operands'])]
            if not steps:
                raise ValueError('The XML line does not identify a step or operand in this routine.')
        evidence = []
        for step in steps[:3]:
            table_codes = [fields['TableCode'] for fields in
                           [step['fields'], *(operand['fields'] for operand in step['operands'])]
                           if fields.get('TableCode')]
            item = source(record, xml_line or step['line'],
                          {'parameter_set': detail['parameter_set'], 'exported_step_count': len(detail['steps']),
                           'scope': 'Selected step' if xml_line is not None else 'First three exported steps',
                           **step})
            evidence.append(dict(item, table_codes=list(dict.fromkeys(table_codes))[:2], finding=describe_step(step)))
        return evidence or [source(record, record['line'],
                                   {'steps': [], 'parameter_set': detail['parameter_set']})]

    @server.tool()
    def resolve_gosu_function(book_id: int, routine_id: int, xml_line: int | None = None) -> list[dict]:
        """Match exported functions in the routine or focused step to indexed Gosu declarations."""
        with connect(settings) as db:
            lookup(db, 'routine', routine_id, book_id)
            detail = routine_detail(db, settings, routine_id, allow_gosu_failure=True)
        if detail['gosu_error']:
            raise ValueError(detail['gosu_error'])
        lines = {xml_line}
        if xml_line is not None:
            lines.update(operand['line'] for step in detail['steps'] if step['line'] == xml_line
                         for operand in step['operands'])
        return [
            {'project': match['project'], 'path': match['path'], 'kind': 'code', 'symbol': match['symbol'],
             'location': excerpt['location'], 'file_id': match['file_id'], 'line': match['line'],
             'text': (f"Exported signature {function['signature']} at XML lines "
                      f"{function['xml_lines']}. Runtime binding is unverified.\n{excerpt['body']}")[:2400]}
            for function in detail['gosu'] if xml_line is None or lines.intersection(function['xml_lines'])
            for match in function['matches'] for excerpt in match['excerpts'][:1]
        ][:4]

    @server.tool()
    def get_rate_table(book_id: int, table_id: int) -> list[dict]:
        """Read the selected table's columns, match operations, row sample, and based-on reference."""
        with connect(settings) as db:
            record = lookup(db, 'table', table_id, book_id)
            detail = analyze(table(db, settings, table_id), limit=3)
        fields = ('row_count', 'based_on', 'definition_found', 'definition_line', 'columns', 'statistics', 'rows')
        item = source(record, record['line'], {key: detail[key] for key in fields})
        return [dict(item, table_description=describe_table(record['name'], detail))]

    @server.tool()
    def retrieve_knowledge(query: str) -> list[dict]:
        """Search indexed documentation for background. Results do not establish edition-specific behavior."""
        with connect(settings) as db:
            sources, _ = retrieval(db, settings, query[:1000], {'kind': 'document'}, model, limit=3)
        return sources

    @server.tool()
    def compare_rating_editions(kind: Literal['books', 'tables'], left: int, right: int) -> list[dict]:
        """Compute differences for two explicitly selected Rate Books or Rate Tables."""
        with connect(settings) as db:
            if kind == 'books':
                result = compare_books(db, left, right)
                records = [result[side] for side in ('left', 'right')]
                changes = {key: {'count': len(result[key]), 'samples': result[key][:8]}
                           for key in ('added', 'removed', 'metadata_changed')}
            else:
                result = compare_tables(table(db, settings, left), table(db, settings, right))
                records = [result[side]['table'] for side in ('left', 'right')]
                changes = {key: {'count': len(result[key]), 'samples': result[key][:5]}
                           for key in ('added_columns', 'removed_columns', 'changed_columns')}
                for key in ('added_rows', 'removed_rows'):
                    changes[key] = {'count': result[key]['count'], 'samples': result[key]['samples'][:1]}
                changes['exported_row_counts'] = [result[side]['row_count'] for side in ('left', 'right')]
        baseline, comparison = records
        return [
            source(baseline, baseline['line'],
                   {'baseline': baseline['name'], 'edition': baseline['edition'], 'scope': result['scope'],
                    'changes_against_selected_comparison': changes}),
            source(comparison, comparison['line'],
                   {'comparison': comparison['name'], 'edition': comparison['edition']}),
        ]

    return server


def main():
    settings = Settings.load()
    model = Ollama(settings)
    try:
        create_server(settings, model).run(transport='stdio')
    finally:
        model.close()


if __name__ == '__main__':
    main()
