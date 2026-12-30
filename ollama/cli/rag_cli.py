#!/usr/bin/env python3
"""Build/update the versioned local hybrid index, inspect it, or retrieve cited evidence."""
import argparse
import json
from rag.service import get_service
from rag.ingestion import sync
from tqdm import tqdm


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['migrate','index','search','status'])
    parser.add_argument('question',nargs='*')
    parser.add_argument('--project',help='Configured project name, not an arbitrary filesystem path')
    args=parser.parse_args()
    if args.command == 'migrate':
        from rag.config import load_config
        config = load_config()
        if config.backend != 'postgres':
            parser.error('migrate requires backend=postgres; local indexes initialize automatically')
        from rag.postgres import migrate
        print(json.dumps(migrate(config), indent=2))
        return 0
    service=get_service()
    if args.command=='index':
        with tqdm(total=0,unit='files',dynamic_ncols=True) as bar:
            def show_progress(done,total,phase):
                bar.set_description_str(phase[:56])
                bar.unit='chunks' if phase.startswith(('Embedding chunks','Adding vectors to Chroma')) else 'files'
                if bar.total != total:
                    bar.reset(total=total)
                bar.n=min(done,total) if total else 0
                bar.refresh()
            report=sync(service.store,[args.project] if args.project else None,progress=show_progress)
        print(json.dumps(report,indent=2))
        return 1 if report['errors'] else 0
    if args.command=='search':
        result=service.search(' '.join(args.question),{'project':args.project} if args.project else {})
        from rag.retrieval import format_context
        print(format_context(result,service.config.max_context_chars))
        print(json.dumps({'latency_ms':round(result['latency_ms'],2),'hits':len(result['hits']),'cached':result['cached']}))
    else:print(json.dumps({'backend':service.config.backend,'directory':str(service.config.directory),'projects':service.config.projects,'files':len(service.store.file_state()),
                          'chunks':len(service.store.chunks())},indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
