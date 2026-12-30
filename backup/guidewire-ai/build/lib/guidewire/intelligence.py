"""Deterministic routing, source-backed search and dependency walking."""
import json
import logging
import re
from collections import defaultdict

from .parsers import SECRET

log = logging.getLogger(__name__)
STOPS = set('a an the of in what where how why is are this that does work explain show me do with can find all for about'.split())
RATE_KIND = re.compile(r'\brate\s*(book|table|routine|factor|scale)s?\b', re.I)
COUNT = re.compile(r'\b(?:how many|count|number of|total)\b', re.I)
REGIONS = {'texas':'TX','california':'CA','florida':'FL','new york':'NY','ontario':'ON'}
PRODUCTS = {'personal auto':['PersonalAuto','PersonalAutoLine','PALine','Personal Auto'],
            'commercial auto':['CommercialAuto','CommercialAutoLine','BusinessAutoLine','Commercial Auto']}
FACT = 'SELECT a.*,f.project,f.path,f.extension FROM facts a JOIN files f ON f.id=a.file_id'
REF = 'SELECT r.*,f.project,f.path FROM refs r JOIN files f ON f.id=r.file_id'


def payload(row):
    return {**dict(row),'attrs':json.loads(row['attrs'])}


def inventory(db, *, kind, project=None, name=None, path=None, jurisdiction=None, product=None,
              date=None, edition=None, status=None, book=None, group=None, limit=30, offset=0):
    clauses = ['a.kind=?']
    args = [kind]
    for column, value in {'f.project':project,'f.path':path,'a.name':name,'a.effective':date,'a.edition':edition,
                          'a.status':status,'a.jurisdiction':jurisdiction}.items():
        if value:
            clauses.append(f'{column}=?')
            args.append(REGIONS.get(value.casefold(),value) if column == 'a.jurisdiction' else value)
    if product:
        names = PRODUCTS.get(product.casefold(), [product])
        marks=','.join('?' for _ in names)
        clauses.append(f'''(a.product IN ({marks}) OR EXISTS (
            SELECT 1 FROM facts p JOIN refs r ON r.file_id=p.file_id AND r.owner=p.location
            WHERE p.kind='product' AND p.name IN ({marks}) AND r.kind='policy_line' AND r.target=a.product
        ))''')
        args.extend([*names,*names])
    if book:
        clauses.append("""EXISTS(SELECT 1 FROM facts b WHERE b.kind='book' AND (b.id=? OR b.name=?)
                          AND b.file_id=a.file_id AND b.location=a.parent)""")
        args.extend((book,book))
    where = ' WHERE ' + ' AND '.join(clauses)
    total = db.execute('SELECT count(*) FROM facts a JOIN files f ON f.id=a.file_id' + where, args).fetchone()[0]
    rows = db.execute(FACT + where + ' ORDER BY a.name,a.id LIMIT ? OFFSET ?', (*args,limit,offset))
    groups = []
    if group in {'edition','status','product','jurisdiction','effective'}:
        groups = [dict(row) for row in db.execute(f'SELECT a.{group} AS value,count(*) AS count FROM facts a '
                                                 'JOIN files f ON f.id=a.file_id' + where +
                                                 f' GROUP BY a.{group} ORDER BY count DESC',args)]
    return {'total':total,'items':[payload(row) for row in rows],'groups':groups,'limit':limit,'offset':offset}


def deterministic_scope(question):
    if not (item := RATE_KIND.search(question)):
        return None
    prefix = question[:item.start()].casefold()
    suffix = question[item.end():].strip(' ?.!\t')
    count = bool(COUNT.search(prefix))
    listing = bool(re.fullmatch(r'(?:find|show|list)(?: me)?(?: all)?(?: [a-z ]+)?\s*',prefix))
    if not count and not listing:
        return None
    filters = {'kind':item[1].lower(),'limit':8 if count else 30}
    unparsed = re.sub(r'^(?:how many|what is the number of|what is the total number of|count|find|show|list)'
                      r'(?: me)?(?: all)?\b','',prefix).strip()
    if unparsed == 'active':
        filters['status'] = 'Active'
        unparsed = ''
    if unparsed in REGIONS:
        filters['jurisdiction'] = REGIONS[unparsed]
        unparsed = ''
    if unparsed:
        return None
    suffix = re.sub(r'^(?:are there|do we have|are defined|exist|are available|are indexed)\b','',suffix,flags=re.I).strip()
    if re.fullmatch(r'(?:are )?active',suffix,re.I):
        filters['status'] = 'Active'
    elif match := re.fullmatch(r'in ["\x27]?([^"\x27]+\.xml)["\x27]?',suffix,re.I):
        filters['path'] = match[1].replace('\\','/')
    elif match := re.fullmatch(r'(?:for\s+)?(?:(personal auto|commercial auto)\s+)?(?:in\s+|for\s+)?([a-z ]+)',suffix,re.I):
        region = match[2].strip().casefold()
        if region not in REGIONS and len(region) != 2:
            return None
        filters['jurisdiction'] = REGIONS.get(region,region.upper())
        if match[1]:
            filters['product'] = match[1]
    elif match := re.fullmatch(r'(?:with )?(?:effective(?: date)?|on)\s+(\d{4}-\d\d-\d\d)',suffix,re.I):
        filters['date'] = match[1]
    elif suffix and suffix.casefold() != 'in the index':
        return None
    return filters


def route(question):
    if deterministic_scope(question):
        return 'exact_count' if COUNT.search(question) else 'ratebook'
    if re.search(r'\b(?:impact|affected|if i change|depends on)\b',question,re.I):
        return 'impact'
    if re.search(r'\b(?:referenced|where .* used|trace|callers|calls this|which.*implement)\b',question,re.I):
        return 'relationship'
    if re.search(r'\b(?:why|quote[ds]?|premium|matching|end.to.end|incorrect|flow)\b',question,re.I):
        return 'hybrid'
    if re.search(r'\b(?:gosu|java|method|class|function)\b|\.(?:gsx?|java)\b',question,re.I):
        return 'code'
    if re.search(r'\b(?:pcf|xml|entity|typelist|configuration)\b',question,re.I):
        return 'xml'
    return 'ratebook' if RATE_KIND.search(question) else 'document'


def infer_target(question):
    if match := re.search(r'[\x60"]([\w./:\\-]+)[\x60"]',question):
        return match[1].replace('\\','/')
    if match := re.search(r'where (?:is|are)\s+(?:the\s+)?(?:(?:rate\s*table|class|method|entity)\s+)?([\w.:-]+)\s+(?:referenced|used|called)',question,re.I):
        return match[1]
    if match := re.search(r'\b([\w.-]+\.(?:gsx?|java|xml|pcf|eti|tti))\b',question,re.I):
        return match[1]
    return None


def resolve(db, edge):
    target, kind = edge['target'], edge['kind']
    if edge['relation'] == 'call_site' or edge['relation'].startswith('pcf_'):
        return 'unresolved_dispatch', []
    if edge['relation'] in {'contains_table','defines_factor'}:
        matches = db.execute('SELECT id FROM facts WHERE file_id=? AND location=? AND kind=? LIMIT 2',
                             (edge['file_id'],target,kind)).fetchall()
    elif kind == 'class' and '.' in target:
        package,name = target.rsplit('.',1)
        matches = db.execute("""SELECT id FROM facts WHERE kind='class' AND name=?
                              AND json_extract(attrs,'$.package')=? LIMIT 2""",(name,package)).fetchall()
    elif kind in {'class','method'}:
        names = db.execute("SELECT id FROM facts WHERE kind=? AND name=? LIMIT 2",(kind,target)).fetchall()
        return ('possible' if names else 'unresolved_binding'), [row[0] for row in names]
    else:
        matches = db.execute('SELECT id FROM facts WHERE file_id=? AND kind=? AND (name=? OR public_id=?) LIMIT 2',
                             (edge['file_id'],kind,target,target)).fetchall()
        if not matches and not re.fullmatch(r'pc:\d+',target,re.I):
            matches = db.execute('SELECT id FROM facts WHERE kind=? AND name=? LIMIT 2',(kind,target)).fetchall()
    ids = [row[0] for row in matches]
    return ('resolved' if len(ids)==1 else 'ambiguous' if ids else 'missing'), ids


def escape_like(value):
    return value.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')


def graph(db,target,direction='both',depth=2,limit=50):
    suffix = escape_like(target)
    seeds = db.execute(FACT + """ WHERE a.name=? OR f.path=? OR f.path LIKE ? ESCAPE '\\'
                               OR (a.kind='method' AND a.name LIKE ? ESCAPE '\\') LIMIT ?""",
                       (target,target,'%/'+suffix,'%.'+suffix,limit)).fetchall()
    edges = {}
    frontier = list(seeds)
    visited = set()
    if direction != 'outbound':
        for ref in db.execute(REF + """ WHERE r.target=? OR r.target LIKE ? ESCAPE '\\' LIMIT ?""",
                              (target,'%.'+suffix,limit)):
            edges[ref['id']] = dict(ref)
    processed = set()
    nodes = {row['id']:payload(row) for row in seeds}
    for _ in range(depth):
        following = []
        for node in frontier:
            if node['id'] in visited or len(edges) >= limit:
                continue
            visited.add(node['id'])
            predicates = []
            args = []
            if direction != 'inbound':
                predicates.append('(r.file_id=? AND r.owner=?)')
                args.extend((node['file_id'],node['location']))
            if direction != 'outbound':
                predicates.append("""(r.target=? OR (r.file_id=? AND r.target IN (?,?)))""")
                args.extend((node['name'],node['file_id'],node['public_id'] or node['name'],node['location']))
            for ref in db.execute(REF + ' WHERE (' + ' OR '.join(predicates) + ") AND r.target<>'' LIMIT ?",
                                  (*args,limit)):
                if len(edges) < limit:
                    edges.setdefault(ref['id'],dict(ref))
        for edge in edges.values():
            if edge['id'] in processed:
                continue
            processed.add(edge['id'])
            resolution, ids = resolve(db,edge)
            edge.update(resolution=resolution,target_ids=ids)
            if direction != 'inbound' and resolution == 'resolved':
                following.extend(db.execute(FACT + ' WHERE a.id=?',(ids[0],)).fetchall())
            if direction != 'outbound' and edge['owner']:
                following.extend(db.execute(FACT + ' WHERE a.file_id=? AND a.location=?',
                                            (edge['file_id'],edge['owner'])).fetchall())
        for node in following:
            nodes[node['id']] = payload(node)
        frontier = following[:limit]
    return {'target':target,'matches':list(nodes.values())[:limit],'edges':list(edges.values()),
            'truncated':len(edges) >= limit}


def symbols(db,name,limit=30):
    rows = db.execute(FACT + """ WHERE a.kind IN ('class','method','xml') AND
                 (a.name=? OR a.name LIKE ? ESCAPE '\\') ORDER BY a.name=? DESC LIMIT ?""",
                      (name,'%.'+escape_like(name),name,limit)).fetchall()
    return [payload(row) for row in rows]


def lexical(db,query,filters,limit):
    terms = list(dict.fromkeys(word for word in re.findall(r'[\w-]+',query.lower())
                              if len(word)>1 and word not in STOPS))[:36]
    if not terms:
        return []
    match = ' OR '.join(f'"{term}"' for term in terms)
    clauses = ['chunk_search MATCH ?','f.status="parsed"']
    params = [match]
    columns = {'project':'f.project','kind':'c.kind','extension':'f.extension','path':'f.path'}
    for key,value in filters.items():
        if key in columns:
            clauses.append(columns[key] + '=?')
            params.append(value)
    query = ('SELECT c.id FROM chunk_search JOIN chunks c ON c.id=chunk_search.rowid '
             'JOIN files f ON f.id=c.file_id WHERE ' + ' AND '.join(clauses)
             + ' ORDER BY bm25(chunk_search,1.0,3.0) LIMIT ?')
    return [row[0] for row in db.execute(query,(*params,limit))]


def retrieval(db,settings,query,filters,model,limit=8,hybrid=True):
    # Keep Guidewire aliases short so expansion preserves identifiers.
    expansion = re.sub(r'\bratebook\b','ratebook rate book',query,flags=re.I)
    if re.search(r'\bmatching\b',query,re.I):
        expansion += ' selection policy line jurisdiction effective'
    if re.search(r'\bquot(?:e|ed|ing)\b',query,re.I):
        expansion += ' quote quoting PolicyPeriod QuoteProcess'
    lexical_ids = lexical(db,expansion,filters,40)
    vector_ids = []
    notices = []
    if hybrid and db.execute('SELECT 1 FROM vector_index LIMIT 1').fetchone():
        try:
            from .vectors import Vectors
            vector_ids = Vectors(settings,model).search(query,filters,24)
        except Exception as error:
            notices.append(f'Semantic retrieval unavailable ({type(error).__name__}).')
    elif hybrid:
        notices.append('Vector ingestion is pending. Results use SQLite full-text search.')
    ranked = defaultdict(float)
    for ids in (lexical_ids,vector_ids):
        for rank,identifier in enumerate(ids,1):
            ranked[identifier] += 1/(35+rank)
    ordered = sorted(ranked,key=lambda identifier:(-ranked[identifier],identifier))
    if not ordered:
        return [], notices
    rows = {row['id']:dict(row) for row in db.execute(
        f"""SELECT c.id,c.body AS text,c.location,c.kind,c.symbol,f.project,f.path,f.extension
            FROM chunks c JOIN files f ON f.id=c.file_id WHERE c.id IN ({','.join('?' for _ in ordered)})""",ordered)}
    seen = set()
    sources = []
    for identifier in ordered:
        if identifier not in rows:
            continue
        row = rows[identifier]
        if any(row[key] != value for key,value in filters.items() if key in row):
            continue
        if row['text'] in seen or SECRET.search(row['path'].rsplit('/',1)[-1]):
            continue
        sources.append(row)
        seen.add(row['text'])
        if len(sources) >= limit:
            break
    return sources, notices


def evidence_for_graph(result):
    return [{'project':edge['project'],'path':edge['path'],'location':edge['location'],'kind':'reference',
             'symbol':edge['target'],'text':f"{edge['relation']} references {edge['target']} ({edge['resolution']})."}
            for edge in result['edges'][:8]]
