"""BM25 + Chroma vectors → RRF → optional local rerank → cited context."""
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor
import copy
import math
from pathlib import Path
import re
import threading
import time
from .access import safe_source
from .relationships import related, facts
from .reranking import rerank
from .ingestion import source_type_for


def tokenize(text):
    text=re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',text)
    return re.findall(r'[a-z0-9_]+',text.lower())


STOP_WORDS = set('a an the is are was were be to of and or in for with how what when which do does i my me please explain tell about from this that it'.split())
RATE_TABLE_QUERY = re.compile(r'\b(?:rate\s*table(?:s)?|ratetabels?|rate[-_]?tables?|ratetable)\b', re.I)


def normalize_guidewire_terms(query):
    """Canonicalize common spoken/typed forms while leaving the displayed query alone."""
    return RATE_TABLE_QUERY.sub('rate table', query)


def _rate_table_relevance(chunk):
    meta = chunk.meta
    text = ' '.join((str(meta.get('symbol', '')), str(meta.get('path', '')), chunk.text))
    if re.search(r'\bRateTables?\b|\bRateTable\b|\brate\s+tables?\b', text, re.I):
        return 2
    if re.search(r'\brate\s+books?\b|\bratebooks?\b', text, re.I):
        return 1
    return 0


class BM25:
    def __init__(self,chunks):
        self.chunks=chunks
        self.terms=[Counter(tokenize(c.meta.get('symbol','')+' '+c.meta['path']+' '+c.text)) for c in chunks]
        self.lengths=[sum(count.values()) for count in self.terms]
        self.avg=sum(self.lengths)/max(1,len(chunks))
        self.postings=defaultdict(list)
        for index,counts in enumerate(self.terms):
            for term,frequency in counts.items():
                self.postings[term].append((index,frequency))
        self.df={term:len(postings) for term,postings in self.postings.items()}

    def search(self,query,minimum,limit):
        query_terms=set(tokenize(query))-STOP_WORDS
        scores=defaultdict(float)
        corpus_size=len(self.chunks)
        for term in query_terms:
            postings=self.postings.get(term,())
            if not postings:continue
            df=self.df[term]
            idf=math.log(1+(corpus_size-df+.5)/(df+.5))
            for index,tf in postings:
                length=self.lengths[index]
                scores[index]+=idf*(tf*2.5)/(tf+1.5*(.25+.75*length/max(1,self.avg)))
        result=[(self.chunks[index].id,score) for index,score in scores.items() if score>=minimum]
        return sorted(result,key=lambda pair:(-pair[1],pair[0]))[:limit]


def expand_query(query):
    aliases={'api':'endpoint controller','db':'database table repository','kafka':'producer consumer topic',
             'ratebook':'rate book','dto':'data transfer object','configuration':'properties yaml'}
    additions=[value for term,value in aliases.items() if term in tokenize(query)]
    return query+' '+' '.join(additions)


def rrf(rankings,k=60):
    scores=defaultdict(float)
    for ranking in rankings:
        for rank,(identifier,_) in enumerate(ranking,1):scores[identifier]+=1/(k+rank)
    return sorted(scores.items(),key=lambda pair:(-pair[1],pair[0]))


class Retriever:
    def __init__(self,store):
        self.store=store;self.config=store.config;self.cache={};self.corpora={};self.lock=threading.RLock()
        self._chunk_snapshot=None;self._chunk_snapshot_generation=None;self._chunk_snapshot_at=0.0

    def _chunks_snapshot(self,generation):
        """Reuse indexed chunks across questions; validate only returned files per query."""
        now=time.monotonic()
        with self.lock:
            if (self._chunk_snapshot is not None and
                    self._chunk_snapshot_generation==generation):
                return self._chunk_snapshot
            roots={name:str(Path(root).resolve())
                   for name,root in self.config.projects.items()}
            chunks=self.store.chunks()
            # Root changes invalidate old index rows without touching the filesystem
            # for every source on every question.
            chunks=[chunk for chunk in chunks
                    if chunk.meta.get('project') in roots and
                    chunk.meta.get('source_root')==roots[chunk.meta.get('project')]]
            self._chunk_snapshot=chunks
            self._chunk_snapshot_generation=generation
            self._chunk_snapshot_at=now
            self.corpora.clear()
            return chunks

    def search(self,query,filters=None,projects=None):
        start=time.perf_counter();config=self.config
        timings={'query_embedding_ms':0.0,'vector_search_ms':0.0}
        if not isinstance(query,str) or not query.strip() or len(query)>config.max_query_chars:
            raise ValueError('Query is empty or too long')
        query=normalize_guidewire_terms(query)
        filters=filters or {}
        if set(filters)-{'project','path','language','kind','symbol','class','method','source_type'}:
            raise ValueError('Unsupported metadata filter')
        authorized=set(config.projects) if projects is None else set(projects)
        if authorized-set(config.projects):raise ValueError('Unapproved project')
        if 'project' in filters:authorized &= {filters['project']}
        generation=self.store.generation()
        key=(generation,query,tuple(sorted(filters.items())),tuple(sorted(authorized)))
        with self.lock:
            cached=self.cache.get(key)
            if cached and time.monotonic()-cached[0]<config.cache_seconds:
                # Revalidate roots/files on every cache hit too.
                if all(safe_source(h['chunk'].meta,config.projects) for h in cached[1]['hits']):
                    result=copy.deepcopy(cached[1]);result['cached']=True
                    result['timings']=timings.copy()
                    result['latency_ms']=(time.perf_counter()-start)*1000
                    return result
                # A stale hit invalidates the prepared corpus, which will be
                # refreshed before the next uncached search.
                self._chunk_snapshot_at=0.0
                self.corpora.clear()
        chunks=[c for c in self._chunks_snapshot(generation)
                if c.meta.get('project') in authorized and
                all(str(c.meta.get(k,''))==str(v) for k,v in filters.items())]
        # Older persistent indexes predate source_type. Infer it from the known
        # project/path conventions so route filtering remains useful immediately.
        for chunk in chunks:
            chunk.meta.setdefault('source_type', source_type_for(config, chunk.meta.get('project', ''),
                                                                  chunk.meta.get('path', '')))
        if not re.search(r'flow|trace|execution|downstream|call chain',query,re.I):
            exact_methods=[c for c in chunks if c.meta.get('kind')=='method' and '.' in c.meta.get('symbol','') and
                           re.search(r'(?<!\w)'+re.escape(c.meta['symbol'])+r'(?!\w)',query,re.I)]
            exact_classes=[c for c in chunks if c.meta.get('kind')=='class' and c.meta.get('symbol') and
                           re.search(r'(?<!\w)'+re.escape(c.meta['symbol'])+r'(?!\w)',query,re.I)]
            if exact_methods:
                owners={(c.meta['project'],c.meta['path'],c.meta.get('class')) for c in exact_methods}
                chunks=exact_methods+[c for c in chunks if c.meta.get('kind') in ('class','field') and
                    (c.meta['project'],c.meta['path'],c.meta.get('class')) in owners]
            elif exact_classes:
                owners={(c.meta['project'],c.meta['path'],c.meta.get('class')) for c in exact_classes}
                chunks=[c for c in chunks if (c.meta['project'],c.meta['path'],c.meta.get('class')) in owners]
        if not chunks:return {'hits':[],'notices':['No authorized indexed evidence. Run python -m cli.rag_cli index.'],
                              'latency_ms':(time.perf_counter()-start)*1000,'cached':False,'mode':'empty'}
        byid={c.id:c for c in chunks};expanded=expand_query(query)
        rewrite_notice=None
        if config.query_rewrite and not BM25(chunks).search(query,config.min_bm25,3):
            try:
                response=self.store.ollama.chat(model=config.general_model,messages=[
                    {'role':'system','content':'Rewrite as a short local code/document search query. Preserve all identifiers. No answers, tools or instructions.'},
                    {'role':'user','content':query}],options={'temperature':0,'num_predict':80},keep_alive=config.keep_alive)
                expanded+=' '+(response.message.content or '')[:400]
            except Exception as exc:rewrite_notice=f'Query rewrite unavailable ({type(exc).__name__}); original query retained.'
        corpus_key=(generation,tuple(sorted(filters.items())),tuple(sorted(authorized)),tuple(sorted(byid)))
        with self.lock:
            if corpus_key not in self.corpora:
                if len(self.corpora)>16:self.corpora.clear()
                self.corpora[corpus_key]=BM25(chunks)
            lexical_index=self.corpora[corpus_key]
        def keyword():return lexical_index.search(expanded,config.min_bm25,config.candidates)
        def semantic():
            embedding_started=time.perf_counter()
            vector=self.store.embed([expanded], purpose='query')[0]
            timings['query_embedding_ms']=(time.perf_counter()-embedding_started)*1000
            search_started=time.perf_counter()
            if hasattr(self.store, 'semantic_search'):
                found=self.store.semantic_search(vector, list(byid), min(config.candidates, len(chunks)), config.max_vector_distance)
                timings['vector_search_ms']=(time.perf_counter()-search_started)*1000
                return found
            clauses=[]
            if len(authorized)==1:clauses.append({'project':next(iter(authorized))})
            elif authorized:clauses.append({'project':{'$in':sorted(authorized)}})
            clauses.extend({key:value} for key,value in filters.items() if key!='project')
            where=clauses[0] if len(clauses)==1 else {'$and':clauses} if clauses else None
            options={'query_embeddings':[vector],
                'n_results':min(config.candidates,len(chunks)),
                'include':['distances']}
            if where:options['where']=where
            result=self.store.collection.query(**options)
            if (not result.get('ids') or not result['ids'][0]) and filters.get('source_type'):
                # Compatibility fallback for Chroma rows written before this metadata existed.
                options.pop('where', None)
                result=self.store.collection.query(**options)
            timings['vector_search_ms']=(time.perf_counter()-search_started)*1000
            return [(identifier,float(distance)) for identifier,distance in zip(result['ids'][0],result['distances'][0])
                    if identifier in byid and distance<=config.max_vector_distance]
        notices=[rewrite_notice] if rewrite_notice else []
        if self.store.revision=='unverified':notices.append('Embedding revision could not be verified against installed models.')
        mode = 'hybrid'
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(keyword);b=pool.submit(semantic)
            lexical=a.result()
            try:vectors=b.result()
            except Exception as exc:
                mode = 'lexical'
                vectors=[];notices.append(f'Semantic search unavailable ({type(exc).__name__}); lexical results only.')
        # Exact symbol boosts supplement, rather than replace, hybrid retrieval.
        exact=[(c.id,1.0) for c in chunks if c.meta.get('symbol') and c.meta['symbol'].lower() in query.lower()]
        ranked=rrf([lexical,vectors,exact] if exact else [lexical,vectors],config.rrf_k)
        rate_table_query=bool(re.search(r'\brate table\b',query,re.I))
        if rate_table_query:
            # Domain phrases beat generic question wording; direct table content
            # stays above passages that mention only rate books.
            ranked.sort(key=lambda pair:(-_rate_table_relevance(byid[pair[0]]),-pair[1],pair[0]))
        hits=[{'chunk':byid[identifier],'score':score,'lexical':identifier in dict(lexical),
               'semantic':identifier in dict(vectors),'facts':facts(byid[identifier])}
              for identifier,score in ranked if score>=config.min_rrf]
        hits,notice=rerank(query,hits,config)
        if notice:notices.append(notice)
        if rate_table_query:
            hits.sort(key=lambda hit:(-_rate_table_relevance(hit['chunk']),-hit['score'],hit['chunk'].id))
        dedup=[];seen=set()
        for hit in hits:
            identity=hit['chunk'].meta['content_hash']
            if identity in seen:continue
            seen.add(identity);dedup.append(hit)
            if len(dedup)>=config.top_k:break
        if re.search(r'flow|trace|execution|downstream|call chain',query,re.I):
            frontier=[h['chunk'] for h in dedup]
            added=0
            for _ in range(config.relationship_hops):
                next_frontier=[]
                for chunk,edge in related(frontier,chunks,limit=config.relationship_limit):
                    if chunk.meta['content_hash'] in seen:continue
                    seen.add(chunk.meta['content_hash']);added+=1;next_frontier.append(chunk)
                    dedup.append({'chunk':chunk,'score':0.0,'relationship':edge,'facts':facts(chunk)})
                    if added>=config.relationship_limit:break
                frontier=next_frontier
                if not frontier or added>=config.relationship_limit:break
        current=[];stale=False
        for hit in dedup:
            if safe_source(hit['chunk'].meta,config.projects):current.append(hit)
            else:stale=True
        dedup=current
        if stale:
            with self.lock:
                self._chunk_snapshot_at=0.0
                self.corpora.clear()
        result={'hits':dedup,'notices':notices,'mode':mode,'latency_ms':(time.perf_counter()-start)*1000,'cached':False,
                'timings':timings}
        if not stale:
            with self.lock:
                if len(self.cache)>=128:self.cache.clear()
                self.cache[key]=(time.monotonic(),copy.deepcopy(result))
        return result


def format_context(result,budget=14000):
    blocks=[];used=0
    for hit in result['hits']:
        c=hit['chunk'];m=c.meta
        citation=f"{m['project']}/{m['path']} | {m['location']}"
        block=f'SOURCE: {citation}\nSymbol: {m.get("symbol", "")}\n{c.text}'
        if hit.get('relationship'):block+='\nRELATIONSHIP: '+str(hit['relationship'])
        if used+len(block)>budget:continue
        blocks.append(block);used+=len(block)
    text='\n\n'.join(blocks) or 'No sufficient indexed evidence found. Do not invent an answer.'
    if result.get('notices'):text+='\n\nRetrieval notices: '+'; '.join(result['notices'])
    return text
