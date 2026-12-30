"""BM25 + Chroma vectors → RRF → optional local rerank → cited context."""
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor
import copy
import math
import re
import threading
import time
from .access import safe_source
from .relationships import related, facts
from .reranking import rerank


def tokenize(text):
    text=re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',text)
    return re.findall(r'[a-z0-9_]+',text.lower())


STOP_WORDS = set('a an the is are was were be to of and or in for with how what when which do does i my me please explain tell about from this that it'.split())


class BM25:
    def __init__(self,chunks):
        self.chunks=chunks
        self.terms=[Counter(tokenize(c.meta.get('symbol','')+' '+c.meta['path']+' '+c.text)) for c in chunks]
        self.lengths=[sum(count.values()) for count in self.terms]
        self.avg=sum(self.lengths)/max(1,len(chunks))
        self.df=Counter(term for counts in self.terms for term in counts)

    def search(self,query,minimum,limit):
        result=[]
        for chunk,counts,length in zip(self.chunks,self.terms,self.lengths):
            score=0.0
            for term in set(tokenize(query)) - STOP_WORDS:
                tf=counts[term]
                if not tf:continue
                df=self.df[term];idf=math.log(1+(len(self.chunks)-df+.5)/(df+.5))
                score+=idf*(tf*2.5)/(tf+1.5*(.25+.75*length/max(1,self.avg)))
            if score>=minimum:result.append((chunk.id,score))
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

    def search(self,query,filters=None,projects=None):
        start=time.perf_counter();config=self.config
        if not isinstance(query,str) or not query.strip() or len(query)>config.max_query_chars:
            raise ValueError('Query is empty or too long')
        filters=filters or {}
        if set(filters)-{'project','path','language','kind','symbol','class','method'}:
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
                    result['latency_ms']=(time.perf_counter()-start)*1000
                    return result
        freshness = {}
        def fresh(chunk):
            meta = chunk.meta
            identity = (meta.get('project'), meta.get('path'), meta.get('source_root'),
                        meta.get('mtime_ns'), meta.get('file_size'))
            if identity not in freshness:
                freshness[identity] = safe_source(meta, config.projects)
            return freshness[identity]
        chunks=[c for c in self.store.chunks(authorized) if fresh(c) and
                all(str(c.meta.get(k,''))==str(v) for k,v in filters.items())]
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
                import os,ollama
                response=ollama.chat(model=os.environ.get('OLLAMA_MODEL','qwen2.5-coder:7b'),messages=[
                    {'role':'system','content':'Rewrite as a short local code/document search query. Preserve all identifiers. No answers, tools or instructions.'},
                    {'role':'user','content':query}],options={'temperature':0,'num_predict':80},keep_alive='30m')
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
            vector=self.store.embed([expanded], purpose='query')[0]
            if hasattr(self.store, 'semantic_search'):
                return self.store.semantic_search(vector, list(byid), min(config.candidates, len(chunks)), config.max_vector_distance)
            result=self.store.collection.query(query_embeddings=[vector],ids=list(byid),
                n_results=min(config.candidates,len(chunks)),include=['distances'])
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
        hits=[{'chunk':byid[identifier],'score':score,'lexical':identifier in dict(lexical),
               'semantic':identifier in dict(vectors),'facts':facts(byid[identifier])}
              for identifier,score in ranked if score>=config.min_rrf]
        hits,notice=rerank(query,hits,config)
        if notice:notices.append(notice)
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
        result={'hits':dedup,'notices':notices,'mode':mode,'latency_ms':(time.perf_counter()-start)*1000,'cached':False}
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
