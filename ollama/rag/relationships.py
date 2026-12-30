"""Conservative source facts. A candidate link is never labelled a resolved call."""
import re


def facts(chunk):
    result=[];meta=chunk.meta
    patterns={
        'endpoint':r'@(?:Get|Post|Put|Patch|Delete|Request)Mapping\s*\([^\n]*|@(?:app|router)\.(?:get|post|put|delete)\([^\n]*',
        'implements':r'\b(?:implements|extends)\s+([\w., <>]+)',
        'table':r'@Table\s*\(\s*name\s*=\s*["\x27]([^"\x27]+)|\b(?:FROM|JOIN|INTO|UPDATE)\s+([\w.]+)',
        'produces':r'\.send\s*\(\s*["\x27]([^"\x27]+)',
        'consumes':r'@KafkaListener\s*\([^)]*topics\s*=\s*["\x27]([^"\x27]+)',
        'config':r'\$\{([^}:]+)|(?:getenv|environ\.get)\s*\(\s*["\x27]([^"\x27]+)',
        'http':r'https?://[^\s"\x27<>]+',
        'type_reference':r'\b([A-Z][A-Za-z0-9_]+)\b',
        'call':r'\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*\(',
    }
    for kind,pattern in patterns.items():
        for match in re.finditer(pattern,chunk.text,re.I if kind=='table' else 0):
            target='.'.join(g for g in match.groups() if g) if match.groups() else match.group()
            result.append({'kind':kind,'target':target,'evidence':match.group(),
                           'line':meta['line_start']+chunk.text[:match.start()].count('\n') if meta['line_start'] else 0,
                           'source_id':chunk.id,'resolved':False})
    return result


def related(seeds,chunks,limit=6):
    """Follow exact identifier/topic evidence with explicit uncertainty, bounded size."""
    output=[];seen={c.id for c in seeds}
    symbols={}
    for c in chunks:
        if c.meta.get('symbol'):symbols.setdefault(c.meta['symbol'],[]).append(c)
    def symbol_matches(name,seed):
        candidates=symbols.get(name,[])
        local=[c for c in candidates if c.meta['project']==seed.meta['project']]
        return local or candidates
    for seed in seeds:
        for fact in facts(seed):
            targets=[]
            if fact['kind']=='call':
                receiver,_,method=fact['target'].rpartition('.')
                owner=seed.meta.get('class') if receiver in ('self','this') else receiver
                exact=symbol_matches(owner+'.'+method,seed)
                if exact:targets=[(c,'symbol reference; runtime dispatch unverified') for c in exact]
                else:
                    # Resolve receiver type only when a declaration is present in this file.
                    filetext='\n'.join(c.text for c in chunks if c.meta['project']==seed.meta['project'] and c.meta['path']==seed.meta['path'])
                    declared=re.search(r'\b(\w+)\s+'+re.escape(receiver)+r'\s*[;=,)]',filetext)
                    if declared:
                        exact=symbol_matches(declared.group(1)+'.'+method,seed)
                        if exact:targets=[(c,'declared receiver type; runtime dispatch unverified') for c in exact]
                    if not targets:
                        targets=[(c,'candidate method match, unresolved receiver') for c in chunks if c.meta.get('method')==method]
            elif fact['kind'] in ('produces','consumes'):
                other='consumes' if fact['kind']=='produces' else 'produces'
                targets=[(c,'matching literal Kafka topic; runtime delivery unverified') for c in chunks
                         if any(f['kind']==other and f['target']==fact['target'] for f in facts(c))]
            elif fact['kind']=='type_reference':
                targets=[(c,'explicit type reference; not proof of invocation') for c in symbol_matches(fact['target'],seed)
                         if c.meta.get('kind')=='class']
            elif fact['kind']=='implements':
                names=re.findall(r'\b[A-Z]\w*',fact['target'])
                targets=[(c,'explicit type reference') for c in chunks if c.meta.get('class') in names]
            for target,status in targets:
                if target.id in seen:continue
                seen.add(target.id);output.append((target,{'from':seed.id,'kind':fact['kind'],'target':fact['target'],
                    'source_line':fact['line'],'from_source':seed.meta['project']+'/'+seed.meta['path'],'status':status}))
                if len(output)>=limit:return output
    return output
