"""Deterministic routing, source-backed search and dependency walking."""
import json
import logging
import re
from collections import Counter, defaultdict

from .parsers import SECRET

log = logging.getLogger(__name__)
STOPS = set('a an the of in what where how why is are this that does work explain show me do with can find all for about'.split())
RATE_KIND = re.compile(r'\brate\s*(book|table|routine|factor|scale)s?\b', re.I)
QUOTE = re.compile(r'\b(?:quot(?:e|ed|es|ing|ations?|etion)|premium)\b', re.I)
DOCUMENT_SOURCE = re.compile(r'\b(?:from|in|according to)\s+(?:the\s+)?(?:docs|documentation|training material|manuals?)\b', re.I)
CODE_QUERY = re.compile(r'\b(?:gosu|java|method|class|function|source code|implement(?:ed|ation))\b|\.(?:gsx?|java)\b', re.I)
XML_QUERY = re.compile(r'\b(?:pcf|xml|entity|typelist|configuration)\b', re.I)
CHAT_STOP = STOPS | set('give tell please sample example small simple it its they their them will would should '
                        'could which when some many use using used work works'.split())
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
        clauses.append("""EXISTS(SELECT 1 FROM facts b WHERE b.kind='book' AND (CAST(b.id AS TEXT)=? OR b.name=?)
                          AND b.file_id=a.file_id AND b.location=a.parent)""")
        args.extend((str(book),str(book)))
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
    if DOCUMENT_SOURCE.search(question):
        return 'document'
    if re.search(r'\b(?:referenced|where .* used|trace|callers|calls this|which.*implement)\b',question,re.I):
        return 'relationship'
    code = CODE_QUERY.search(question)
    xml = XML_QUERY.search(question)
    if code and xml:
        return 'hybrid'
    if code:
        return 'code'
    if xml:
        return 'ratebook' if RATE_KIND.search(question) else 'xml'
    if re.match(r'\s*(?:what (?:is|are)|define)\b', question, re.I) and not re.search(
        r'\b(?:edition|effective date|exported|factor value)\b', question, re.I
    ):
        return 'document'
    if RATE_KIND.search(question) and re.search(r'\b(?:edition|effective date|exported|factor value)\b', question, re.I):
        return 'ratebook'
    if QUOTE.search(question) or re.search(r'\b(?:why|matching|end.to.end|incorrect|flow)\b',question,re.I):
        return 'hybrid'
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
        package_field = ("CAST(attrs AS jsonb)->>'package'" if getattr(db, 'is_postgres', False)
                         else "json_extract(attrs,'$.package')")
        matches = db.execute(f"""SELECT id FROM facts WHERE kind='class' AND name=?
                               AND {package_field}=? LIMIT 2""",(name,package)).fetchall()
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
    name = 'a.name COLLATE "C"' if getattr(db, 'is_postgres', False) else 'a.name'
    target_name = 'r.target COLLATE "C"' if getattr(db, 'is_postgres', False) else 'r.target'
    suffix = escape_like(target)
    seeds = db.execute(FACT + f""" WHERE a.name=? OR f.path=? OR lower(f.path) LIKE lower(?) ESCAPE '\\'
                               OR (a.kind='method' AND lower({name}) LIKE lower(?) ESCAPE '\\') LIMIT ?""",
                       (target,target,'%/'+suffix,'%.'+suffix,limit)).fetchall()
    edges = {}
    frontier = list(seeds)
    visited = set()
    if direction != 'outbound':
        for ref in db.execute(REF + f""" WHERE r.target=? OR lower({target_name}) LIKE lower(?) ESCAPE '\\' LIMIT ?""",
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
    column = 'a.name COLLATE "C"' if getattr(db, 'is_postgres', False) else 'a.name'
    rows = db.execute(FACT + f""" WHERE a.kind IN ('class','method','xml') AND
                 (a.name=? OR lower({column}) LIKE lower(?) ESCAPE '\\') ORDER BY a.name=? DESC LIMIT ?""",
                      (name,'%.'+escape_like(name),name,limit)).fetchall()
    return [payload(row) for row in rows]


def lexical(db,query,filters,limit):
    terms = list(dict.fromkeys(word for word in re.findall(r'[\w-]+',query.lower())
                              if len(word)>1 and word not in STOPS))[:36]
    if not terms:
        return []
    postgres = getattr(db, 'is_postgres', False)
    match = ' OR '.join(f'"{term}"' for term in terms)
    if postgres:
        search = "websearch_to_tsquery('simple', ?)"
        clauses = [f'c.search_document @@ {search}']
        source = 'chunks c'
        rank = f'ts_rank(c.search_document, {search}) DESC, c.id'
    else:
        clauses = ['chunk_search MATCH ?']
        source = 'chunk_search JOIN chunks c ON c.id=chunk_search.rowid'
        rank = 'bm25(chunk_search,1.0,3.0)'
    clauses.append("f.status='parsed'")
    params = [match]
    columns = {'project':'f.project','kind':'c.kind','extension':'f.extension','path':'f.path'}
    for key,value in filters.items():
        if key in columns:
            clauses.append(columns[key] + '=?')
            params.append(value)
    if postgres:
        params.append(match)
    query = (f'SELECT c.id FROM {source} JOIN files f ON f.id=c.file_id WHERE '
             + ' AND '.join(clauses) + f' ORDER BY {rank} LIMIT ?')
    return [row[0] for row in db.execute(query,(*params,limit))]


def retrieval(db,settings,query,filters,model,limit=8,hybrid=True):
    # Keep Guidewire aliases short so expansion preserves identifiers.
    expansion = re.sub(r'\bratebook\b','ratebook rate book',query,flags=re.I)
    if re.search(r'\bguidewire\b', query, re.I) and re.search(r'\bPC\b', query, re.I):
        expansion += ' PolicyCenter'
    if re.search(r'\bmatching\b',query,re.I):
        expansion += ' selection policy line jurisdiction effective'
    if QUOTE.search(query):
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
        notices.append('Vector ingestion is pending. Results use full-text search.')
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


def chat_terms(text):
    text = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', text)
    text = re.sub(r'\bratebook\b', 'rate book', text, flags=re.I)
    return {word for word in re.findall(r'\w+', text.casefold()) if len(word)>1 and word not in CHAT_STOP}


def chat_retrieval(db, settings, question, query, filters, model):
    """Start with the likely source type and widen the search when evidence is weak."""
    requested = chat_terms(question) or chat_terms(query)
    terms = requested - {'guidewire','policycenter'} or requested
    context_terms = chat_terms(query) - terms
    preferred = filters.get('kind')
    candidates, notices = [], []

    def search(scope, *, hybrid=False):
        hits, warnings = retrieval(db, settings, query[:2000], scope, model, limit=12, hybrid=hybrid)
        candidates.extend(hits)
        notices.extend(warnings)

    def matches(source):
        return terms & chat_terms(f"{source['symbol']} {source['path']} {source['text']}")

    def strong_evidence():
        if not candidates:
            return False
        minimum = max(1, (len(terms)*3+4)//5)
        return any(len(matches(source))>=minimum for source in candidates)

    if preferred == 'document' and not filters.get('path') and 'documents' in settings.sources:
        search({**filters, 'project':'documents'})
    if not strong_evidence() or preferred != 'document':
        search(filters, hybrid=True)
    if preferred and not filters.get('path') and not strong_evidence() and not DOCUMENT_SOURCE.search(question):
        search({key:value for key,value in filters.items() if key != 'kind'})
    mixed = []
    if not filters and CODE_QUERY.search(question) and XML_QUERY.search(question):
        mixed = ['code', 'ratebook' if RATE_KIND.search(question) else 'xml']
        for kind in mixed:
            if not any(source['kind']==kind for source in candidates):
                search({'kind':kind})

    unique = {source['id']:source for source in candidates}
    coverage = {identifier:matches(source) for identifier,source in unique.items()}
    frequencies = Counter(term for covered in coverage.values() for term in covered)

    def relevance(item):
        identifier, source = item
        weighted = sum(1 / frequencies[term] ** .5 for term in coverage[identifier])
        named = len(terms & chat_terms(source['symbol']))
        context = len(context_terms & chat_terms(f"{source['symbol']} {source['text']}"))
        return weighted + .25*named + .15*(source['kind'] == preferred) + .08*min(context, 4)

    ranked = sorted(unique.items(), key=relevance, reverse=True)
    if not mixed and sum(bool(coverage[identifier]) for identifier, _ in ranked) >= 2:
        ranked = [item for item in ranked if coverage[item[0]]]
    if mixed:
        leading = [next((item for item in ranked if item[1]['kind']==kind), None) for kind in mixed]
        leading = [item for item in leading if item is not None]
        ranked = leading + [item for item in ranked if item not in leading]
    chosen, overflow, paths, seen = [], [], Counter(), set()
    for _,source in ranked:
        fingerprint = ' '.join(re.findall(r'\w+', source['text'].casefold()))
        if not fingerprint or fingerprint in seen:
            continue
        seen.add(fingerprint)
        path = (source['project'], source['path'])
        if not filters.get('path') and paths[path]>=2:
            overflow.append(source)
        else:
            chosen.append(source)
            paths[path] += 1
    return (chosen+overflow)[:7], list(dict.fromkeys(notices))


def ratebook_concept(db, settings, question):
    """Answer common Rate Book definitions from identifiable training excerpts."""
    if not re.match(r'^\s*(?:what (?:is|are)|define|explain)\s+(?:an?\s+)?rate\s*books?\b', question, re.I):
        return None
    wants_quote = bool(QUOTE.search(question))
    if re.search(r'\d|\b(?:our|my|specific|edition|xml|gosu|custom|implemented|compare|which|why|after|before|incorrect)\b', question, re.I):
        return None
    if not wants_quote and not re.fullmatch(
        r'\s*(?:what (?:is|are)|define|explain)\s+(?:an?\s+)?rate\s*books?[?.!\s]*', question, re.I
    ):
        return None
    filters = {'kind':'document'}
    if 'documents' in settings.sources:
        filters['project'] = 'documents'
    definitions, _ = retrieval(db, settings, 'rate book consists rate tables rate routines',
                               filters, None, limit=12, hybrid=False)
    definition = next((item for item in definitions if all(
        re.search(pattern, item['text'], re.I) for pattern in (
            r'\brate\s*books?\b', r'\brate tables\b', r'\brate routines\b',
            r'\b(?:group|consists? of|container for)\b',
        )
    )), None)
    if definition is None:
        return None
    answer = 'A Rate Book in Guidewire PolicyCenter groups the rate tables and rate routines used to rate a policy. [S1]'
    sources = [dict(definition, id='S1')]
    result = {'status':'documentation_answer', 'answer':answer, 'sources':sources}
    if wants_quote:
        matches, _ = retrieval(db, settings, 'rate book matching attributes policy line jurisdiction effective date activation date',
                               filters, None, limit=12, hybrid=False)
        match = next((item for item in matches if all(
            re.search(pattern, item['text'], re.I) for pattern in (
                r'\brate book matching attributes\b', r'\bpolicy line\b',
                r'\bcoverage reference date\b', r'\bactivation date\b', r'\bjurisdiction\b',
                r'\bunderwriting company\b', r'\boffering\b',
            )
        )), None)
        if match is None:
            return None
        sources.append(dict(match, id='S2'))
        result['explanation'] = (
            'When a quote is rated, PolicyCenter looks for a Rate Book that matches the policy line and the '
            'applicable dates. Carrier configuration can also use jurisdiction, underwriting company, or offering '
            'to narrow the match. [S2] The selected book supplies the tables and routines used in rating. [S1]'
        )
        if re.search(r'\bfactor values\b', definition['text'], re.I) and re.search(r'\balgorithm\b', definition['text'], re.I):
            result['explanation'] += ' The tables hold factors and the routines define how to use them in the calculation. [S1]'
    return result


def entity_concept(db, settings, question):
    """Use the data model guide and an indexed Gosu field access for introductory questions."""
    if not re.match(r'^\s*(?:what (?:is|are)|define|explain)\s+(?:an?\s+)?entit(?:y|ies)\b', question, re.I):
        return None
    if re.search(r'\b(?:custom|create|extend|compare|why|our|my|which)\b', question, re.I):
        return None
    filters = {'kind':'document'}
    if 'documents' in settings.sources:
        filters['project'] = 'documents'
    hits, _ = retrieval(db, settings, 'data model metadata definitions data entities persist database',
                        filters, None, limit=12, hybrid=False)
    definition = next((item for item in hits if re.search(
        r'\bmetadata definitions\b.*\bentities\b.*\bpersist\b.*\bdatabase\b',
        item['text'], re.I | re.S
    )), None)
    if definition is None:
        return None
    result = {
        'status':'documentation_answer',
        'answer':'In PolicyCenter, an entity is a data-model type representing a business record, such as an account. '
                 'The entity metadata defines the record’s fields, and persistent entities are stored in the application database. [S1]',
        'sources':[dict(definition, id='S1')],
    }
    if re.search(r'\b(?:sample|smalple|example|code)\b', question, re.I):
        candidates, _ = retrieval(db, settings, 'account.AccountStatus', {'kind':'code','extension':'.gs'},
                                  None, limit=15, hybrid=False)
        usage = next((item for item in candidates if re.search(r'\baccount\.AccountStatus\b', item['text'], re.I)), None)
        if usage is None:
            return None
        result['sources'].append(dict(usage, id='S2'))
        result['explanation'] = (
            'The data-model metadata defines which fields an entity has. [S1] '
            'In the example, account is an existing Account entity, and AccountStatus is one of its fields. '
            'Gosu reads the field with dot notation and stores the value in the local variable status. [S2]'
        )
        result['example'] = {'language':'Gosu', 'code':'var status = account.AccountStatus'}
    return result


def policycenter_concept(db, settings, question):
    if not re.fullmatch(
        r'\s*(?:(?:what is|define)\s+(?:guidewire\s+)?pc(?:\s+(?:in|for)\s+guidewire)?'
        r'|what does\s+pc\s+stand for(?:\s+in\s+guidewire)?)[?.!\s]*', question, re.I
    ):
        return None
    filters = {'kind':'document'}
    if 'documents' in settings.sources:
        filters['project'] = 'documents'
    hits, _ = retrieval(db, settings, 'Guidewire PolicyCenter PC policy administration',
                        filters, None, limit=12, hybrid=False)
    definition = next((item for item in hits if re.search(
        r'\bPolicy\s*Center\s*\(PC\).*\bpolicy administration\b', item['text'], re.I | re.S
    )), None)
    if definition is None:
        return None
    result = {'status':'documentation_answer',
              'answer':'In Guidewire, PC stands for PolicyCenter, the policy administration application. [S1]',
              'sources':[dict(definition, id='S1')]}
    workflows, _ = retrieval(db, settings, 'policy submission quote bind issue policy lifecycle',
                             filters, None, limit=8, hybrid=False)
    workflow = next((item for item in workflows if all(re.search(
        rf'\b{term}\b', item['text'], re.I
    ) for term in ('submission','quote','bind','issue'))), None)
    if workflow:
        result['sources'].append(dict(workflow, id='S2'))
        result['explanation'] = (
            'PolicyCenter supports the steps insurers use to create and issue a policy. For a new policy, '
            'the insurer starts a submission, gathers the policy information, and generates a quote. '
            'If the quote is accepted, the insurer can bind the coverage and issue the policy. [S2]'
        )
    return result


def evidence_for_graph(result):
    return [{'project':edge['project'],'path':edge['path'],'location':edge['location'],'kind':'reference',
             'symbol':edge['target'],'text':f"{edge['relation']} references {edge['target']} ({edge['resolution']})."}
            for edge in result['edges'][:8]]
