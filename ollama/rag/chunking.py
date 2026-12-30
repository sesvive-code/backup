"""AST declarations for Python/Java; section/statement-aware fallbacks elsewhere."""
import ast
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

VERSION='structure-v5'
# Leave a generous margin below Ollama's configured 1024-token embedding context.
# Character bounds are intentionally conservative for XML/code with punctuation.
EMBED_TEXT_CHAR_LIMIT = 700


@dataclass
class Chunk:
    text: str
    meta: dict
    id: str = ''
    relations: list = field(default_factory=list)

    def finish(self):
        self.meta['content_hash']=hashlib.sha256(self.text.encode()).hexdigest()
        self.meta['parser_version']=VERSION
        self.id=hashlib.sha256(json.dumps([self.meta,self.text],sort_keys=True).encode()).hexdigest()
        return self


def split_units(lines, start, end, budget):
    """Group lines by estimated token cost and isolate oversized lines."""
    begin = start
    cost = 0
    for i in range(start, end):
        line_cost = max(len(lines[i].split()), (len(lines[i]) + 4) // 4)
        if line_cost > budget:
            if i > begin:
                yield begin, i, False
            yield i, i + 1, True
            begin, cost = i + 1, 0
            continue
        if cost + line_cost > budget and i > begin:
            yield begin, i, False
            begin, cost = i, 0
        cost += line_cost
    if begin < end:
        yield begin, end, False


def document_pieces(text, budget):
    """Bound even one long sentence, paragraph or OCR text block."""
    limit = min(budget * 4, EMBED_TEXT_CHAR_LIMIT)
    remaining = text.strip()
    while remaining:
        if len(remaining) <= limit:
            yield remaining
            break
        cut = remaining.rfind(' ', 0, limit + 1)
        if cut < limit // 2:
            cut = limit
        yield remaining[:cut].strip()
        remaining = remaining[cut:].lstrip()


_BOILERPLATE = re.compile(r'^(?:copyright(?:\s|$)|all rights reserved\.?$|generated (?:by|file)|'
                          r'auto[- ]generated(?:\s|$)|do not edit(?:\s|$)|this file was generated)', re.I)


def useful_chunk_text(text):
    """Drop empty/repeated boilerplate while preserving meaningful short code/doc chunks."""
    lines=[line.rstrip() for line in text.replace('\x00', '').splitlines()]
    lines=[line for line in lines if not _BOILERPLATE.match(line.strip())]
    cleaned = '\n'.join(lines).strip()
    if not cleaned:
        return ''
    meaningful = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if meaningful and all(_BOILERPLATE.match(line) for line in meaningful):
        return ''
    return cleaned


def _compact_xml_chunks(path, project, root, budget):
    """Convert non-Guidewire XML to compact tag/value lines; skip declarations/comments."""
    relative = str(path.relative_to(root))
    pending = []
    size = 0
    limit = min(budget * 4, EMBED_TEXT_CHAR_LIMIT)
    stack=[]
    for event, element in ET.iterparse(path, events=('start','end')):
        if event=='start':
            stack.append(element)
            continue
        tag = element.tag.rsplit('}', 1)[-1] if isinstance(element.tag, str) else ''
        value = ' '.join(' '.join(element.itertext()).split())
        if value and len(element) == 0:
            for line in document_pieces(f'{tag}: {value}', budget):
                if pending and size + len(line) + 1 > limit:
                    body = useful_chunk_text('\n'.join(pending))
                    if body:
                        yield Chunk(body, {'project': project, 'path': relative, 'language': 'xml',
                            'kind': 'xml_content', 'class': '', 'method': '', 'symbol': '',
                            'line_start': 0, 'line_end': 0, 'location': 'XML elements', 'preamble': ''}).finish()
                    pending, size = [], 0
                pending.append(line)
                size += len(line) + 1
        stack.pop()
        if stack:
            stack[-1].remove(element)
        element.clear()
        if size >= limit:
            body = useful_chunk_text('\n'.join(pending))
            if body:
                yield Chunk(body, {'project': project, 'path': relative, 'language': 'xml',
                    'kind': 'xml_content', 'class': '', 'method': '', 'symbol': '',
                    'line_start': 0, 'line_end': 0, 'location': 'XML elements', 'preamble': ''}).finish()
            pending, size = [], 0
    body = useful_chunk_text('\n'.join(pending))
    if body:
        yield Chunk(body, {'project': project, 'path': relative, 'language': 'xml',
            'kind': 'xml_content', 'class': '', 'method': '', 'symbol': '',
            'line_start': 0, 'line_end': 0, 'location': 'XML elements', 'preamble': ''}).finish()


def _ratebook_chunks(path, project, root, budget):
    """Create one compact vector summary per rate table/routine and retain rows as SQLite data."""
    from core.ask_ratebook import RatebookError, parse_ratebook_file

    book = parse_ratebook_file(path)
    relative = str(path.relative_to(root))
    book_header = f'{book.name} (code {book.code}, edition {book.edition}, effective {book.effective or "unspecified"})'
    chunks = []
    tables = []
    routines = []
    for table in book.tables.values():
        params = [f'{op.name or "dimension"} [{op.kind}]: ' + ', '.join(col.name for col in op.columns)
                  for op in table.matchops]
        factor_names = [f'{col.name} ({col.ctype})' for col in table.factors]
        numeric_ranges = []
        for factor in table.factors:
            values = []
            for row in table.rows:
                value = row.get(factor.name)
                try:
                    if value is not None:
                        values.append(float(value))
                except (TypeError, ValueError):
                    pass
            if values:
                numeric_ranges.append(f'{factor.name}: {min(values):g}..{max(values):g}')
        summary = (f'Ratebook {book_header}. Rate table {table.name} (code {table.code}). '
                   f'{len(table.rows)} rows are stored in the local SQLite ratebook data, not vectorized. '
                   f'Dimensions/lookups: {"; ".join(params) or "none listed"}. '
                   f'Factors: {", ".join(factor_names) or "none listed"}. '
                   f'Observed numeric ranges: {", ".join(numeric_ranges) or "none"}. '
                   f'Based on table: {table.based_on or "none"}.')
        summary = useful_chunk_text(summary)
        summary_limit = min(budget * 4, EMBED_TEXT_CHAR_LIMIT)
        if len(summary) > summary_limit:
            suffix = ' … [full definition in SQLite]'
            summary = summary[:summary_limit - len(suffix)].rsplit(' ', 1)[0] + suffix
        chunks.append(Chunk(summary, {'project': project, 'path': relative, 'language': 'xml',
            'kind': 'rate_table_summary', 'class': '', 'method': '', 'symbol': table.code,
            'table_code': table.code, 'line_start': 0, 'line_end': 0,
            'location': f'rate table {table.code}', 'preamble': ''}).finish())
        tables.append({'code': table.code, 'name': table.name, 'based_on': table.based_on,
            'matchops': [{'name': op.name, 'kind': op.kind,
                          'columns': [{'name': col.name, 'type': col.ctype, 'physical': col.physical}
                                      for col in op.columns]} for op in table.matchops],
            'factors': [{'name': col.name, 'type': col.ctype, 'physical': col.physical}
                        for col in table.factors],
            'rows': [{key: (str(value) if value is not None else None) for key, value in row.items()}
                     for row in table.rows]})
    for routine in book.routines.values():
        ordered_steps = [f'{index}. {line}' for index, line in enumerate(routine.lines, 1)]
        summary = (f'Ratebook {book_header}. Rating routine {routine.name} (code {routine.code}). '
                   f'Uses tables: {", ".join(sorted(routine.tables)) or "none identified"}. '
                   f'Ordered calculation steps: {"; ".join(ordered_steps) or "none listed"}.')
        # Keep a single routine summary vector; the complete ordered step list remains in SQLite.
        summary_limit = min(budget * 4, EMBED_TEXT_CHAR_LIMIT)
        if len(summary) > summary_limit:
            suffix = ' … [full steps stored in SQLite]'
            summary = summary[:summary_limit - len(suffix)].rsplit(' ', 1)[0] + suffix
        chunks.append(Chunk(summary, {'project': project, 'path': relative, 'language': 'xml',
            'kind': 'rate_routine_summary', 'class': '', 'method': '', 'symbol': routine.code,
            'routine_code': routine.code, 'line_start': 0, 'line_end': 0,
            'location': f'rating routine {routine.code}', 'preamble': ''}).finish())
        routines.append({'code': routine.code, 'name': routine.name,
                         'tables': sorted(routine.tables), 'steps': routine.lines})
    data = {'book': {'code': book.code, 'name': book.name, 'edition': book.edition,
                     'effective': book.effective, 'status': book.status},
            'tables': tables, 'routines': routines}
    return chunks, data


def chunk_file_with_data(path, project, root, budget=350):
    """Return vector chunks plus optional parsed ratebook records for the SQLite manifest."""
    path = Path(path)
    if path.suffix.lower() == '.xml':
        from core.ask_ratebook import RatebookError
        try:
            chunks, data = _ratebook_chunks(path, project, Path(root), budget)
            return chunks, data
        except (RatebookError, ET.ParseError, ValueError, OSError) as exc:
            # Non-ratebook XML still contributes compact tag/value content.
            if 'no <RateBook>' not in str(exc):
                raise
            return list(_compact_xml_chunks(path, project, Path(root), budget)), None
    chunks = [chunk for chunk in chunk_file(path, project, root, budget)]
    return chunks, None


def source_chunks(path,text,project,relative,budget=350):
    lines=text.splitlines()
    suffix=path.suffix.lower()
    base={'project':project,'path':relative,'language':suffix.lstrip('.'),'kind':'section',
          'class':'','method':'','symbol':'','location':''}
    spans=[]
    if suffix=='.py':
        try:
            tree=ast.parse(text)
            imports=[ast.get_source_segment(text,node) or '' for node in tree.body if isinstance(node,(ast.Import,ast.ImportFrom))]
            for node in tree.body:
                if isinstance(node,ast.ClassDef):
                    methods=[n for n in node.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]
                    first=min([n.lineno for n in methods],default=node.end_lineno+1)
                    spans.append((node.lineno-1,first-1,{'kind':'class','class':node.name,'symbol':node.name,'parser':'python-ast'}))
                    for method in methods:
                        begin=min([method.lineno]+[d.lineno for d in method.decorator_list])-1
                        spans.append((begin,method.end_lineno,{'kind':'method','class':node.name,'method':method.name,
                                     'symbol':node.name+'.'+method.name,'parser':'python-ast'}))
                elif isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                    begin=min([node.lineno]+[d.lineno for d in node.decorator_list])-1
                    spans.append((begin,node.end_lineno,{'kind':'method','method':node.name,'symbol':node.name,'parser':'python-ast'}))
                else:spans.append((node.lineno-1,node.end_lineno,{'parser':'python-ast'}))
            preamble='\n'.join(imports)[:180]
        except SyntaxError:spans=[]
    elif suffix=='.java':
        try:
            from tree_sitter import Language,Parser
            import tree_sitter_java
            data=text.encode();tree=Parser(Language(tree_sitter_java.language())).parse(data)
            if tree.root_node.has_error:raise ValueError('Java parse error')
            def walk(node,owner=''):
                if node.type in ('class_declaration','interface_declaration','enum_declaration','record_declaration'):
                    name_node=node.child_by_field_name('name')
                    name=data[name_node.start_byte:name_node.end_byte].decode()
                    body=node.child_by_field_name('body')
                    header_end=body.start_point.row+1 if body else node.end_point.row+1
                    spans.append((node.start_point.row,header_end,{'kind':'class','class':name,'symbol':name,'parser':'java-ast'}))
                    for child in node.children:walk(child,name)
                elif node.type in ('method_declaration','constructor_declaration'):
                    n=node.child_by_field_name('name');name=data[n.start_byte:n.end_byte].decode()
                    spans.append((node.start_point.row,node.end_point.row+1,{'kind':'method','class':owner,'method':name,
                                 'symbol':owner+'.'+name,'parser':'java-ast'}))
                elif node.type=='field_declaration':
                    spans.append((node.start_point.row,node.end_point.row+1,{'kind':'field','class':owner,'parser':'java-ast'}))
                else:
                    for child in node.children:walk(child,owner)
            walk(tree.root_node)
            preamble='\n'.join(line for line in lines if re.match(r'\s*(package|import)\b',line))[:180]
        except (ImportError,ValueError):spans=[]
    if not spans:
        # Declared sections, headings, SQL statements and configuration key groups.
        boundaries=[0]
        pattern=r'^\s*(?:#{1,6}\s|(?:export\s+)?(?:public\s+)?(?:class|interface|function|def)\s|(?:CREATE|ALTER|INSERT|SELECT)\s|[\w.-]+\s*:\s*$|\[.*\]\s*$)'
        for i,line in enumerate(lines):
            if i and re.match(pattern,line,re.I):boundaries.append(i)
        boundaries.append(len(lines))
        spans=[];owner=''
        for a,b in zip(boundaries,boundaries[1:]):
            header=lines[a] if a<len(lines) else ''
            extra={'parser':'structural-fallback'}
            declaration=re.search(r'\b(class|interface)\s+(\w+)',header)
            function=re.search(r'\b(?:function|def)\s+(\w+)',header)
            if declaration:
                owner=declaration.group(2)
                extra.update({'kind':'class','symbol':owner,'class':owner})
            elif function:
                name=function.group(1)
                extra.update({'kind':'method','symbol':(owner+'.' if owner else '')+name,'method':name,'class':owner})
            spans.append((a,b,extra))
        preamble=''
    for start,end,extra in spans:
        if end<=start:continue
        # Keep code chunks below the embedding context limit even when
        # punctuation-heavy source tokenizes more densely than prose.
        code_budget=min(budget,170)
        for a,b,oversized in split_units(lines,start,end,code_budget):
            while a < b and not lines[a].strip():
                a += 1
            while b > a and not lines[b - 1].strip():
                b -= 1
            body='\n'.join(lines[a:b]).strip()
            if not body:continue
            meta={**base,**extra,'line_start':a+1,'line_end':b,'location':f'lines {a+1}-{b}'}
            # Context is separate from cited source lines.
            meta['preamble']=preamble
            if oversized:
                for part in document_pieces(body,code_budget):
                    yield Chunk(part,dict(meta)).finish()
            else:
                yield Chunk(body,meta).finish()



def spreadsheet_rows(path):
    """Read stored XLSX values/formulas with sheet/cell provenance; never execute them."""
    import posixpath
    ns = {'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(path) as archive:
        if 'xl/workbook.xml' not in archive.namelist():
            return
        shared = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            shared = [''.join(e.itertext()) for e in ET.fromstring(archive.read('xl/sharedStrings.xml')).findall('s:si',ns)]
        relationships = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
        targets = {r.get('Id'):r.get('Target','') for r in relationships if not r.get('TargetMode')=='External'}
        workbook = ET.fromstring(archive.read('xl/workbook.xml'))
        for sheet in workbook.findall('s:sheets/s:sheet',ns):
            target = targets.get(sheet.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'))
            if not target:
                continue
            member = posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/'+target)
            if not member.startswith('xl/worksheets/') or member not in archive.namelist():
                continue
            tree = ET.fromstring(archive.read(member))
            for row in tree.findall('s:sheetData/s:row',ns):
                values = []
                for cell in row.findall('s:c',ns):
                    value = cell.findtext('s:v','',ns)
                    kind = cell.get('t','')
                    if kind=='s':
                        value = shared[int(value)] if value.isdigit() and int(value)<len(shared) else value
                    elif kind=='inlineStr':
                        value = ''.join(cell.find('s:is',ns).itertext()) if cell.find('s:is',ns) is not None else ''
                    formula = cell.findtext('s:f','',ns)
                    if formula:
                        value = f'formula ={formula}; stored value {value or "unavailable"}'
                    if value:
                        values.append(f'{cell.get("r", "?")}: {value}')
                if values:
                    yield f'{sheet.get("name","Sheet")}!row {row.get("r","?")}', '\n'.join(values)


def chunk_file(path,project,root,budget=350):
    relative=str(path.relative_to(root));suffix=path.suffix.lower()
    if suffix in {'.pdf','.docx','.pptx'}:
        from core.rating_knowledge import extract
        for location,text in extract(path):
            for body in document_pieces(text, budget):
                yield Chunk(body, {'project':project, 'path':relative, 'language':suffix[1:], 'kind':'document',
                    'class':'', 'method':'', 'symbol':'', 'line_start':0, 'line_end':0,
                    'location':location, 'preamble':''}).finish()
    elif suffix=='.xlsx':
        from core.ratebook_excel import workbook_routine_search
        # Exported routine tabs use full codes in C3, even if tab titles are truncated.
        with zipfile.ZipFile(path) as archive:
            ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            strings=[''.join(e.itertext()) for e in ET.fromstring(archive.read('xl/sharedStrings.xml')).findall('s:si',ns)] if 'xl/sharedStrings.xml' in archive.namelist() else []
            codes=[s for s in strings if re.fullmatch(r'\w+_RR',s)]
        for code in sorted(set(codes)):
            for row in workbook_routine_search(path.parent,code,filename=path.name):
                if row['file']!=path.name:continue
                for body in document_pieces(row['code'], budget):
                    yield Chunk(body,{'project':project,'path':relative,'language':'xlsx','kind':'routine',
                    'symbol':code,'class':'','method':'','line_start':0,'line_end':0,
                    'location':row['sheet']+'!'+row['range'],'edition':row['edition'],'preamble':''}).finish()
        for location,text in spreadsheet_rows(path):
            for body in document_pieces(text,budget):
                yield Chunk(body,{'project':project,'path':relative,'language':'xlsx','kind':'document',
                    'symbol':'','class':'','method':'','line_start':0,'line_end':0,
                    'location':location,'preamble':''}).finish()
    elif suffix=='.xml':
        from core.ask_ratebook import RatebookError
        try:
            chunks, _ = _ratebook_chunks(path, project, root, budget)
            yield from chunks
        except (RatebookError, ET.ParseError, ValueError, OSError) as exc:
            if 'no <RateBook>' not in str(exc):
                raise
            yield from _compact_xml_chunks(path, project, root, budget)
    else:
        text=path.read_text(encoding='utf-8',errors='replace')
        if '\x00' in text:
            return
        yield from source_chunks(path,text,project,relative,budget)
