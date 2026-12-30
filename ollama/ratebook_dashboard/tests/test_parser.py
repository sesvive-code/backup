from pathlib import Path

from ratebook_dashboard.db import connect, initialize
from ratebook_dashboard.parser import scan_folder


FIXTURE = Path(__file__).with_name("sample_ratebook.xml")


def test_sample_parser_counts(tmp_path):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / FIXTURE.name).write_bytes(FIXTURE.read_bytes())
    db_path = tmp_path / "test.sqlite3"
    initialize(db_path)
    with connect(db_path) as conn:
        result = scan_folder(conn, xml_dir)
        assert result["added"] == 1
        assert conn.execute("SELECT count(*) FROM ratebooks").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM rate_tables").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM table_rows").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM routines").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM factors WHERE role='factor'").fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM "references" WHERE reference_type=\'routine_table\'').fetchone()[0] == 1
