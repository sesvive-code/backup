"""Export a SQLite metadata snapshot as PostgreSQL SQL, or stream it into PostgreSQL."""
import argparse
import gzip
import io
import sqlite3
from pathlib import Path

from .config import Settings
from .postgres_metadata import IDENTITIES, SCHEMA, TABLES, connect_postgres, initialize

LOCK = 'SELECT pg_advisory_xact_lock(207197260, 1);'
EMPTY_TARGET = '''
DO $$
BEGIN
 IF EXISTS (SELECT FROM files UNION ALL SELECT FROM index_state UNION ALL SELECT FROM facts
            UNION ALL SELECT FROM refs UNION ALL SELECT FROM chunks UNION ALL SELECT FROM vector_index
            UNION ALL SELECT FROM vector_cache UNION ALL SELECT FROM vector_deletions UNION ALL SELECT FROM jobs
            UNION ALL SELECT FROM vector_errors UNION ALL SELECT FROM history) THEN
  RAISE EXCEPTION 'The Guidewire target already contains data';
 END IF;
END;
$$;
'''
COPY_ESCAPES = str.maketrans({'\\': r'\\', '\t': r'\t', '\n': r'\n', '\r': r'\r'})


def copy_field(value):
    if value is None:
        return r'\N'
    if isinstance(value, bytes):
        value = r'\x' + value.hex()
    return str(value).translate(COPY_ESCAPES)


def table_data(snapshot, table):
    cursor = snapshot.execute(f'SELECT * FROM {table}')
    columns = ','.join(column[0] for column in cursor.description)
    command = f'COPY guidewire.{table} ({columns}) FROM STDIN'
    return command, cursor


def batches(cursor):
    while rows := cursor.fetchmany(256):
        yield ''.join('\t'.join(map(copy_field, row)) + '\n' for row in rows), len(rows)


def identities(snapshot):
    chunk_sequence = snapshot.execute("SELECT seq FROM sqlite_sequence WHERE name='chunks'").fetchone()
    for table in IDENTITIES:
        maximum = snapshot.execute(f'SELECT coalesce(max(id),0) FROM {table}').fetchone()[0]
        if table == 'chunks' and chunk_sequence:
            maximum = max(maximum, chunk_sequence[0])
        yield (f"SELECT setval(pg_get_serial_sequence('guidewire.{table}','id'), "
               f"{max(1, maximum)}, {'true' if maximum else 'false'});")


def export(snapshot, stream):
    stream.write("BEGIN;\nSET LOCAL client_encoding TO 'UTF8';\n" + LOCK + '\n' + SCHEMA + EMPTY_TARGET)
    counts = {}
    for table in TABLES:
        command, cursor = table_data(snapshot, table)
        stream.write(command + ';\n')
        counts[table] = 0
        for data, count in batches(cursor):
            stream.write(data)
            counts[table] += count
        stream.write('\\.\n')
    stream.write('\n'.join(identities(snapshot)) + '\nCOMMIT;\n')
    return counts


def transfer(snapshot, dsn):
    counts = {}
    with connect_postgres(dsn) as db:
        initialize(db)
        db.execute(EMPTY_TARGET)
        with db.connection.cursor() as target:
            for table in TABLES:
                command, cursor = table_data(snapshot, table)
                counts[table] = 0
                for data, count in batches(cursor):
                    target.copy_expert(command, io.StringIO(data))
                    counts[table] += count
                target.execute(f'SELECT count(*) FROM guidewire.{table}')
                if target.fetchone()[0] != counts[table]:
                    raise RuntimeError(f'Row count mismatch for {table}')
        for statement in identities(snapshot):
            db.execute(statement)
    return counts


def main():
    settings = Settings.load()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=settings.database)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument('--output', type=Path, help='New .sql or .sql.gz file')
    destination.add_argument('--import-postgres', action='store_true', help='Stream to GUIDEWIRE_POSTGRES_DSN')
    args = parser.parse_args()
    if args.import_postgres and not settings.postgres_dsn:
        parser.error('Set GUIDEWIRE_POSTGRES_DSN before importing')

    snapshot = sqlite3.connect(args.source.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        snapshot.execute('BEGIN')
        if args.import_postgres:
            counts = transfer(snapshot, settings.postgres_dsn)
        else:
            with args.output.open('xb') as output:
                try:
                    if args.output.suffix == '.gz':
                        with gzip.GzipFile(fileobj=output, mode='wb') as compressed:
                            with io.TextIOWrapper(compressed, encoding='utf-8', newline='\n') as stream:
                                counts = export(snapshot, stream)
                    else:
                        with io.TextIOWrapper(output, encoding='utf-8', newline='\n') as stream:
                            counts = export(snapshot, stream)
                except BaseException:
                    output.close()
                    args.output.unlink()
                    raise
    finally:
        snapshot.close()
    for table, count in counts.items():
        print(f'{table}: {count:,}')


if __name__ == '__main__':
    main()
