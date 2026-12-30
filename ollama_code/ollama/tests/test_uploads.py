"""Upload lifecycle tests use temporary sources/indexes and fake embeddings."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile
from fastapi.testclient import TestClient
from backend.main import app
from backend import uploads
from rag.config import Config
from rag.store import Store
from rag.retrieval import Retriever
from tests.test_rag import embed


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.config=Config(directory=self.root/'index',projects={key:str(self.root/key) for key in uploads.CATEGORIES})
        self.store=Store(self.config,embed)
        self.service=SimpleNamespace(store=self.store,config=self.config)
        for name,value in [('backend.uploads.DATA_DIR',self.root),('backend.uploads.load_config',lambda:self.config),
                           ('backend.uploads.enqueue',lambda identifier:None),('rag.service.get_service',lambda:self.service)]:
            mock=patch(name,value);mock.start();self.addCleanup(mock.stop)
        self.client=TestClient(app)

    def upload(self,category='general',name='guide.md',content=b'# Rotor policy\nThe zephyr retention interval is 47 days.\n'):
        return self.client.post('/api/uploads',data={'category':category},files={'file':(name,content)})

    def test_persist_index_retrieve_and_cross_category_dedup(self):
        result=self.upload();self.assertEqual(result.status_code,202,result.text)
        row=result.json();self.assertEqual(row['status'],'queued')
        self.assertFalse((Path(self.config.projects['general'])/row['path']).exists())
        uploads.process_upload(row['id'])
        listing=self.client.get('/api/uploads').json()
        self.assertEqual(listing['uploads'][0]['status'],'indexed')
        self.assertGreater(listing['uploads'][0]['chunks'],0)
        self.assertTrue((Path(self.config.projects['general'])/row['path']).exists())
        hits=Retriever(self.store).search('zephyr retention interval',projects=['general'])['hits']
        self.assertTrue(hits)
        self.assertEqual(hits[0]['chunk'].meta['path'],row['path'])
        self.assertEqual(self.upload().json()['id'],row['id'])
        self.assertNotEqual(self.upload(category='rating_docs').json()['id'],row['id'])
        self.assertEqual(self.client.get('/api/uploads?category=general').json()['total'],1)

    def test_invalid_inputs_and_same_origin(self):
        for category,name,data in [('secrets','guide.txt',b'a'),('general','../x.md',b'a'),
                                   ('general','token.json',b'{}'),('general','x.exe',b'binary'),
                                   ('general','x.txt',b'')]:
            response=self.upload(category,name,data)
            self.assertEqual(response.status_code,400,response.text)
        response=self.client.post('/api/uploads',data={'category':'general'},files={'file':('x.txt',b'a')},headers={'Origin':'https://external.example'})
        self.assertEqual(response.status_code,403)
        self.config.max_file_bytes=8
        self.assertEqual(self.upload(content=b'123456789').status_code,413)
        self.assertEqual(self.client.post('/api/uploads',json={}).status_code,415)

    def test_secrets_and_empty_text_never_publish(self):
        secret=self.upload(content=b'client_secret = "private-value-123"').json()
        uploads.process_upload(secret['id'])
        empty=self.upload(name='blank.md',content=b' \n\n').json()
        uploads.process_upload(empty['id'])
        rows=self.client.get('/api/uploads').json()['uploads']
        self.assertTrue(all(r['status']=='failed' for r in rows))
        self.assertFalse(self.store.chunks())
        self.assertFalse((Path(self.config.projects['general'])/secret['path']).exists())
        self.assertNotIn('private-value-123',json.dumps(rows))

    def test_retry_after_embedding_failure_preserves_source(self):
        row=self.upload().json()
        with patch.object(self.store,'replace_file',side_effect=RuntimeError('private internal error')):
            uploads.process_upload(row['id'])
        listing=self.client.get('/api/uploads').json()['uploads'][0]
        self.assertEqual(listing['status'],'failed')
        self.assertNotIn('private internal error',listing['error'])
        response=self.client.post('/api/uploads/'+row['id']+'/retry',json={})
        self.assertEqual(response.status_code,202,response.text)
        uploads.process_upload(row['id'])
        self.assertEqual(self.client.get('/api/uploads').json()['uploads'][0]['status'],'indexed')
        self.assertEqual(self.client.post('/api/uploads/'+row['id']+'/retry',json={}).status_code,400)

    def test_invalid_ratebook_xml_and_archive_limits(self):
        row=self.upload('ratebooks','invalid.xml',b'<root/>').json()
        uploads.process_upload(row['id'])
        self.assertEqual(self.client.get('/api/uploads').json()['uploads'][0]['status'],'failed')
        self.assertFalse((Path(self.config.projects['ratebooks'])/row['path']).exists())
        payload=io.BytesIO()
        with zipfile.ZipFile(payload,'w') as archive:
            for n in range(3001):archive.writestr(f'{n}.xml','x')
        row=self.upload(name='oversized.docx',content=payload.getvalue()).json()
        uploads.process_upload(row['id'])
        self.assertIn('processing limits',self.client.get('/api/uploads').json()['uploads'][0]['error'])

    def test_resume_only_pending_and_general_question_scope(self):
        row=self.upload().json()
        uploads.update(row['id'],status='indexing')
        with patch('backend.uploads.enqueue') as enqueue:
            uploads.resume_uploads()
            enqueue.assert_called_once_with(row['id'])
        with patch('rag.answering.answer_question',return_value={'answer':'General cited answer'}) as answer:
            response=self.client.post('/api/knowledge/ask',json={'question':'Explain retention','project':'general'})
            self.assertEqual(response.status_code,200)
            self.assertEqual(answer.call_args.kwargs['projects'],['general'])
            self.client.post('/api/knowledge/ask',json={'question':'Across every category'})
            self.assertIsNone(answer.call_args.kwargs['projects'])

    def test_unicode_filename_respects_filesystem_byte_limit(self):
        row=self.upload(name='知'*100+'.md').json()
        self.assertLess(len(row['path'].encode('utf-8')),255)
        uploads.process_upload(row['id'])
        self.assertEqual(self.client.get('/api/uploads').json()['uploads'][0]['status'],'indexed')

    def test_upload_history_rechecks_current_index_and_allows_retry(self):
        row=self.upload().json();uploads.process_upload(row['id'])
        self.assertEqual(self.client.get('/api/uploads').json()['uploads'][0]['status'],'indexed')
        self.store.delete_file('general',row['path'])
        shown=self.client.get('/api/uploads').json()['uploads'][0]
        self.assertEqual(shown['status'],'failed')
        self.assertEqual(shown['chunks'],0)
        self.assertIn('current RAG index',shown['error'])
        self.assertEqual(self.client.post('/api/uploads/'+row['id']+'/retry',json={}).status_code,202)
        uploads.process_upload(row['id'])
        self.assertEqual(self.client.get('/api/uploads').json()['uploads'][0]['status'],'indexed')

    def test_reupload_restores_a_missing_source_in_existing_history(self):
        row=self.upload().json();uploads.process_upload(row['id'])
        (Path(self.config.projects['general'])/row['path']).unlink()
        restored=self.upload().json()
        self.assertEqual(restored['id'],row['id'])
        self.assertEqual(restored['status'],'queued')
        uploads.process_upload(row['id'])
        self.assertEqual(self.client.get('/api/uploads').json()['uploads'][0]['status'],'indexed')

    def test_generic_xlsx_values_are_indexed(self):
        payload=io.BytesIO()
        staging=self.root/'uploads'/'staging';staging.mkdir(parents=True,exist_ok=True)
        (staging/'broken-neighbor.xlsx').write_bytes(b'not a workbook')
        with zipfile.ZipFile(payload,'w') as archive:
            archive.writestr('xl/sharedStrings.xml','<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Test_RR</t></si></sst>')
            archive.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Retention" r:id="rId1"/></sheets></workbook>')
            archive.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
            archive.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Zephyr retention</t></is></c><c r="B1"><v>47</v></c></row></sheetData></worksheet>')
        row=self.upload(name='retention.xlsx',content=payload.getvalue()).json()
        uploads.process_upload(row['id'])
        chunks=self.store.chunks(['general'])
        self.assertTrue(chunks)
        self.assertIn('Retention!row 1',chunks[0].meta['location'])
        self.assertIn('47',chunks[0].text)
