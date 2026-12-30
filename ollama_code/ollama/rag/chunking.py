"""AST declarations for Python/Java; section/statement-aware fallbacks elsewhere."""
import ast
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

VERSION='structure-v3'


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
    """Bound source chunks by a conservative character/word token estimate.

    Keep exact line spans. A single oversized line cannot be split while keeping
    this citation contract, so reject it explicitly rather than silently truncate.
    """
    begin = start
    cost = 0
    for i in range(start, end):
        line_cost = max(len(lines[i].split()), (len(lines[i]) + 4) // 4)
        if line_cost > budget:
            raise ValueError(f'Line {i + 1} exceeds the chunk budget; format/minify-expand the source before indexing')
        if cost + line_cost > budget and i > begin:
            yield begin, i
            begin, cost = i, 0
        cost += line_cost
    if begin < end:
        yield begin, end


def document_pieces(text, budget):
    """Bound even one long sentence, paragraph or OCR text block."""
    limit = budget * 4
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


def source_chunks(path,text,project,relative,budget=700):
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
            preamble='\n'.join(imports)[:1500]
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
            preamble='\n'.join(line for line in lines if re.match(r'\s*(package|import)\b',line))[:1500]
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
        for a,b in split_units(lines,start,end,budget):
            while a < b and not lines[a].strip():
                a += 1
            while b > a and not lines[b - 1].strip():
                b -= 1
            body='\n'.join(lines[a:b]).strip()
            if not body:continue
            meta={**base,**extra,'line_start':a+1,'line_end':b,'location':f'lines {a+1}-{b}'}
            # Context is separate from cited source lines.
            meta['preamble']=preamble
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


def chunk_file(path,project,root,budget=700):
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
    else:
        text=path.read_text(encoding='utf-8',errors='replace')
        yield from source_chunks(path,text,project,relative,budget)
