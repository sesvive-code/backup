from io import BytesIO
from zipfile import ZipFile

import pytest

from app.parsers import chunks, discover, parse, read_source, safe_xml

EXPORT = b"""<import xmlns="http://guidewire.com/pc/exim/import" version="fixture">
<RateBook public-id="b"><BookCode>fixture</BookCode><BookEdition>2</BookEdition>
<RateBookCalcRoutines><RateBookCalcRoutine><CalcRoutineDefinition public-id="r"/></RateBookCalcRoutine></RateBookCalcRoutines>
<RateTables><RateTable public-id="t"><Definition public-id="d"/></RateTable></RateTables></RateBook>
<RateTableDefinition public-id="d"><TableCode>base</TableCode><Factors><RateTableColumn>
<ColumnName>Factor</ColumnName><PhysicalColumnName>dec1</PhysicalColumnName>
</RateTableColumn></Factors><MatchOps><RateTableMatchOp><MatchOpDefinition public-id="rtm:ExactMatchOpDef"/>
<Params><RateTableColumn><ColumnName>State</ColumnName><PhysicalColumnName>str1</PhysicalColumnName></RateTableColumn></Params>
</RateTableMatchOp></MatchOps></RateTableDefinition>
<DefaultRateFactorRow public-id="f"><RateTable public-id="t"/><Subtype>DefaultRateFactorRow</Subtype><str1>MI</str1><dec1>0.6000000</dec1></DefaultRateFactorRow>
<CalcRoutineDefinition public-id="r"><Code>base_rr</Code><Steps><CalcStepDefinition public-id="s"><SortOrder>3</SortOrder>
<Operands><CalcStepDefinitionOperand><OperandOrder>0</OperandOrder><TableCode>base</TableCode></CalcStepDefinitionOperand></Operands>
</CalcStepDefinition></Steps></CalcRoutineDefinition></import>"""


def test_export_linkage_and_precision():
    records = {r.kind: r for r in parse("fixture.xml", EXPORT, "ratebooks")}
    assert records["ratebook"].data["BookEdition"] == "2"
    assert records["table"].links[0] == ("table_definition", "d", "defined_by", "export_reference")
    assert records["row"].parent == "t"
    assert records["row"].data["dec1"] == "0.6000000"
    assert not records["row"].content
    assert records["row"].location["line"] > 0
    assert records["step"].ordinal == 3
    assert ("table_code", "base", "looks_up", "export_reference") in records["step"].links


def test_discovery_and_bounded_read(tmp_path):
    (tmp_path / "fixture.xml").write_bytes(EXPORT)
    (tmp_path / "passwords.txt").write_text("private")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "cache.gs").write_text("private")
    assert list(discover(tmp_path, "*", 100000)) == ["fixture.xml"]
    assert read_source(tmp_path, "fixture.xml", 100000) == EXPORT
    with pytest.raises(ValueError, match="path"):
        read_source(tmp_path, "../outside.xml", 100000)
    with pytest.raises(ValueError, match="limit"):
        read_source(tmp_path, "fixture.xml", 5)


@pytest.mark.parametrize("name", ["../escape.xml", "C:/escape.xml", "/escape.xml"])
def test_archive_traversal(name):
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr(name, EXPORT)
    with pytest.raises(ValueError, match="archive member"):
        list(parse("fixture.zip", file.getvalue(), "ratebooks"))


def test_archive_rejects_raw_windows_separator():
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr("x/escape.xml", EXPORT)
    raw = file.getvalue().replace(b"x/escape.xml", b"x\\escape.xml")
    with pytest.raises(ValueError, match="archive member"):
        list(parse("fixture.zip", raw, "ratebooks"))


def test_archive_links_are_member_scoped():
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr("a.xml", EXPORT)
        archive.writestr("b.xml", EXPORT)
    table = [r for r in parse("fixture.zip", file.getvalue(), "ratebooks") if r.kind == "table"]
    assert [r.ref for r in table] == ["a.xml!t", "b.xml!t"]
    assert table[0].links[0][1] == "a.xml!d"


def test_xml_rejects_doctype_and_redacts_values():
    with pytest.raises(ValueError, match="document types"):
        safe_xml(b'<!DOCTYPE test [<!ENTITY x SYSTEM "file:///not-a-source">]><test>&x;</test>')
    root = safe_xml(b'<config><prop name="password" value="secret-to-test"/><password>another</password></config>')
    assert root[0].get("value") == "[REDACTED]"
    assert root[1].text == "[REDACTED]"


def test_gosu_declarations_ignore_comments():
    raw = b"package sample\nclass Demo {\n // function Fake() {}\n function run() {\n   MyHelper.apply()\n }\n}"
    head, method = parse("Demo.gs", raw, "code")
    assert head.code == "Demo"
    assert method.name == "sample.Demo.run"
    assert method.data["declaration_line"] == 4
    assert ("symbol_code", "apply", "calls", "syntactic") in method.links


def test_document_locations_and_chunk_size():
    section = list(parse("example.csv", b"Header,Value\n1,2\n", "documents"))[1]
    assert section.location == {"row": 2}
    a = list(chunks("abc\nxyz\n" + "p" * 50, {"line": 4}, 20, 5))
    assert all(len(body) <= 20 for body, _ in a)
    assert a[0][1]["line"] == 4
