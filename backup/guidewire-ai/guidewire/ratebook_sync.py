"""Send individual indexed Rate Book exports to the local destination API."""
import gzip
import hashlib
import json
import os
from collections import defaultdict
from copy import deepcopy
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from lxml import etree

from .db import connect, dataset_id
from .intelligence import FACT
from .parsers import tag
from .rating import ref, source_export

DESTINATION = 'http://127.0.0.1:8002'
BOOKS = """SELECT a.id,a.name,a.edition,a.jurisdiction,a.product,a.effective,a.status,
           f.project,f.path FROM facts a JOIN files f ON f.id=a.file_id
           WHERE a.kind='book' ORDER BY a.name,a.edition,a.id"""


def destination_url():
    address = os.environ.get('GUIDEWIRE_RATEBOOK_DESTINATION', DESTINATION).rstrip('/')
    url = urlsplit(address)
    if (url.scheme != 'http' or url.hostname not in {'127.0.0.1', 'localhost', '::1'}
            or url.username is not None or url.path or url.query or url.fragment):
        raise RuntimeError('Configure a local Rate Book Destination HTTP address')
    return address


def book_xml(tree, book_node):
    root = tree.getroot()
    if root is book_node:
        return etree.tostring(root, encoding='unicode', with_tail=False)

    definitions = {}
    factor_rows = defaultdict(list)
    for node in root:
        if tag(node).endswith('RateFactorRow'):
            factor_rows[ref(node, 'RateTable')].append(node)
        if public_id := node.get('public-id'):
            definitions[public_id] = node

    selected = {book_node}
    identifiers = set()
    pending = [book_node]
    while pending:
        for node in pending.pop().iter():
            public_id = node.get('public-id')
            if not public_id or public_id in identifiers:
                continue
            identifiers.add(public_id)
            dependencies = factor_rows.get(public_id, ())
            if public_id in definitions:
                dependencies = (*dependencies, definitions[public_id])
            for item in dependencies:
                if item not in selected and (tag(item) != 'RateBook' or item is book_node):
                    selected.add(item)
                    pending.append(item)

    export = etree.Element(root.tag, attrib=root.attrib, nsmap=root.nsmap)
    for node in root:
        if node in selected:
            export.append(deepcopy(node))
    return etree.tostring(export, encoding='unicode', with_tail=False)


def send_book(settings, book_id):
    dataset = dataset_id(settings)
    with connect(settings) as db:
        book = db.execute(FACT + " WHERE a.kind='book' AND a.id=?", (book_id,)).fetchone()
        if book is None:
            raise HTTPException(404, 'Rate Book not found')
        tree = source_export(db, settings, book)
        node = tree.find(book['location'])
        if node is None or tag(node) != 'RateBook':
            raise HTTPException(409, 'The indexed Rate Book could not be found in its export')
        identity = json.dumps([dataset, book['project'], book['path'], book['public_id'] or book['location']])
        key = hashlib.sha256(identity.encode()).hexdigest()
        fields = ('name','edition','jurisdiction','product','effective','status','project','path')
        packet = {field:book[field] for field in fields}
        packet.update(xml=book_xml(tree, node), public_id=book['public_id'])
    body = gzip.compress(json.dumps(packet, ensure_ascii=False).encode(), compresslevel=5, mtime=0)
    address = destination_url()
    try:
        response = httpx.put(f'{address}/api/ratebooks/{key}', content=body,
                             headers={'Content-Type':'application/gzip'}, timeout=60, trust_env=False)
        response.raise_for_status()
        receipt = response.json()
        if receipt['id'] != key or receipt['result'] not in {'created','updated','unchanged'}:
            raise ValueError('Invalid destination receipt')
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(502, 'Rate Book Destination did not accept the export. Check that it is running.') from error
    return {'id':key, 'result':receipt['result'], 'destination':address}
