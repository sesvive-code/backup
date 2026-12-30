"""Read-only specialists for evidence retrieval inside a selected Rate Book."""
import json
import re

from fastapi import HTTPException

from .intelligence import retrieval
from .parsers import tag
from .rating import routine_detail, source_export, table, value

IGNORED = {'this','that','with','does','from','what','which','selected','rate','book','tell',
           'about','works','work','how','and','the','please','explain','show','give','logic'}
CODE_REQUEST = re.compile(r'\b(?:code|gosu|java|function|method|premium|rating|routine|calculat\w*|cap\w*)\b',re.I)
DOC_REQUEST = re.compile(r'\b(?:doc\w*|guide|manual|why|when|how|explain|matching|behavior)\b',re.I)


def terms(text):
    separated = re.sub(r'(?<=[a-z])(?=[A-Z])',' ',text)
    return set(re.findall(r'[a-z][a-z0-9]{2,}',separated.lower()))-IGNORED


def evidence(book, kind, symbol, location, text):
    return {'project':book['project'],'path':book['path'],'kind':kind,'symbol':symbol,
            'location':location,'text':text[:1150]}


def ratebook_agent(db, settings, model, book, query):
    requested=terms(query)
    tree=source_export(db,settings,book)
    routines=[]
    for row in db.execute("SELECT id,name,location,line FROM facts WHERE kind='routine' AND file_id=? AND parent=?",
                          (book['file_id'],book['location'])):
        node=tree.find(row['location'])
        if node is None:
            continue
        labels=[item.text for item in node.iter()
                if tag(item) in {'FunctionName','TableCode','Code','Name','InScopeValue'} and item.text]
        score=4*len(requested & terms(row['name']))+3*len(requested & terms(' '.join(labels)))
        if row['name'].casefold() in query.casefold():
            score+=20
        if score:
            routines.append((score,row))
    selected=[row for _,row in sorted(routines,key=lambda entry:(-entry[0],entry[1]['line']))[:2]]
    sources=[]
    resolved=[]
    table_names=[]
    for row in selected:
        try:
            detail=routine_detail(db,settings,row['id'],allow_gosu_failure=True)
        except HTTPException:
            continue
        resolved.append(detail)
        step_evidence=[]
        for step in detail['steps']:
            operands=[]
            for operand in step['operands']:
                fields=operand['fields']
                operand_text=' '.join(fields[key] for key in ('OperatorType','FunctionName','TableCode','InScopeParam',
                                                               'InScopeValue','ConstantValue','VariableName') if fields.get(key))
                if fields.get('TableCode'):
                    table_names.append(fields['TableCode'])
                if operand_text:
                    operands.append(f"XML {operand['line']}: {operand_text}")
            if operands:
                text='; '.join(operands)
                step_evidence.append((len(requested & terms(text)),step['line'],text))
        step_evidence.sort(key=lambda item:(-item[0],item[1]))
        if step_evidence:
            _,line,text=step_evidence[0]
            sources.append(evidence(book,'ratebook',row['name'],f"{row['location']} · step line {line}",
                                    f"Routine {row['name']}. {text}"))
    for name in dict.fromkeys(table_names):
        if len(sources)>=3:
            break
        result=db.execute("""SELECT id,location,line FROM facts WHERE kind='table' AND file_id=?
                             AND parent=? AND name=? LIMIT 2""",(book['file_id'],book['location'],name)).fetchall()
        if len(result)!=1:
            continue
        info=table(db,settings,result[0]['id'])
        columns=', '.join(f"{item['role']} {item['name']}" for item in info['columns'])
        row_sample='; '.join(json.dumps(item['values'],ensure_ascii=False) for item in info['rows'][:2])
        sources.append(evidence(book,'ratebook',name,f"{result[0]['location']} · line {result[0]['line']}",
                                f"{name}: {columns}. Direct exported rows: {len(info['rows'])}. Sample: {row_sample}"))
    if not sources:
        count=db.execute("SELECT count(*) FROM facts WHERE kind='book' AND file_id=?",(book['file_id'],)).fetchone()[0]
        if count==1:
            sources,_=retrieval(db,settings,query,{'project':book['project'],'path':book['path']},model,limit=3,hybrid=False)
    return sources,resolved


def code_agent(db, settings, query, model, routines):
    requested=terms(query)
    found=[]
    notices=[]
    for routine in routines:
        if routine.get('gosu_error'):
            notices.append(routine['gosu_error'])
        for function in routine['gosu']:
            for match in function['matches']:
                if not match['excerpts']:
                    continue
                score=len(requested & terms(function['signature']))
                excerpt=match['excerpts'][0]
                found.append((score,{'project':match['project'],'path':match['path'],'kind':'code',
                                     'symbol':match['symbol'],'location':excerpt['location'],
                                     'text':f"XML function reference {function['signature']} at lines "
                                     f"{', '.join(map(str,function['xml_lines']))} in {routine['routine']['path']}.\n"
                                     +excerpt['body']}))
    found.sort(key=lambda item:-item[0])
    if found:
        return [source for _,source in found[:3]],notices
    if re.search(r'\b(?:gosu|java|class|method|function|source code)\b',query,re.I):
        sources,_=retrieval(db,settings,query,{'kind':'code'},model,limit=2,hybrid=False)
        for source in sources:
            source['text']='Repository code search result. No direct Rate Book link was established.\n'+source['text']
        return sources,notices
    return [],notices


def document_agent(db, settings, model, book, query):
    search=f"{query} {book['product'] or ''}".strip()
    sources,notices=retrieval(db,settings,search,{'kind':'document'},model,limit=2)
    for source in sources:
        source['text']='General documentation context. Verify applicability to this edition in the XML.\n'+source['text']
    return sources,notices


def coordinate(db, settings, model, book, query, summary):
    ratebooks,routines=ratebook_agent(db,settings,model,book,query)
    evidence_groups=[('Rate Book',[summary,*ratebooks])]
    notices=[]
    if CODE_REQUEST.search(query):
        sources,warnings=code_agent(db,settings,query,model,routines)
        evidence_groups.append(('Code',sources))
        notices.extend(warnings)
    if DOC_REQUEST.search(query):
        sources,warnings=document_agent(db,settings,model,book,query)
        evidence_groups.append(('Documents',sources))
        notices.extend(warnings)
    sources=[]
    seen=set()
    for agent, group in evidence_groups:
        for source in group:
            key=(source['project'],source['path'],source['location'])
            if key not in seen:
                sources.append(dict(source,id=f'S{len(sources)+1}',agent=agent,text=source['text'][:1150]))
                seen.add(key)
    return sources, list(dict.fromkeys(notices)),[{'name':name,'sources':sum(item['agent']==name for item in sources)}
                                               for name,_ in evidence_groups]
