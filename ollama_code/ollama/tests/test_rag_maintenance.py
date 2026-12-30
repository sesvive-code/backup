"""Side-by-side index swaps exercise actual Chroma using fake embeddings."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.main import app
from backend import rag_maintenance as maintenance
from backend import uploads
from rag.active_index import active_directory,pointer_path,select_directory
from rag.config import load_config
from rag.ingestion import sync
from rag.service import Service,get_service
from tests.test_rag import embed


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.base=self.root/'index'/'v2'
        self.sources=self.root/'sources';self.sources.mkdir()
        (self.sources/'policy.md').write_text('# Rotor policy\nZephyr retention interval is 47 days.\n')
        self.configfile=self.root/'rag.json'
        self.configfile.write_text(json.dumps({'directory':str(self.base),'projects':{'general':str(self.sources)},'embedding_revision':'test-embedder'}))
        for mock in [patch.dict('os.environ',{'RAG_CONFIG':str(self.configfile)}),
                     patch('backend.rag_maintenance.DATA_DIR',self.root),
                     patch('backend.rag_maintenance.enqueue'),
                     patch('rag.service._SERVICE',None),
                     patch('backend.rag_maintenance.Service',side_effect=lambda config:Service(config,embed)),
                     patch('rag.service.Service',side_effect=lambda config:Service(config,embed))]:
            mock.start();self.addCleanup(mock.stop)
        self.old=get_service();sync(self.old.store)
        self.client=TestClient(app)

    def start(self,mode='rebuild'):
        response=self.client.post('/api/rag/maintenance',json={'mode':mode,'confirmed':True})
        self.assertEqual(response.status_code,202,response.text)
        return response.json()['id']

    def last(self):return self.client.get('/api/rag/maintenance').json()['last_job']

    def test_rebuild_swaps_only_index_and_reloads_without_restart(self):
        (self.sources/'obsolete.md').write_text('Outdated material to remove from new index.')
        sync(self.old.store)
        (self.sources/'obsolete.md').unlink()
        history=self.root/'indexes'/'uploads.sqlite3';history.parent.mkdir(exist_ok=True);history.write_bytes(b'preserve history')
        original=(self.sources/'policy.md').read_bytes()
        identifier=self.start();maintenance.run_job(identifier)
        job=self.last();self.assertEqual(job['status'],'succeeded',job)
        self.assertEqual(job['processed'],1);self.assertEqual(job['total'],1)
        self.assertEqual(job['backup'],str(self.base))
        selected=load_config().directory
        self.assertNotEqual(selected,self.base)
        self.assertEqual(active_directory(self.base),selected)
        self.assertEqual(load_config(resolve_active=False).directory,self.base)
        new=get_service();self.assertIsNot(new,self.old)
        self.assertEqual(new.store.counts()['files'],1)
        self.assertEqual(self.old.store.counts()['files'],2)
        self.assertTrue(self.base.is_dir())
        self.assertEqual(history.read_bytes(),b'preserve history')
        self.assertEqual((self.sources/'policy.md').read_bytes(),original)
        self.assertTrue(new.search('Zephyr retention')['hits'])
        with self.assertRaisesRegex(ValueError,'Active index changed'):sync(self.old.store)

    def test_failed_rebuild_retains_working_index_and_reports_file(self):
        (self.sources/'broken.pdf').write_bytes(b'not a PDF')
        identifier=self.start();maintenance.run_job(identifier)
        job=self.last();self.assertEqual(job['status'],'failed',job)
        self.assertIn('previous index remains active',job['error'])
        self.assertEqual(active_directory(self.base),self.base)
        self.assertIs(get_service(),self.old)
        self.assertTrue(get_service().search('Zephyr retention')['hits'])
        self.assertTrue((self.sources/'broken.pdf').exists())
        self.assertIn('general/broken.pdf',job['report']['errors'][0])

    def test_refresh_and_confirmation_duplicate_request_and_origin(self):
        response=self.client.post('/api/rag/maintenance',json={'mode':'rebuild'})
        self.assertEqual(response.status_code,400)
        (self.sources/'policy.md').write_text('# Policy\nZephyr retention interval is now 52 days.\n')
        identifier=self.start('refresh')
        self.assertEqual(self.client.post('/api/rag/maintenance',json={'mode':'refresh'}).status_code,409)
        maintenance.run_job(identifier)
        self.assertEqual(self.last()['status'],'succeeded')
        self.assertEqual(self.last()['report']['updated'],1)
        self.assertEqual(active_directory(self.base),self.base)
        self.assertEqual(self.client.post('/api/rag/maintenance',json={'mode':'refresh'},headers={'Origin':'https://outside.example'}).status_code,403)
        self.assertEqual(self.client.post('/api/rag/maintenance',json={'mode':'delete','path':'/tmp'}).status_code,422)

    def test_postgres_rebuild_is_disabled_without_touching_database(self):
        data=json.loads(self.configfile.read_text());data['backend']='postgres';self.configfile.write_text(json.dumps(data))
        result=self.client.get('/api/rag/maintenance').json()
        self.assertFalse(result['rebuild_supported'])
        self.assertEqual(self.client.post('/api/rag/maintenance',json={'mode':'rebuild','confirmed':True}).status_code,400)

    def test_pointer_validation_and_interrupted_job_recovery(self):
        pointer_path(self.base).parent.mkdir(exist_ok=True)
        pointer_path(self.base).write_text(json.dumps({'directory':'../outside'}))
        with self.assertRaises(ValueError):load_config()
        pointer_path(self.base).unlink()
        identifier=self.start()
        with maintenance.db() as connection:
            connection.execute("UPDATE jobs SET status='running' WHERE id=?",(identifier,))
        maintenance.resume_maintenance()
        self.assertEqual(self.last()['status'],'failed')
        self.assertEqual(self.last()['phase'],'Interrupted')
        second=self.start();target=self.base.parent/(self.base.name+'.rebuild-'+second);target.mkdir()
        with maintenance.db() as connection:
            connection.execute("UPDATE jobs SET status='running',target=? WHERE id=?",(str(target),second))
        select_directory(self.base,target)
        maintenance.resume_maintenance()
        self.assertEqual(self.last()['status'],'succeeded')

    def test_upload_waiting_on_prior_index_is_requeued_before_claim(self):
        new=object()
        with patch('rag.service.get_service',side_effect=[self.old,type('Service',(),{'store':new})()]),patch('backend.uploads.enqueue') as enqueue:
            uploads.process_upload('not-yet-claimed')
            enqueue.assert_called_once_with('not-yet-claimed')

    def test_startup_does_not_interrupt_another_live_job(self):
        identifier=self.start()
        with maintenance.db() as connection:connection.execute("UPDATE jobs SET status='running' WHERE id=?",(identifier,))
        with maintenance.job_lock() as locked:
            self.assertTrue(locked)
            maintenance.resume_maintenance()
        self.assertEqual(self.last()['status'],'running')
