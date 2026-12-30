"""PostgreSQL snapshot and lookup for Gosu declarations."""
import argparse
import os
import re
from contextlib import contextmanager

from .config import Settings
from .db import connect, dataset_id
from .intelligence import FACT, payload

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS rating;
CREATE TABLE IF NOT EXISTS rating.gosu_snapshots (
    dataset text PRIMARY KEY,
    updated_at timestamptz NOT NULL DEFAULT now(),
    method_count integer NOT NULL
);
CREATE TABLE IF NOT EXISTS rating.gosu_declarations (
    dataset text NOT NULL REFERENCES rating.gosu_snapshots(dataset),
    method_id bigint NOT NULL,
    function_name text NOT NULL,
    name text NOT NULL,
    project text NOT NULL,
    path text NOT NULL,
    line integer NOT NULL,
    attrs jsonb NOT NULL,
    excerpts jsonb NOT NULL,
    PRIMARY KEY(dataset, method_id)
);
CREATE INDEX IF NOT EXISTS gosu_function_name
    ON rating.gosu_declarations(dataset,function_name);
"""
LOOKUP = """
SELECT name, project, path, line, attrs, excerpts
FROM rating.gosu_declarations
WHERE dataset=%s AND function_name=%s
ORDER BY path, line
"""


def enabled():
    return os.environ.get('GUIDEWIRE_GOSU_POSTGRES','').casefold() in {'1','true'}


@contextmanager
def postgres():
    import psycopg2

    host = os.environ.get('PGHOST','127.0.0.1')
    if host not in {'127.0.0.1','localhost','::1'}:
        raise ValueError('Use a local PostgreSQL host for the Gosu index')
    connection = psycopg2.connect(host=host,dbname=os.environ.get('PGDATABASE','rating'),
                                  user=os.environ.get('PGUSER','postgres'),connect_timeout=5,
                                  application_name='guidewire-gosu')
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def indexed_excerpts(db, method):
    return [dict(chunk) for chunk in db.execute("""
        SELECT body,location FROM chunks WHERE file_id=? AND symbol=? ORDER BY id
    """,(method['file_id'],method['name'])) if
        (match := re.match(r'lines (\d+)',chunk['location'])) and
        method['line'] <= int(match[1]) <= method['attrs'].get('end_line',method['line'])][:6]


def candidates(connection, dataset, name):
    from psycopg2.extras import RealDictCursor
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(LOOKUP,(dataset,name))
        return cursor.fetchall()


def sync(settings):
    from psycopg2.extras import Json, execute_values

    dataset = dataset_id(settings)
    with connect(settings) as source, postgres() as destination, destination.cursor() as cursor:
        source.execute('BEGIN')
        cursor.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('guidewire-gosu:'+dataset,))
        cursor.execute(SCHEMA)
        cursor.execute('INSERT INTO rating.gosu_snapshots(dataset,method_count) VALUES (%s,0) ON CONFLICT DO NOTHING',(dataset,))
        cursor.execute('DELETE FROM rating.gosu_declarations WHERE dataset=%s',(dataset,))
        rows = source.execute(FACT + " WHERE a.kind='method' AND f.extension IN ('.gs','.gsx') ORDER BY a.id")
        total = 0
        while batch := rows.fetchmany(250):
            values=[]
            for record in batch:
                method=payload(record)
                values.append((dataset,method['id'],method['name'].rsplit('.',1)[-1],method['name'],
                               method['project'],method['path'],method['line'],Json(method['attrs']),
                               Json(indexed_excerpts(source,method))))
            execute_values(cursor,"""INSERT INTO rating.gosu_declarations
                (dataset,method_id,function_name,name,project,path,line,attrs,excerpts) VALUES %s""",values)
            total += len(values)
        cursor.execute('UPDATE rating.gosu_snapshots SET method_count=%s,updated_at=now() WHERE dataset=%s',(total,dataset))
    return total


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['sync'])
    parser.parse_args()
    try:
        count=sync(Settings.load())
    except Exception as error:
        parser.exit(1,f'PostgreSQL sync failed ({type(error).__name__}). Check driver installation and local PG connection settings.\n')
    print(f'Synced {count:,} Gosu declarations into rating.gosu_declarations.')


if __name__=='__main__':
    main()
