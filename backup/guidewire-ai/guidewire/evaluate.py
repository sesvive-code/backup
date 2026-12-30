"""Cross-check the current index against direct source traversal."""
import argparse
import json
import time
from pathlib import Path

from lxml import etree

from .config import Settings
from .db import connect, status
from .intelligence import graph, inventory, retrieval
from .models import Ollama


def source_totals(root):
    totals={'book':0,'table':0,'texas_table':0}
    errors=[]
    for path in sorted(root.rglob('*.xml')):
        try:
            parser=etree.XMLParser(resolve_entities=False,no_network=True,load_dtd=False)
            xml=etree.parse(path,parser)
            for book in xml.xpath('//*[local-name()="RateBook" and *[local-name()="BookCode"]]'):
                tables=book.xpath('./*[local-name()="RateTables"]/*[local-name()="RateTable"]')
                totals['book']+=1
                totals['table']+=len(tables)
                jurisdiction=book.xpath('./*[local-name()="BookJurisdiction"]/text()')
                if jurisdiction and jurisdiction[0].strip().upper()=='TX':
                    totals['texas_table']+=len(tables)
        except (OSError,etree.XMLSyntaxError):
            errors.append(path.relative_to(root).as_posix())
    return totals,errors


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--vectors',action='store_true')
    options=cli.parse_args()
    start=time.perf_counter()
    settings=Settings.load()
    model=Ollama(settings)
    corpus=settings.sources.get('ratebooks')
    expected,unreadable=source_totals(corpus) if corpus and corpus.is_dir() else ({},[])
    checks=[]
    cases=[
        ('ZoneImportToolsArgs',{'extension':'.gs'},'ZoneImportToolsArgs.gs'),
        ('WebMessageWorksheet',{'extension':'.pcf'},'WebMessageWorksheet.pcf'),
        ('Overview of Rating in Guidewire',{'kind':'document','extension':'.pptx'},
         '744664964-Overview-of-Rating-in-Guidewire.pptx'),
    ]
    try:
        with connect(settings) as db:
            snapshot=status(db,settings)
            observed={key:inventory(db,kind=kind,project='ratebooks',jurisdiction=jurisdiction,limit=1)['total']
                      for key,kind,jurisdiction in [('book','book',None),('table','table',None),('texas_table','table','TX')]}
            for question,filters,expected_path in cases:
                tick=time.perf_counter()
                hits,notices=retrieval(db,settings,question,filters,model,limit=5,hybrid=options.vectors)
                files=list(dict.fromkeys(Path(entry['path']).name for entry in hits))
                checks.append({'query':question,'expected_file':expected_path,'files':files,
                               'known_source_found':expected_path in files,
                               'known_source_precision':(int(expected_path in files)/len(files) if files else 0),
                               'retrieval_ms':round(1000*(time.perf_counter()-tick),2),'notices':notices})
            relationships=graph(db,'PersonalAuto',depth=4,limit=70)
            graph_verified=any(edge['resolution']=='resolved' and edge['target']=='PersonalAutoLine'
                               for edge in relationships['edges'])
    finally:
        model.close()
    counts_match=bool(expected and expected==observed and not unreadable)
    print(json.dumps({'ratebook_xml':expected,'ratebook_sql':observed,'xml_read_errors':unreadable,
                      'counts_match':counts_match,'cases':checks,'explicit_product_line_link':graph_verified,
                      'structured_scan_complete':snapshot['structured_scan_complete'],
                      'files':snapshot['files'],'chunks':snapshot['chunks'],
                      'embedded_chunks':snapshot['embedded_chunks'],
                      'elapsed_seconds':round(time.perf_counter()-start,2)},indent=2))
    return 0 if counts_match and graph_verified and all(case['known_source_found'] for case in checks) else 1


if __name__=='__main__':
    raise SystemExit(main())
