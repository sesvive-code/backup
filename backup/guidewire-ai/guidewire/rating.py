"""Rate table inspection and exact exported-row comparisons."""
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
import json
import re

from fastapi import HTTPException
from lxml import etree

from .intelligence import FACT, payload
from .parsers import leaves, tag
from . import gosu_postgres
from .db import dataset_id


def child(node, name):
    return next((item for item in node if tag(item) == name), None) if node is not None else None


def value(node, name):
    item = child(node, name)
    return (item.text or '').strip() if item is not None else ''


def ref(node, name):
    item = child(node, name)
    return item.get('public-id', '') if item is not None else ''


def export_members(root, book, tags):
    definitions = {node.get('public-id'):node for node in root.iter()
                   if tag(node) in tags and len(node) and node.get('public-id')}
    members = {}
    for node in book.iter():
        if tag(node) in tags:
            member = node if len(node) else definitions.get(node.get('public-id'))
            if member is not None:
                members[member] = None
    return list(members)


@lru_cache(maxsize=8)
def export(path, modified, size):
    return etree.parse(path, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))


def source_export(db, settings, record):
    file = db.execute('SELECT * FROM files WHERE id=?',(record['file_id'],)).fetchone()
    root = settings.sources.get(record['project'])
    if root is None or file['root'] != str(root):
        raise HTTPException(409,'Refresh the index for this source configuration')
    path = root / record['path']
    try:
        stat = path.stat()
        if not path.resolve().is_relative_to(root.resolve()) or (stat.st_mtime_ns,stat.st_size) != (file['modified'],file['size']):
            raise HTTPException(409,'Source changed. Refresh the index before analyzing it.')
        return export(path,stat.st_mtime_ns,stat.st_size)
    except (OSError,etree.XMLSyntaxError) as exc:
        raise HTTPException(409,'The indexed XML export could not be opened') from exc


def book_insights(db, settings, identifier):
    book = db.execute(FACT + " WHERE a.kind='book' AND a.id=?", (identifier,)).fetchone()
    if book is None:
        raise HTTPException(404,'Rate Book not found')
    tree = source_export(db,settings,book)
    root = tree.getroot()
    counts = Counter(ref(node,'RateTable') for node in root if tag(node).endswith('RateFactorRow'))
    tables = {item['location']:dict(item) | {'rows':counts[item['public_id']]} for item in db.execute(
        "SELECT id,name,public_id,location,line FROM facts WHERE file_id=? AND parent=? AND kind='table'",
        (book['file_id'],book['location']))}
    routines = {item['location']:dict(item) | {'tables':[]} for item in db.execute(
        "SELECT id,name,location,line FROM facts WHERE file_id=? AND parent=? AND kind='routine'",(book['file_id'],book['location']))}
    definitions = {node.get('public-id') for node in root if tag(node)=='RateTableDefinition'}
    book_node = tree.find(book['location'])
    if book_node is None:
        raise HTTPException(409,'The indexed Rate Book no longer resolves')
    for node in export_members(root,book_node,{'CalcRoutineDefinition','RateRoutine'}):
        public_id = node.get('public-id')
        if not public_id:
            continue
        matches = db.execute('SELECT id,name,location,line FROM facts WHERE file_id=? AND public_id=? AND kind=\'routine\' LIMIT 2',
                             (book['file_id'],public_id)).fetchall()
        if len(matches)==1:
            item = matches[0]
            routines.setdefault(item['location'],dict(item) | {'tables':[]})
    for item in export_members(root,book_node,{'RateTable'}):
        location = tree.getelementpath(item)
        if location not in tables:
            row = db.execute("""SELECT id,name,public_id,location,line FROM facts
                                WHERE file_id=? AND kind='table' AND location=?""",
                             (book['file_id'],location)).fetchone()
            if row is None:
                continue
            tables[location] = dict(row) | {'rows':counts[row['public_id']]}
        member = tables[location]
        member.update(based_on=ref(item,'BasedOnTable'),definition_found=ref(item,'Definition') in definitions,
                      line=item.sourceline)
    tables = list(tables.values())
    by_name = {item['name'].casefold():item for item in tables}
    for edge in db.execute("SELECT owner,target,line FROM refs WHERE file_id=? AND kind='table' AND relation='TableCode'",(book['file_id'],)):
        owner = edge['owner']
        while owner and owner not in routines:
            owner = owner.rpartition('/')[0]
        if owner and not any(item['name']==edge['target'] for item in routines[owner]['tables']):
            target = by_name.get(edge['target'].casefold())
            routines[owner]['tables'].append({'name':edge['target'],'line':edge['line'],
                                               'id':target['id'] if target else None})
    return {'tables':sorted(tables,key=lambda row:(-row['rows'],row['name'])),
            'routines':list(routines.values()),'row_count':sum(item['rows'] for item in tables),
            'metadata':leaves(book_node),
            'review':{'based_on':sum(bool(item.get('based_on')) for item in tables),
                      'no_direct_rows':sum(item['rows']==0 for item in tables),
                      'missing_definition':sum(item.get('definition_found') is False for item in tables),
                      'unresolved_references':sum(not item['id'] for routine in routines.values() for item in routine['tables'])}}


def routine_steps(node):
    def ordered(parent, name, order):
        def sort_key(item):
            index = value(item,order)
            return int(index) if index.isdigit() else item.sourceline
        return sorted((item for item in parent if tag(item)==name),key=sort_key) if parent is not None else []
    steps = []
    for step in ordered(child(node,'Steps'),'CalcStepDefinition','SortOrder'):
        operands = []
        for operand in ordered(child(step,'Operands'),'CalcStepDefinitionOperand','OperandOrder'):
            operands.append({'line':operand.sourceline,'fields':leaves(operand),
                             'arguments':[leaves(arg) for arg in (child(operand,'ArgumentSources')
                                          if child(operand,'ArgumentSources') is not None else ())]})
        steps.append({'line':step.sourceline,'fields':leaves(step),'operands':operands})
    return steps


def routine_detail(db, settings, identifier, *, allow_gosu_failure=False):
    record = db.execute(FACT + " WHERE a.kind='routine' AND a.id=?",(identifier,)).fetchone()
    if record is None:
        raise HTTPException(404,'Rate Routine not found')
    tree = source_export(db,settings,record)
    node = tree.find(record['location'])
    if node is None:
        raise HTTPException(409,'The indexed routine no longer resolves')
    steps = routine_steps(node)
    parameter = ref(node,'ParameterSet') or ref(node,'CalcRoutineParameterSet')
    functions = {}
    for step in steps:
        for operand in step['operands']:
            if signature := operand['fields'].get('FunctionName'):
                functions.setdefault(signature,[]).append(operand['line'])
    gosu, gosu_error, backend = lookup_gosu(db, settings, functions, allow_gosu_failure=allow_gosu_failure)
    return {'routine':payload(record),'parameter_set':parameter,'steps':steps,
            'xml':etree.tostring(node,encoding='unicode',with_tail=False),
            'gosu':gosu,'gosu_error':gosu_error,'gosu_backend':backend}


def lookup_gosu(db, settings, functions, *, allow_gosu_failure=False):
    gosu_error = None
    use_snapshot = gosu_postgres.enabled()
    if functions and use_snapshot:
        try:
            dataset = dataset_id(settings)
            with gosu_postgres.postgres() as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT 1 FROM rating.gosu_snapshots WHERE dataset=%s',(dataset,))
                    if cursor.fetchone() is None:
                        raise ValueError('Snapshot missing')
                gosu = [gosu_function(db,signature,lines,connection,dataset) for signature,lines in functions.items()]
        except Exception as exc:
            gosu_error = 'PostgreSQL Gosu index unavailable. Verify the local connection and run the sync command.'
            if not allow_gosu_failure:
                raise HTTPException(503,gosu_error) from exc
            gosu = []
    else:
        gosu = [gosu_function(db,signature,lines) for signature,lines in functions.items()]
    return gosu, gosu_error, 'postgresql' if use_snapshot or getattr(db,'is_postgres',False) else 'sqlite'


def gosu_function(db, signature, lines, postgres=None, dataset=None):
    """Find Gosu declarations by the exported function name and parameter types."""
    result = {'signature':signature,'xml_lines':lines,'matches':[]}
    call = re.fullmatch(r'([\w.]+)\((.*)\)',signature)
    if not call:
        return result
    qualified, parameters = call.groups()
    owner, _, name = qualified.rpartition('.')

    def normalized(value):
        return re.sub(r'(?:\w+\.)+(?=\w)','',re.sub(r'\s+','',value))

    expected = [normalized(value) for value in parameters.split(',') if value.strip()]
    candidates = gosu_postgres.candidates(postgres,dataset,name) if postgres is not None else map(payload,db.execute(FACT + """
        WHERE a.kind='method' AND f.extension IN ('.gs','.gsx')
        AND (a.name=? OR substr(a.name,length(a.name)-length(?))='.'||?) ORDER BY f.path,a.line
    """,(name,name,name)))
    for method in candidates:
        attrs = method['attrs']
        simple_owner = method['name'].rpartition('.')[0]
        full_owner = '.'.join(filter(None,(attrs.get('package'),simple_owner)))
        if owner and owner not in {simple_owner,full_owner}:
            continue
        params = attrs.get('parameters','')
        actual = [normalized(part.partition(':')[2]) for part in params.split(',') if part.strip()]
        if expected != actual:
            continue
        excerpts = method['excerpts'] if postgres is not None else gosu_postgres.indexed_excerpts(db,method)
        result['matches'].append({'symbol':method['name'],'project':method['project'],'path':method['path'],
                                  'line':method['line'],'file_id':method.get('file_id'),'excerpts':excerpts})
    return result


def table_columns(definition):
    columns = []
    groups = [('Factor', '', child(definition, 'Factors'))]
    match_ops = child(definition, 'MatchOps')
    for operation in match_ops if match_ops is not None else ():
        groups.append(('Parameter', ref(operation, 'MatchOpDefinition'), child(operation, 'Params')))
    for role, match, group in groups:
        for item in group if group is not None else ():
            if tag(item) == 'RateTableColumn':
                columns.append({'role':role,'match':match,'name':value(item,'ColumnName'),
                                'type':value(item,'ColumnType'),'physical':value(item,'PhysicalColumnName'),
                                'scale':value(item,'ColumnScale'),'line':item.sourceline})
    return columns


def exported_table_rows(nodes, table_id):
    for item in nodes:
        if table_id and tag(item).endswith('RateFactorRow') and ref(item,'RateTable') == table_id:
            yield exported_factor_row(item)


def exported_factor_row(item):
    values = {tag(field):(field.text or '').strip() for field in item
              if tag(field) not in {'RateTable','RateBook'} and field.text and field.text.strip()}
    return {'line':item.sourceline,'values':values}


def table(db, settings, identifier):
    record = db.execute(FACT + " WHERE a.kind='table' AND a.id=?", (identifier,)).fetchone()
    if record is None:
        raise HTTPException(404, 'Rate Table not found')
    tree = source_export(db,settings,record)
    node = tree.find(record['location'])
    if node is None or tag(node) != 'RateTable':
        raise HTTPException(409, 'The indexed Rate Table location no longer resolves')
    definition_id = ref(node, 'Definition')
    definition = next((item for item in tree.getroot() if definition_id and
                       tag(item) == 'RateTableDefinition' and item.get('public-id') == definition_id), None)
    columns = table_columns(definition)
    rows = list(exported_table_rows(tree.getroot(), node.get('public-id')))
    routines = [dict(row) for row in db.execute("""
        SELECT DISTINCT a.name,a.line,a.location FROM refs r JOIN facts a
          ON a.file_id=r.file_id AND a.location=r.owner
        WHERE r.file_id=? AND r.target=? AND r.kind='table' AND a.kind IN ('routine','step')
        ORDER BY a.line LIMIT 100
    """, (record['file_id'], record['name']))]
    book = db.execute("SELECT name,edition FROM facts WHERE file_id=? AND kind='book' AND location=?",
                      (record['file_id'],record['parent'])).fetchone()
    return {'table':payload(record),'book':dict(book) if book else None,'columns':columns,'rows':rows,
            'definition_found':definition is not None,'definition_line':definition.sourceline if definition is not None else None,
            'based_on':ref(node,'BasedOnTable'),'references':routines}


def base_table(db, record, public_id):
    """Resolve a typed table reference, preferring the selected export."""
    if not public_id:
        return None
    candidates = db.execute("""
        SELECT t.id,t.name,b.name AS book_code,b.attrs AS book_attrs,b.edition,b.jurisdiction
        FROM facts t LEFT JOIN facts b ON b.file_id=t.file_id AND b.location=t.parent AND b.kind='book'
        WHERE t.kind='table' AND t.public_id=? AND t.id<>? AND t.file_id=?
        LIMIT 2
    """, (public_id,record['id'],record['file_id'])).fetchall()
    if not candidates and record['product']:
        # Export IDs can be reused. Across files require the same policy line and table code.
        candidates = db.execute("""
            SELECT t.id,t.name,b.name AS book_code,b.attrs AS book_attrs,b.edition,b.jurisdiction
            FROM facts t JOIN facts b ON b.file_id=t.file_id AND b.location=t.parent AND b.kind='book'
            WHERE t.kind='table' AND t.public_id=? AND t.file_id<>? AND t.name=? AND t.product=?
            LIMIT 2
        """, (public_id,record['file_id'],record['name'],record['product'])).fetchall()
    if len(candidates) != 1:
        return None
    result = dict(candidates[0])
    attrs = result.pop('book_attrs')
    result['book_name'] = json.loads(attrs).get('BookName') if attrs else None
    return result


def premium_estimate(data, inputs, factor_column, multiplier):
    """Calculate an estimate from one explicitly selected exported base-rate column."""
    parameters = [column for column in data['columns'] if column['role'] == 'Parameter']
    if data['based_on'] or not data['definition_found'] or any(
        not column['physical'] or column['match'].rsplit(':', 1)[-1] not in {'ExactMatchOpDef', 'exact'}
        for column in parameters
    ):
        raise HTTPException(422, 'Choose a table with a local definition and exact-match inputs.')
    factors = {column['physical']: column for column in data['columns'] if column['role'] == 'Factor' and column['physical']}
    if factor_column not in factors or len(inputs) != len(parameters):
        raise HTTPException(422, 'Select a base premium column and fill in its table inputs.')
    matches = [row for row in data['rows'] if all(
        row['values'].get(column['physical'], '') == entered.strip()
        for column, entered in zip(parameters, inputs)
    )]
    if len(matches) != 1:
        raise HTTPException(422, 'No exported row matches those inputs.' if not matches else
                            'More than one exported row matches those inputs.')
    row = matches[0]
    try:
        base = Decimal(row['values'].get(factor_column, ''))
        if not base.is_finite() or not 0 <= base <= Decimal('999999999999'):
            raise InvalidOperation
        adjusted = base * multiplier
        total = adjusted.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except InvalidOperation as error:
        raise HTTPException(422, 'The matching row needs a valid, non-negative base premium amount.') from error
    return {'base':str(base), 'multiplier':str(multiplier), 'premium':str(total),
            'adjusted_value':format(adjusted, 'f'), 'line':row['line'],
            'source':data['table']['path']}


def analyze(data, offset=0, limit=25):
    rows = data['rows']
    statistics = []
    for column in data['columns']:
        if column['role'] != 'Factor':
            continue
        numbers = []
        for row in rows:
            try:
                number = Decimal(row['values'].get(column['physical'],''))
                if number.is_finite():
                    numbers.append(number)
            except InvalidOperation:
                pass
        if numbers:
            statistics.append({'name':column['name'],'numeric':len(numbers),
                               'min':str(min(numbers)),'max':str(max(numbers))})
    return {**data,'rows':rows[offset:offset+limit],'row_count':len(rows),'statistics':statistics}


def compare_tables(left, right):
    def profile(data):
        return {(column['role'],column['name']):(column['type'],column['match'],column['scale'])
                for column in data['columns']}
    def rows(data):
        fields = {column['physical']:f"{column['role']}:{column['name']}" for column in data['columns']}
        return Counter(tuple(sorted((fields.get(key,key),value) for key,value in row['values'].items()))
                       for row in data['rows'])
    a, b = profile(left), profile(right)
    first, second = rows(left), rows(right)
    def delta(items):
        return {'count':items.total(),'samples':[{'values':dict(row),'occurrences':count}
                                                for row,count in items.most_common(10)]}
    return {'left':analyze(left,limit=0),'right':analyze(right,limit=0),
            'added_columns':sorted(b.keys()-a.keys()),'removed_columns':sorted(a.keys()-b.keys()),
            'changed_columns':sorted(key for key in a.keys() & b.keys() if a[key] != b[key]),
            'added_rows':delta(second-first),'removed_rows':delta(first-second),
            'scope':'Exact comparison of exported rows and column definitions. Based-on rows are shown separately as references.'}


def compare_books(db, left_id, right_id):
    def details(identifier):
        record = db.execute(FACT + " WHERE a.kind='book' AND a.id=?", (identifier,)).fetchone()
        if not record:
            raise HTTPException(404, 'No indexed Rate Book with that ID')
        rows = db.execute("""SELECT kind,name,attrs FROM facts
                            WHERE file_id=? AND parent=? AND kind IN ('table','routine','factor','scale')""",
                          (record['file_id'], record['location']))
        items = {}
        for row in rows:
            items.setdefault((row['kind'], row['name']), []).append(row['attrs'])
        return dict(record), items

    left, baseline = details(left_id)
    right, comparison = details(right_id)
    return {'left':left, 'right':right, 'added':sorted(comparison.keys()-baseline.keys()),
            'removed':sorted(baseline.keys()-comparison.keys()),
            'metadata_changed':sorted(key for key in baseline.keys() & comparison.keys()
                                      if sorted(baseline[key]) != sorted(comparison[key])),
            'scope':'Comparison of indexed child identities and attributes.'}
