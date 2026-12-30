"""An isolated Chroma collection per model revision and vector dimension."""
import hashlib
import json
import os
from array import array

import chromadb
from chromadb.config import Settings as ChromaSettings
from .db import dataset_id


class Vectors:
    def __init__(self, settings, model):
        cfg = settings.ollama
        installed = model.require(cfg['embedding'])
        identity = [installed['name'],installed['digest'],cfg['dimensions'],'raw-text-v1',dataset_id(settings)]
        self.contract = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        os.environ.setdefault('ANONYMIZED_TELEMETRY','False')
        client = chromadb.HttpClient(host=settings.chroma['host'],port=settings.chroma['port'],
                                     settings=ChromaSettings(anonymized_telemetry=False,
                                                             chroma_server_ssl_enabled=False))
        metadata = {'model':identity[0], 'revision':identity[1], 'dimensions':cfg['dimensions'], 'contract':self.contract}
        self.collection = client.get_or_create_collection(
            'guidewire_' + self.contract[:40], embedding_function=None, metadata=metadata,
            configuration={'hnsw':{'space':'cosine'}})
        if any(self.collection.metadata.get(key) != value for key,value in metadata.items()):
            raise ValueError('Chroma metadata contradicts the current embedding contract')
        self.model = model

    def activate(self, db):
        db.executemany('INSERT INTO index_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', [
            ('vector_model', self.collection.metadata['model']),
            ('vector_contract', self.contract),
        ])

    def add(self, db, rows):
        hashes = {row['id']: hashlib.sha256(row['body'].encode()).hexdigest() for row in rows}
        pairs = {hashes[row['id']]:row['body'] for row in rows}
        cached = {}
        if not pairs:
            return
        placeholders = ','.join('?' for _ in pairs)
        for row in db.execute(
            f'SELECT digest,embedding FROM vector_cache WHERE contract=? AND digest IN ({placeholders})',
            (self.contract, *pairs),
        ):
            vector = array('f')
            vector.frombytes(row['embedding'])
            cached[row['digest']] = list(vector)
        missing = [key for key in pairs if key not in cached]
        if missing:
            vectors = self.model.embed([pairs[key] for key in missing], wait=120, background=True)
            updates = dict(zip(missing,vectors))
            cached.update(updates)
            db.executemany('INSERT INTO vector_cache VALUES(?,?,?) ON CONFLICT DO NOTHING',
                           [(self.contract,key,array('f',values).tobytes()) for key,values in updates.items()])
        self.collection.upsert(ids=[str(row['id']) for row in rows],
                               embeddings=[cached[hashes[row['id']]] for row in rows],
                               metadatas=[{'project':row['project'], 'kind':row['kind'],
                                           'extension':row['extension'], 'path':row['path']} for row in rows])
        entries = [(self.contract,row['id']) for row in rows]
        db.executemany('INSERT INTO vector_index VALUES(?,?) ON CONFLICT DO NOTHING', entries)
        db.executemany('DELETE FROM vector_errors WHERE contract=? AND chunk_id=?', entries)

    def remove_obsolete(self, db):
        ids = [row[0] for row in db.execute('SELECT chunk_id FROM vector_deletions WHERE contract=? LIMIT 128',
                                           (self.contract,))]
        if ids:
            self.collection.delete(ids=[str(value) for value in ids])
            db.executemany('DELETE FROM vector_deletions WHERE contract=? AND chunk_id=?',
                           [(self.contract,value) for value in ids])
        return len(ids)

    def search(self, query, filters, limit):
        vector = self.model.embed([query], wait=2)[0]
        conditions = [{key:value} for key,value in filters.items() if key in {'project','kind','extension','path'}]
        options = {'where':conditions[0] if len(conditions)==1 else {'$and':conditions}} if conditions else {}
        results = self.collection.query(query_embeddings=[vector], n_results=limit, include=['distances'], **options)
        return [int(value) for value,distance in zip(results['ids'][0],results['distances'][0]) if distance <= 0.5]
