import hashlib
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rag.config import Config
from rag.store import Store
from rag.ingestion import sync
from rag.retrieval import Retriever,rrf,format_context
from rag.chunking import chunk_file
from rag.relationships import facts,related
from rag.sql_policy import is_readonly
from agent_framework.action_policy import requires_approval,grant,ensure_key

FIXTURES=Path(__file__).parent/'fixtures/rag'


def embed(texts):
    vectors=[]
    from rag.retrieval import tokenize
    for text in texts:
        vector=[0.0]*32
        for word in tokenize(text):vector[int(hashlib.sha256(word.encode()).hexdigest()[:8],16)%32]+=1
        length=math.sqrt(sum(v*v for v in vector)) or 1
        vectors.append([v/length for v in vector])
    return vectors


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.sources=self.root/'sources';self.sources.mkdir()
        for path in FIXTURES.iterdir():
            if path.is_file():
                (self.sources/path.name).write_bytes(path.read_bytes())
        self.calls=[]
        def counted(texts):self.calls.append(len(texts));return embed(texts)
        self.config=Config(directory=self.root/'index',projects={'orders':str(self.sources)},auto_refresh=False,
                           max_vector_distance=.8,min_bm25=.3)
        self.store=Store(self.config,counted)
        self.addCleanup(self.store.client._system.stop)

    def test_incremental_changes_deletes_and_embedding_cache(self):
        first=sync(self.store)
        self.assertGreater(first['added'],0);self.assertFalse(first['errors'],first)
        calls=len(self.calls);unchanged=sync(self.store);self.assertEqual(len(self.calls),calls)
        self.assertEqual(unchanged['unchanged'],first['added'])
        self.assertFalse(unchanged['errors'],unchanged)
        path=self.sources/'sample.py';path.write_text(path.read_text()+'\ndef extra_method():\n    return 42\n')
        changed=sync(self.store);self.assertEqual(changed['updated'],1)
        self.assertEqual(changed['unchanged'],first['added']-1)
        self.assertFalse(changed['errors'],changed)
        path.unlink();deleted=sync(self.store);self.assertEqual(deleted['deleted'],1)
        self.assertFalse(any(c.meta['path']=='sample.py' for c in self.store.chunks()))

    def test_retry_unindexed_includes_oversized_lines_and_preserves_indexed_files(self):
        sync(self.store)
        before=self.store.file_state()
        (self.sources/'sample.py').unlink()
        path=self.sources/'LongLine.gs'
        path.write_text('var value = "' + 'alpha ' * 300 + 'endMarker"\n')
        report=sync(self.store,unindexed_only=True)
        self.assertFalse(report['errors'],report)
        self.assertEqual(report['added'],1)
        self.assertEqual(report['deleted'],0)
        after=self.store.file_state()
        self.assertEqual({key:after[key] for key in before},before)
        chunks=[chunk for chunk in self.store.chunks() if chunk.meta['path']==path.name]
        self.assertGreater(len(chunks),1)
        self.assertTrue(all(chunk.meta['line_start']==chunk.meta['line_end']==1 for chunk in chunks))
        self.assertTrue(any('endMarker' in chunk.text for chunk in chunks))

    def test_exact_symbols_hybrid_and_citations(self):
        sync(self.store);retriever=Retriever(self.store)
        result=retriever.search('OrderService.createOrder',{'project':'orders'})
        self.assertTrue(result['hits'])
        self.assertEqual(result['hits'][0]['chunk'].meta['symbol'],'OrderService.createOrder')
        text=format_context(result);self.assertIn('OrderService.java | lines',text)
        self.assertTrue(any(hit['lexical'] for hit in result['hits']))
        self.assertTrue(retriever.search('OrderService.createOrder',{'project':'orders'})['cached'])
        self.assertFalse(retriever.search('unseenwordqx',{'language':'pdf'})['hits'])
        with self.assertRaises(ValueError):retriever.search('order',projects=['private'])

    def test_source_lines_and_relationship_evidence(self):
        sync(self.store);chunks=self.store.chunks()
        controller=next(c for c in chunks if c.meta.get('symbol')=='OrderController.create')
        edges=related([controller],chunks)
        self.assertTrue(any(c.meta.get('symbol')=='OrderService.createOrder' for c,e in edges))
        service=next(c for c in chunks if c.meta.get('symbol')=='OrderService.createOrder')
        self.assertTrue(any(f['kind']=='produces' and f['target']=='orders.created' for f in facts(service)))
        self.assertTrue(any(c.meta.get('symbol')=='OrderConsumer.receive' for c,e in related([service],chunks)))
        for c in chunks:
            if c.meta['line_start']:
                lines=(self.sources/c.meta['path']).read_text().splitlines()
                actual='\n'.join(lines[c.meta['line_start']-1:c.meta['line_end']]).strip()
                self.assertEqual(actual,c.text)

    def test_secret_and_symlink_exclusions_and_freshness(self):
        (self.sources/'gmail_token.json').write_text('{"token":"private"}')
        (self.sources/'secrets.py').write_text('password="dont_index_this"')
        outside=self.root/'outside.py';outside.write_text('private_material')
        (self.sources/'escape.py').symlink_to(outside)
        sync(self.store)
        names={c.meta['path'] for c in self.store.chunks()}
        self.assertNotIn('gmail_token.json',names);self.assertNotIn('secrets.py',names);self.assertNotIn('escape.py',names)
        retriever=Retriever(self.store);result=retriever.search('OrderProcessor')
        self.assertTrue(result['hits'])
        (self.sources/'sample.py').write_text('changed source content')
        result=retriever.search('OrderProcessor')
        self.assertFalse(any(h['chunk'].meta['path']=='sample.py' for h in result['hits']))

    def test_duplicate_content_reuses_embeddings(self):
        (self.sources/'same.txt').write_text('same unique text')
        (self.sources/'copy.txt').write_text('same unique text')
        report=sync(self.store)
        self.assertGreaterEqual(report['duplicates'],1)
        result=Retriever(self.store).search('same unique text')
        selected=[h for h in result['hits'] if h['chunk'].text=='same unique text']
        self.assertEqual(len(selected),1)

    def test_pdf_extraction_and_page_citation(self):
        import pymupdf
        path=self.sources/'guide.pdf'
        with pymupdf.open() as doc:
            page=doc.new_page();page.insert_text((72,72),'A parameter set supplies rating context.')
            doc.save(path)
        chunks=list(chunk_file(path,'orders',self.sources))
        self.assertEqual(chunks[0].meta['location'],'page 1')
        self.assertIn('parameter set',chunks[0].text)

    def test_rrf_combines_rankings(self):
        scores=rrf([[('a',3),('b',2)],[('b',.1)]])
        self.assertEqual(scores[0][0],'b')


class PolicyTests(unittest.TestCase):
    def test_sql_query_validation(self):
        for sql in ['SELECT count(*) FROM orders','WITH x AS (SELECT 1) SELECT * FROM x']:
            self.assertTrue(is_readonly(sql),sql)
        for sql in ['DROP TABLE orders','SELECT 1; DELETE FROM orders','SELECT * INTO copied FROM orders',
                    'WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x',"SELECT pg_sleep(99)"]:
            self.assertFalse(is_readonly(sql),sql)

    def test_exact_action_approval_and_replay_prevention(self):
        ensure_key();calls=[]
        @requires_approval
        def send_gmail(to,subject,body):calls.append(to);return 'sent'
        args={'to':'user@example.com','subject':'test','body':'hello'}
        with self.assertRaises(PermissionError):send_gmail(**args)
        token=grant('send_gmail',args)
        with self.assertRaises(PermissionError):send_gmail(**{**args,'body':'changed'},approval_token=token)
        self.assertEqual(send_gmail(**args,approval_token=token),'sent')
        with self.assertRaises(PermissionError):send_gmail(**args,approval_token=token)
        self.assertEqual(calls,['user@example.com'])



class LiveAdapterTests(unittest.TestCase):
    def test_mcp_registers_rag_and_protected_actions(self):
        import asyncio
        from assistant import mcp_server
        tools=asyncio.run(mcp_server.mcp.list_tools())
        names={t.name for t in tools}
        self.assertTrue({'retrieve_knowledge','trace_code_flow','read_teams_chat','get_schema','send_gmail'}<=names)
        tool=next(t for t in tools if t.name=='send_gmail')
        self.assertIn('approval_token',tool.inputSchema['properties'])

    def test_schema_read_only_and_direct_send_denied(self):
        from assistant import mcp_server
        from unittest.mock import MagicMock
        cursor=MagicMock();cursor.fetchall.return_value=[('orders','id','integer')]
        connection=MagicMock();connection.cursor.return_value=cursor
        with patch.object(mcp_server,'get_connection',return_value=connection):
            self.assertIn('orders(id integer)',mcp_server.get_schema())
        from integrations import gmail_tools
        with patch.object(gmail_tools,'gmail_service') as service:
            with self.assertRaises(PermissionError):gmail_tools.send_gmail('a@example.com','subject','body')
            service.assert_not_called()


if __name__=="__main__":unittest.main()
