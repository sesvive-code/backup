"""Bounded source extractors. Every chunk carries a file-relative locator."""
import hashlib
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from lxml import etree

CODE = {'.gs','.gsx','.gst','.gsp','.gr','.grs','.java','.properties','.json','.yaml','.yml','.sql','.wsdl'}
XML = {'.xml','.pcf','.eti','.etx','.tti','.ttx','.tix','.gwp','.xsd','.wsc'}
DOCS = {'.pdf','.pptx','.docx','.ppt','.doc','.txt','.md','.rst','.html','.htm','.csv'}
IMAGES = {'.png','.jpeg','.jpg','.webp'}
SKIP = {'.git','.hg','.svn','.aws','.ssh','.codex','secrets','node_modules','build','target',
        'dist','__pycache__','.gradle','javadoc','studio','licenses','repository','solr'}
SECRET = re.compile(r'(?i)(?:password|private.?key|secret|api[_-]?key|access[_-]?token|credential)')
SECRET_VALUE = re.compile(r'(?i)(?:password|client.?secret|api.?key|access.?token)\s*["\x27]?\s*[:=]\s*["\x27]?[^\s,<>"\x27]{4,}')
LANG = {'.gs','.gsx','.gst','.gsp','.gr','.grs','.java'}
NAMES = {'RateBook':'book','RateTable':'table','RateTableDefinition':'definition',
         'CalcRoutineDefinition':'routine','RateRoutine':'routine','RateFactor':'factor','RateScale':'scale',
         'Product':'product','PolicyLinePattern':'policy_line','CoveragePattern':'coverage',
         'CalcRoutineParameterSet':'parameter_set','CalcRoutineParameter':'parameter',
         'RateTableColumn':'column','CalcStepDefinition':'step'}
REF_TAGS = {'RateBook':'book','RateTable':'table','Definition':'definition','BasedOnTable':'table',
            'RefTable':'table','TableCode':'table','ParameterSet':'parameter_set','CalcRoutineDefinition':'routine',
            'FunctionName':'method'}
XML_TAGS = {'entity','extension','typelist','typecode','foreignkey','array','typekey','plugin','Workflow','rule'}


@dataclass
class Parsed:
    chunks: list = field(default_factory=list)
    facts: list = field(default_factory=list)
    refs: list = field(default_factory=list)

    def chunk(self, text, location, kind, symbol=''):
        if SECRET_VALUE.search(text):
            return
        # Split at paragraph/word boundaries and cap punctuation-heavy inputs.
        while text := text.strip():
            end = len(text)
            if end > 950:
                end = max(text.rfind('\n', 300, 950), text.rfind(' ', 300, 950), 0) or 950
            part, text = text[:end], text[end:]
            if part.strip():
                self.chunks.append((part.strip(), location, kind, symbol))

    def reference(self, owner, target, kind, relation, location, line):
        if target and len(target) <= 250:
            self.refs.append((owner, target, kind, relation, location, line))


def tag(node):
    return node.tag.rsplit('}', 1)[-1] if isinstance(node.tag, str) else ''


def leaves(node):
    values = {tag(child): child.text.strip() for child in node
              if isinstance(child.tag, str) and len(child) == 0 and child.text and child.text.strip()}
    return {key: value[:500] for key, value in values.items() if not SECRET.search(key)}


def fact(kind, name, location, line, attrs, parent='', public_id='', **metadata):
    return {'kind':kind, 'name':name, 'location':location, 'line':line, 'attrs':attrs,
            'parent':parent, 'public_id':public_id, **metadata}


def element_paths(root):
    """Compute sibling ordinals once per parent, including repeated export rows."""
    paths = {root:'.'}
    for parent in root.iter():
        if parent not in paths or not isinstance(parent.tag,str):
            continue
        children = [child for child in parent if isinstance(child.tag,str)]
        totals = Counter(child.tag for child in children)
        seen = defaultdict(int)
        prefix = '' if parent is root else paths[parent] + '/'
        for child in children:
            seen[child.tag] += 1
            part = child.tag if totals[child.tag] == 1 else f'{child.tag}[{seen[child.tag]}]'
            paths[child] = prefix + part
    return paths


def export_rows(root, result):
    """Retain every value from large, homogeneous system table exports."""
    pending = []
    first = 0
    last = 0
    size = 0
    for row in root:
        values = leaves(row)
        row_line = row.sourceline or 1
        body = ' | '.join(f'{key}={value}' for key,value in values.items())
        snippet = f'line {row_line} · {tag(row)} {row.get("public-id","")} · {body}'
        if pending and size + len(snippet) > 900:
            result.chunk('\n'.join(pending),f'XML lines {first}-{last}','xml')
            pending, size = [], 0
        if not pending:
            first = row_line
        pending.append(snippet)
        size += len(snippet) + 1
        last = row_line
    if pending:
        result.chunk('\n'.join(pending),f'XML lines {first}-{last}','xml')
    return result


def xml(path):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    tree = etree.parse(path, parser)
    result = Parsed()
    root = tree.getroot()
    if len(root) > 1000 and tag(root) == 'import' and all(
        tag(node)==tag(root[0]) and node.get('public-id') and tag(node) not in NAMES for node in root
    ):
        return export_rows(root,result)
    locations = element_paths(root)
    books = {node: leaves(node) for node in tree.iter() if tag(node) == 'RateBook' and len(node)}
    defs = {node.get('public-id'): leaves(node) for node in tree.iter()
            if tag(node) == 'RateTableDefinition' and len(node) and node.get('public-id')}
    indexed = {}
    for node in tree.iter():
        label = tag(node)
        if not label:
            continue
        kind = NAMES.get(label)
        if kind and not len(node) and node.get('public-id'):
            continue
        if not kind and node is not root and label not in XML_TAGS and not node.get('id'):
            continue
        if books and node is root and not kind:
            continue
        attributes = leaves(node)
        attributes.update({key:value[:500] for key,value in node.attrib.items() if not SECRET.search(key)})
        book = next((parent for parent in node.iterancestors() if parent in books), None)
        if kind and kind != 'book' and book is None and len(books) == 1:
            book = next(iter(books))
        if node in books:
            book = node
        inherited = books.get(book, {})
        if label == 'RateTable':
            definition = next((child.get('public-id') for child in node if tag(child) == 'Definition'), None)
            if definition and definition not in defs:
                attributes['issue'] = 'Definition missing from export'
            attributes = {**defs.get(definition, {}), **attributes}
        if label == 'RateTableColumn' and any(tag(parent) == 'Factors' for parent in node.iterancestors()):
            kind = 'factor'
        kind = kind or 'xml'
        name = next((attributes[key] for key in ('BookCode','TableCode','Code','Name','ColumnName','codeIdentifier','name','entity','id','public-id')
                     if attributes.get(key)), path.stem if node is root else label)
        location = locations[node]
        parent = locations[book] if book is not None and book is not node else ''
        result.facts.append(fact(kind, name, location, node.sourceline or 1, attributes, parent, node.get('public-id', ''),
                                 jurisdiction=attributes.get('BookJurisdiction') or attributes.get('Jurisdiction') or inherited.get('BookJurisdiction',''),
                                 product=attributes.get('Product') or attributes.get('PolicyLine') or inherited.get('PolicyLine',''),
                                 edition=attributes.get('BookEdition') or inherited.get('BookEdition',''),
                                 effective=(attributes.get('EffectiveDate') or inherited.get('EffectiveDate',''))[:10],
                                 status=attributes.get('Status') or inherited.get('Status','')))
        indexed[node] = location
        if kind == 'book' and attributes.get('PolicyLine'):
            line_node = next((child for child in node if tag(child) == 'PolicyLine'), node)
            result.reference(location, attributes['PolicyLine'], 'policy_line', 'book_policy_line',
                             locations[line_node], line_node.sourceline)
        if parent and kind == 'table':
            result.reference(parent, location, 'table', 'contains_table', location, node.sourceline)
        if kind == 'factor':
            definition_node = next((ancestor for ancestor in node.iterancestors()
                                    if tag(ancestor) == 'RateTableDefinition'), None)
            if definition_node is not None:
                result.reference(locations[definition_node], location, 'factor', 'defines_factor',
                                 location, node.sourceline)
        parts = ' | '.join(f'{key}: {value}' for key, value in attributes.items())
        result.chunk(f'{label} {name}\n{parts}', location, 'ratebook' if books else 'xml', name)
    for node in tree.iter():
        label = tag(node)
        if not label:
            continue
        if label in REF_TAGS and node not in indexed:
            target = node.get('public-id') or (node.text or '').strip()
            owner = next((ancestor for ancestor in node.iterancestors() if ancestor in indexed), None)
            if owner is not None and not (label == 'TableCode' and tag(owner) == 'RateTableDefinition'):
                result.reference(indexed[owner], target, REF_TAGS[label], label, locations[node], node.sourceline)
        for attribute in ('fkentity','arrayentity','typelist','class','className','type','ref',
                          'policyLinePattern','coveragePattern','coverageCode'):
            if value := node.get(attribute):
                owner = indexed.get(node) or next((indexed[p] for p in node.iterancestors() if p in indexed), '')
                target_kind = {'class':'class','className':'class','policyLinePattern':'policy_line',
                               'coveragePattern':'coverage','coverageCode':'coverage'}.get(attribute,'xml')
                result.reference(owner, value, target_kind,
                                 attribute, locations[node], node.sourceline)
        if path.suffix.lower() == '.pcf':
            for attribute, value in node.attrib.items():
                if SECRET.search(attribute):
                    continue
                for match in CALL.finditer(value):
                    name = match[1]
                    if name not in CONTROL:
                        owner = indexed.get(node) or next((indexed[p] for p in node.iterancestors() if p in indexed),'')
                        result.reference(owner, name, 'method', f'pcf_{attribute}', locations[node],node.sourceline)
        if not books and node not in indexed and len(node) == 0 and node.text and node.text.strip() and not SECRET.search(label):
            result.chunk(f'{label}: {node.text.strip()}', locations[node], 'xml')
    return result


MASK = re.compile(r'/\*[\s\S]*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
GOSU_DECL = re.compile(r'\b(class|interface|enhancement|enum)\s+(\w+)')
GOSU_METHOD = re.compile(r'\bfunction\s+(\w+)\s*\(([^)]*)\)\s*(?::\s*([\w.<>, ?\[\]]+))?')
IMPORT = re.compile(r'^\s*(?:uses|import)\s+(?:static\s+)?([\w.*]+)', re.M)
CALL = re.compile(r'\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\(')
CONTROL = {'if','elif','for','while','switch','catch','return','new','super','this','synchronized'}
JAVA_TYPES = {'class_declaration','interface_declaration','record_declaration','enum_declaration'}


def java_declarations(text):
    from tree_sitter import Language, Parser
    import tree_sitter_java
    data = text.encode()
    root = Parser(Language(tree_sitter_java.language())).parse(data).root_node

    def source(node):
        return data[node.start_byte:node.end_byte].decode() if node else ''

    def walk(node, owner=''):
        name_node = node.child_by_field_name('name')
        if node.type in JAVA_TYPES and name_node:
            owner = source(name_node)
            yield (node.start_point.row + 1, name_node.start_point.row + 1, owner, 'class',
                   {'parser':'tree-sitter-java', 'declaration':node.type})
        elif node.type in {'method_declaration','constructor_declaration'} and name_node:
            yield (node.start_point.row + 1, node.end_point.row + 1, f'{owner}.{source(name_node)}', 'method',
                   {'parser':'tree-sitter-java', 'parameters':source(node.child_by_field_name('parameters')),
                    'return_type':source(node.child_by_field_name('type'))})
            return
        for child in node.named_children:
            yield from walk(child, owner)

    yield from walk(root)


def code(path):
    text = path.read_text(encoding='utf-8-sig', errors='replace')
    result = Parsed()
    lines = text.splitlines()
    masked = MASK.sub(lambda match: re.sub(r'[^\n]', ' ', match[0]), text)
    masked_lines = masked.splitlines()
    package_match = re.search(r'^\s*package\s+([\w.]+)', masked, re.M)
    package = package_match[1] if package_match else ''
    if path.suffix.lower() == '.java':
        declarations = sorted(java_declarations(text),key=lambda value:value[:3])
    else:
        declarations = []
        owner = ''
        for line, content in enumerate(masked_lines, 1):
            declaration = GOSU_DECL.search(content)
            method = GOSU_METHOD.search(content)
            if declaration:
                owner = declaration[2]
                declarations.append((line, line, owner, 'class',
                                     {'parser':'gosu-lexical', 'declaration':declaration[1]}))
            elif method:
                name = f'{owner}.{method[1]}' if owner else method[1]
                declarations.append((line, line, name, 'method',
                                     {'parser':'gosu-lexical', 'parameters':method[2].strip(),
                                      'return_type':(method[3] or '').strip()}))
    starts = {}
    for index, (line, end, name, kind, attrs) in enumerate(declarations):
        location = f'line {line}'
        if path.suffix.lower() != '.java' and index + 1 < len(declarations):
            end = max(line, declarations[index + 1][0] - 1)
        elif path.suffix.lower() != '.java':
            end = len(lines)
        attrs.update(package=package, signature=masked_lines[line - 1].split('{',1)[0].strip()[:400], end_line=end)
        starts[line] = (name, location)
        result.facts.append(fact(kind, name, location, line, attrs))
        if match := re.search(r'\b(extends|implements)\s+([\w., ]+)', attrs['signature']):
            for target in match[2].split(','):
                result.reference(location, target.strip(), 'class', match[1], location, line)
        for begin in range(line, end + 1, 12):
            stop = min(begin + 11, end)
            result.chunk('\n'.join(lines[begin - 1:stop]), f'lines {begin}-{stop}', 'code', name)
    if not declarations:
        for start in range(0, len(lines), 12):
            end = min(start + 12, len(lines))
            result.chunk('\n'.join(lines[start:end]), f'lines {start+1}-{end}', 'code')
    for match in IMPORT.finditer(masked):
        line = masked.count('\n', 0, match.start(1)) + 1
        result.reference('', match[1], 'class', 'import', f'line {line}', line)
    owner = ''
    if path.suffix.lower() in LANG:
        for line, content in enumerate(masked_lines, 1):
            if line in starts:
                _, owner = starts[line]
                content = content.partition('{')[2]
            for match in CALL.finditer(content):
                if match[1] not in CONTROL:
                    result.reference(owner, match[1], 'method', 'call_site', f'line {line}', line)
    return result


def office(path):
    with zipfile.ZipFile(path) as archive:
        if path.suffix.lower() == '.docx':
            entry = archive.getinfo('word/document.xml')
            if entry.file_size > 32_000_000:
                raise ValueError('DOCX XML exceeds extraction limit')
            root = etree.fromstring(archive.read(entry), parser=etree.XMLParser(resolve_entities=False, no_network=True))
            count = 0
            heading = ''
            for node in root.iter():
                if tag(node) != 'p':
                    continue
                count += 1
                text = ''.join(item.text or '' for item in node.iter() if tag(item) == 't')
                style = next((next(iter(item.attrib.values()), '') for item in node.iter() if tag(item) == 'pStyle'), '')
                if style.startswith(('Heading','Title')) and text.strip():
                    heading = text.strip()[:120]
                if text.strip():
                    yield f'paragraph {count}' + (f' · {heading}' if heading else ''), text
        else:
            names = [name for name in archive.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml',name)]
            for name in sorted(names, key=lambda value: int(re.search(r'\d+', value)[0])):
                if archive.getinfo(name).file_size > 16_000_000:
                    raise ValueError('Slide XML exceeds extraction limit')
                root = etree.fromstring(archive.read(name), parser=etree.XMLParser(resolve_entities=False, no_network=True))
                paragraphs = [''.join(item.text or '' for item in node.iter() if tag(item) == 't')
                              for node in root.iter() if tag(node) == 'p']
                yield f'slide {re.search(r"\d+", name)[0]}', '\n'.join(paragraphs)


def documents(path, ocr):
    result = Parsed()
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        with pymupdf.open(path) as pdf:
            for number, page in enumerate(pdf, 1):
                text = page.get_text()
                if ocr and sum(c.isalnum() for c in text) < 24 and page.get_image_info():
                    scale = min(2.0, 1600 / max(page.rect.width, page.rect.height, 1))
                    image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes('png')
                    result.chunk(ocr(image), f'page {number} (OCR)', 'document')
                else:
                    result.chunk(text, f'page {number}', 'document')
    elif suffix in {'.docx','.pptx'}:
        for location, text in office(path):
            result.chunk(text, location, 'document')
    elif suffix in {'.doc','.ppt'}:
        binary = shutil.which('soffice')
        if not binary:
            raise ValueError('Legacy Office extraction requires LibreOffice (soffice)')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = 'docx' if suffix == '.doc' else 'pptx'
            subprocess.run([binary, f'-env:UserInstallation={(root / "profile").as_uri()}',
                           '--headless','--convert-to',target,'--outdir',str(root),str(path)],
                           check=True, capture_output=True, timeout=60)
            return documents(root / f'{path.stem}.{target}', ocr)
    elif suffix in IMAGES:
        if ocr:
            if path.stat().st_size > 16_000_000:
                raise ValueError('OCR image exceeds 16 MB')
            result.chunk(ocr(path.read_bytes()), 'image (OCR)', 'document')
    else:
        lines = path.read_text(encoding='utf-8-sig', errors='replace').splitlines()
        heading = ''
        for begin in range(0, len(lines), 16):
            end = min(begin + 16, len(lines))
            heading = next((line.strip('# ')[:120] for line in lines[begin:end] if line.startswith('# ')), heading)
            result.chunk('\n'.join(lines[begin:end]), f'lines {begin+1}-{end}' + (f' · {heading}' if heading else ''), 'document')
    return result


def parse(path, ocr=None):
    suffix = path.suffix.lower()
    if suffix in XML:
        return xml(path)
    if suffix in CODE:
        return code(path)
    return documents(path, ocr)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()
