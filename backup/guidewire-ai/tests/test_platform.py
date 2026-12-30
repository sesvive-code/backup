import json
import gzip
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from filelock import FileLock

from guidewire import api
from guidewire import ratebook_destination
from guidewire.config import ImpactMapping, Settings
from guidewire.db import connect, put_file, queue
from guidewire.intelligence import graph, inventory, lexical, route, symbols
from guidewire.models import Ollama
from guidewire.parsers import digest, parse
from guidewire.worker import execute

BOOK = """<import xmlns="urn:pc">
<RateBook public-id="pc:1"><BookCode>TexasPA</BookCode><BookEdition>3</BookEdition>
<BookJurisdiction>TX</BookJurisdiction><PolicyLine>PersonalAutoLine</PolicyLine>
<EffectiveDate>2025-01-01</EffectiveDate><Status>Active</Status>
<RateTables><RateTable public-id="pc:3"><Definition public-id="pc:5"/></RateTable></RateTables></RateBook>
<RateTableDefinition public-id="pc:5"><TableCode>Collision</TableCode>
<Factors><RateTableColumn public-id="pc:7"><ColumnName>CollisionFactor</ColumnName></RateTableColumn></Factors>
<MatchOps><RateTableMatchOp><MatchOpDefinition public-id="rtm:ExactMatchOpDef"/>
<Params><RateTableColumn><ColumnName>Jurisdiction</ColumnName></RateTableColumn></Params>
</RateTableMatchOp></MatchOps>
</RateTableDefinition>
<CalcRoutineDefinition public-id="pc:9"><Code>CollisionRoutine</Code>
<Steps><CalcStepDefinition><TableCode>Collision</TableCode></CalcStepDefinition></Steps></CalcRoutineDefinition>
</import>"""


class PlatformTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root=root / 'source'
        self.root.mkdir()
        self.settings=replace(Settings.load(),state=root / 'state',sources={'fixture':self.root},workers=2)
        self.enterContext(patch.object(api,'settings',self.settings))
        self.client=TestClient(api.app)

    def put(self,name,text):
        path=self.root / name
        path.write_text(text,encoding='utf-8')
        return path

    def run_worker(self,retry=False):
        with connect(self.settings) as db:
            identifier=queue(db,self.settings,True,retry)
            job=db.execute('SELECT * FROM jobs WHERE id=?',(identifier,)).fetchone()
        execute(self.settings,job,threading.Event())
        return self.client.get('/api/ingestion/status').json()

    def test_premium_estimate_uses_the_selected_edition_and_exported_row(self):
        export = BOOK.replace('<ColumnName>CollisionFactor</ColumnName>',
                              '<ColumnName>Base Rate</ColumnName><PhysicalColumnName>BaseRate</PhysicalColumnName>')
        export = export.replace('<ColumnName>Jurisdiction</ColumnName>',
                                '<ColumnName>Jurisdiction</ColumnName><PhysicalColumnName>StateCode</PhysicalColumnName>')
        export = export.replace('</import>', '<RateFactorRow><RateTable public-id="pc:3"/>'
                                '<StateCode>TX</StateCode><BaseRate>1050</BaseRate></RateFactorRow>'
                                '<RateFactorRow><RateTable public-id="pc:3"/>'
                                '<StateCode>CA</StateCode><BaseRate>0.0725</BaseRate></RateFactorRow></import>')
        self.put('book.xml', export)
        self.run_worker()
        with connect(self.settings) as db:
            book_id = db.execute("SELECT id FROM facts WHERE kind='book'").fetchone()[0]
            table_id = db.execute("SELECT id FROM facts WHERE kind='table'").fetchone()[0]
        path = f'/api/rating/tables/{table_id}/estimate'
        body = {'book_id':book_id, 'inputs':['TX'], 'factor_column':'BaseRate', 'multiplier':'1.05'}
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['premium'], '1102.50')
        self.assertEqual(response.json()['source'], 'book.xml')
        factor = self.client.post(path, json={**body, 'inputs':['CA'], 'multiplier':'1'}).json()
        self.assertEqual(factor['adjusted_value'], '0.0725')
        self.assertEqual(factor['premium'], '0.07')
        self.assertEqual(self.client.post(path, json={**body, 'inputs':['MI']}).status_code, 422)
        self.assertEqual(self.client.post(path, json={**body, 'book_id':-1}).status_code, 404)

    def test_table_comparison_resolves_base_table_like_explorer(self):
        parent = BOOK.replace('<BookCode>TexasPA</BookCode>',
                              '<BookCode>TexasPA</BookCode><BookName>Texas Personal Auto</BookName>')

        def derived(public_id, based_on):
            return BOOK.replace('<RateTable public-id="pc:3">',
                                f'<RateTable public-id="{public_id}"><BasedOnTable public-id="{based_on}"/>')

        self.put('parent.xml', parent)
        self.put('left.xml', derived('pc:left', 'pc:3'))
        self.put('right.xml', derived('pc:right', 'pc:missing'))
        self.run_worker()

        def table_ids():
            with connect(self.settings) as db:
                return dict(db.execute("""SELECT f.path,t.id FROM facts t JOIN files f ON f.id=t.file_id
                                          WHERE t.kind='table'"""))

        ids = table_ids()
        comparison = {'left': ids['left.xml'], 'right': ids['right.xml']}
        response = self.client.post('/api/rating/compare-tables', json=comparison)
        self.assertEqual(response.status_code, 200, response.text)
        left, right = (response.json()[side] for side in ('left', 'right'))
        explorer = self.client.get(f"/api/rating/tables/{ids['left.xml']}").json()
        self.assertEqual(left['based_on'], 'pc:3')
        self.assertEqual(left['based_on_table'], explorer['based_on_table'])
        self.assertEqual(left['based_on_table']['name'], 'Collision')
        self.assertEqual(left['based_on_table']['book_name'], 'Texas Personal Auto')
        self.assertEqual(left['based_on_table']['edition'], '3')
        self.assertEqual(right['based_on'], 'pc:missing')
        self.assertIsNone(right['based_on_table'])

        self.put('ambiguous.xml', parent.replace('<BookEdition>3</BookEdition>', '<BookEdition>4</BookEdition>'))
        self.run_worker()
        ambiguous = self.client.post('/api/rating/compare-tables', json=comparison).json()
        self.assertIsNone(ambiguous['left']['based_on_table'])

    def test_exact_comparison_table_lookup_is_scoped_and_precedes_pagination(self):
        similar = ''.join(f'<RateTable public-id="pc:extra{index}"><TableCode>A{index:02}Collision</TableCode></RateTable>'
                          for index in range(27))
        self.put('book.xml', BOOK.replace('</RateTables>', similar + '</RateTables>'))
        self.put('other.xml', BOOK.replace('TexasPA', 'OtherPA').replace('Collision', 'Different'))
        self.run_worker()
        with connect(self.settings) as db:
            books = dict(db.execute("SELECT name,id FROM facts WHERE kind='book'"))

        path = f"/api/rating/books/{books['TexasPA']}/tables"
        partial = self.client.get(path, params={'q': 'collision'}).json()
        self.assertTrue(partial['more'])
        self.assertNotIn('Collision', [item['name'] for item in partial['items']])

        exact = self.client.get(path, params={'q': 'collision','exact': True,'selected':partial['items'][0]['id']}).json()
        self.assertEqual([item['name'] for item in exact['items']], ['Collision'])
        self.assertEqual(exact['book_id'], books['TexasPA'])
        self.assertFalse(exact['more'])
        other = self.client.get(f"/api/rating/books/{books['OtherPA']}/tables",
                                params={'q': 'collision','exact': True}).json()
        self.assertEqual(other['items'], [])

    def test_exact_count_uses_sql_and_cites_actual_xml(self):
        self.put('book.xml',BOOK)
        self.assertTrue(self.run_worker()['structured_scan_complete'])
        with patch.object(api.models,'chat') as llm, patch.object(api.models,'embed') as embed:
            for query in ('How many Rate Tables exist?','Find all Texas Rate Tables',
                          'Find all Rate Tables for Personal Auto in Texas'):
                response=self.client.post('/api/chat',json={'question':query}).json()
                self.assertEqual(response['status'],'exact_sql')
                self.assertEqual(response['inventory']['total'],1)
                self.assertIn('RateTables',response['inventory']['items'][0]['location'])
            llm.assert_not_called()
            embed.assert_not_called()
        with connect(self.settings) as db:
            self.assertEqual(inventory(db,kind='factor')['total'],1)
            self.assertEqual(inventory(db,kind='table',date='2025-01-01',edition='3')['total'],1)
            self.assertIn('resolved',[ref['resolution'] for ref in graph(db,'Collision')['edges']])
            file_id=db.execute("SELECT id FROM files WHERE path='book.xml'").fetchone()[0]
        source=self.client.get(f'/api/sources/{file_id}/lines?line=4')
        self.assertEqual(source.status_code,200,source.text)
        self.assertIn('<RateTables>',source.json()['text'])

    def test_worker_excludes_txt_and_wsdl_and_removes_existing_chunks(self):
        excluded = [self.put('legacy.TXT', 'Legacy notes'), self.put('service.wsdl', '<definitions/>')]
        self.put('manual.md', 'Current manual')
        with connect(self.settings) as db:
            for path in excluded:
                put_file(db, 'fixture', path.relative_to(self.root), self.root,
                         path.stat(), digest(path), 'legacy', parse(path), None)
            db.execute("INSERT INTO vector_index SELECT 'legacy-contract',id FROM chunks")
            previous = db.execute('SELECT count(*) FROM vector_index').fetchone()[0]
        self.assertGreater(previous, 0)
        self.run_worker()
        with connect(self.settings) as db:
            self.assertEqual([row[0] for row in db.execute('SELECT path FROM files')], ['manual.md'])
            self.assertEqual(db.execute('SELECT count(*) FROM chunks').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM vector_deletions').fetchone()[0], previous)
        self.assertTrue(all(path.is_file() for path in excluded))

    def test_rating_mcp_investigates_step_table_and_comparison(self):
        routine = """<CalcRoutineDefinition public-id="pc:10"><Code>PremiumRoutine</Code>
        <Steps><CalcStepDefinition><SortOrder>1</SortOrder><Operands><CalcStepDefinitionOperand>
          <FunctionName>abs(java.math.BigDecimal)</FunctionName><TableCode>Collision</TableCode>
        </CalcStepDefinitionOperand></Operands></CalcStepDefinition></Steps></CalcRoutineDefinition>"""
        first = BOOK.replace('</RateBook>', routine + '</RateBook>', 1)
        self.put('book.xml', first)
        self.put('next.xml', BOOK.replace('TexasPA', 'TexasPARevision').replace('<BookEdition>3', '<BookEdition>4'))
        self.put('Functions.gs', 'class Functions {\n  function abs(num : BigDecimal) : BigDecimal {\n    return num.abs()\n  }\n}')
        self.run_worker()
        with connect(self.settings) as db:
            book_id = db.execute("SELECT id FROM facts WHERE kind='book' AND name='TexasPA'").fetchone()[0]
            other_id = db.execute("SELECT id FROM facts WHERE kind='book' AND name='TexasPARevision'").fetchone()[0]
            routine_id = db.execute("SELECT id FROM facts WHERE kind='routine' AND name='PremiumRoutine'").fetchone()[0]
            table_id = db.execute("""SELECT t.id FROM facts t JOIN facts b
                                  ON b.file_id=t.file_id AND b.location=t.parent
                                  WHERE b.id=? AND t.kind='table'""", (book_id,)).fetchone()[0]
        detail = self.client.get(f'/api/rating/routines/{routine_id}').json()
        step_line = detail['steps'][0]['line']
        question = {'question':'Explain the calculation', 'book_id':book_id, 'routine_id':routine_id, 'xml_line':step_line}
        cited = json.dumps({'answerable':True, 'direct':{'text':'Absolute value.', 'citations':['S3']},
                           'explanation':{'text':'The source calls num.abs().', 'citations':['S3']}, 'limitation':''})
        with patch.object(api.models,'chat',return_value=(cited,'mock')):
            result = self.client.post('/api/chat', json=question).json()
        self.assertEqual(result['status'], 'citations_validated', result)
        self.assertEqual(result['tools'], ['get_routine_details', 'resolve_gosu_function', 'find_book_items', 'get_rate_table'])
        self.assertIn('return num.abs()', result['sources'][2]['text'])
        gosu = result['sources'][2]
        original = self.client.get(f"/api/sources/{gosu['file_id']}/lines?line={gosu['line']}")
        self.assertIn('return num.abs()', original.json()['text'])
        plan = json.dumps({'calls':[{'tool':'resolve_gosu_function','name':'PremiumRoutine'}]})
        cited_code = cited.replace('S3', 'S2')
        with patch.object(api.models,'chat',side_effect=[(plan,'mock'), (cited_code,'mock')]):
            result = self.client.post('/api/chat', json={'question':'Explain Gosu in PremiumRoutine',
                                      'book_id':book_id}).json()
        self.assertEqual(result['status'], 'citations_validated', result)
        self.assertEqual(result['tools'], ['find_book_items', 'resolve_gosu_function'])
        with patch.object(api.models,'chat',side_effect=TimeoutError):
            result = self.client.post('/api/chat', json=question).json()
            self.assertEqual(result['status'], 'evidence_only')
            self.assertEqual(result['sources'][2]['path'], 'Functions.gs')
            result = self.client.post('/api/chat', json={'question':'Explain the matching columns',
                                      'book_id':book_id,'table_id':table_id}).json()
            self.assertEqual(result['tools'], ['get_rate_table'])
            self.assertEqual(result['status'], 'evidence_only')
            self.assertIn('returns `CollisionFactor` from the matching row', result['explanation'])
            self.assertIn('[S2]', result['explanation'])
            result = self.client.post('/api/rating/compare/ask', json={'kind':'books','left':book_id,
                                      'right':other_id,'question':'What changed?'}).json()
            self.assertEqual(result['status'], 'evidence_only')
            self.assertEqual(result['tools'], ['compare_rating_editions'])
            self.assertEqual(len(result['sources']), 2)
        with patch.object(api.models,'chat') as llm:
            result = self.client.post('/api/chat', json={
                'question':'Explain how this table matches inputs and which factors it returns.',
                'book_id':book_id,'table_id':table_id,
            }).json()
            self.assertEqual(result['status'], 'exact_xml')
            self.assertIn('values for `Jurisdiction` equal the corresponding inputs', result['answer'])
            self.assertNotIn('ExactMatchOpDef', result['answer'])
            self.assertIn('CollisionFactor', result['answer'])
            llm.assert_not_called()
        with patch.object(api.models,'chat') as llm:
            result = self.client.post('/api/chat', json={**question,'book_id':other_id}).json()
            self.assertEqual(result['status'], 'abstained')
            self.assertEqual(len(result['sources']), 1)
            llm.assert_not_called()

    def test_destination_intelligence_uses_received_export(self):
        routine = """<CalcRoutineDefinition public-id="pc:premium"><Code>PremiumRoutine</Code>
        <Steps><CalcStepDefinition><SortOrder>1</SortOrder><Operands><CalcStepDefinitionOperand>
          <TableCode>Collision</TableCode><FunctionName>abs(java.math.BigDecimal)</FunctionName>
        </CalcStepDefinitionOperand></Operands></CalcStepDefinition></Steps>
        <TableCode>MissingTable</TableCode></CalcRoutineDefinition>"""
        reference = '<RateBookCalcRoutines><RateBookCalcRoutine><CalcRoutineDefinition public-id="pc:premium"/></RateBookCalcRoutine></RateBookCalcRoutines>'
        xml = BOOK.replace('</RateBook>', reference + '</RateBook>', 1).replace(
            '</import>', routine + '<RateFactorRow><RateTable public-id="pc:3"/><Factor>1.25</Factor></RateFactorRow></import>'
        )
        packet = ratebook_destination.BookExport(name='TexasPA', edition='3', jurisdiction='TX',
            product='PersonalAuto', effective='2025-01-01', status='Active', project='fixture',
            path='book.xml', public_id='pc:1', xml=xml)
        book_id = 'a' * 64
        with patch.dict(os.environ, {'RATEBOOK_DESTINATION_DB':str(self.settings.state / 'destination.sqlite3')}):
            client = TestClient(ratebook_destination.app)
            url = f'/api/ratebooks/{book_id}'
            received = client.put(url, content=gzip.compress(packet.model_dump_json().encode()),
                                  headers={'Content-Type':'application/gzip'})
            self.assertEqual(received.status_code, 200, received.text)
            data = client.get(url+'/insights').json()
            self.assertEqual(data['factor_rows'], 1)
            self.assertEqual(data['review']['unresolved_references'], 1)
            routine_summary, = data['routines']
            self.assertEqual(routine_summary['unresolved_tables'], ['MissingTable'])
            routine_detail = client.get(url+f"/insights/routines/{routine_summary['index']}").json()
            self.assertIn('abs(java.math.BigDecimal)', routine_detail['xml'])
            self.assertEqual(routine_detail['steps'][0]['operands'][0]['fields']['TableCode'], 'Collision')
            table_detail = client.get(url+f"/insights/tables/{data['tables'][0]['index']}").json()
            self.assertEqual(table_detail['rows'][0]['values'], {'Factor':'1.25'})
            self.assertIn('RateTableDefinition', table_detail['definition_xml'])
            self.assertEqual(client.get(url+'/insights/tables/99').status_code, 404)

    def test_synthetic_michigan_collision_change_impact(self):
        def export(edition, factors):
            rows = ''.join(f'<RateFactorRow><RateTable public-id="pc:table"/><Deductible>{deductible}</Deductible>'
                           f'<Factor>{factor}</Factor><CovCode>{coverage}</CovCode></RateFactorRow>'
                           for deductible,factor,coverage in factors)
            def routine(name, operand):
                return f'<CalcRoutineDefinition><Code>{name}</Code><Steps><CalcStepDefinition><SortOrder>1</SortOrder>' \
                       f'<Operands><CalcStepDefinitionOperand>{operand}</CalcStepDefinitionOperand></Operands>' \
                       '</CalcStepDefinition></Steps></CalcRoutineDefinition>'
            routines = routine('Collision_PC_RR','<TableCode>CoverageFactors</TableCode>')
            routines += routine('IndirectCollision','<FunctionName>fetchCollision(java.math.BigDecimal)</FunctionName>')
            routines += routine('DynamicCollision','<FunctionName>dynamicCollision(java.math.BigDecimal)</FunctionName>')
            return f"""<import xmlns="urn:pc">
            <RateBook public-id="pc:book"><BookCode>SyntheticMichiganPA</BookCode><BookEdition>{edition}</BookEdition>
              <BookJurisdiction>MI</BookJurisdiction><PolicyLine>PersonalAutoLine</PolicyLine><Status>Active</Status>
              <RateTables><RateTable public-id="pc:table"><Definition public-id="pc:def"/></RateTable></RateTables>
              {routines}
            </RateBook>
            <RateTableDefinition public-id="pc:def"><TableCode>CoverageFactors</TableCode>
              <Factors><RateTableColumn><ColumnName>Factor</ColumnName><PhysicalColumnName>Factor</PhysicalColumnName></RateTableColumn></Factors>
              <MatchOps><RateTableMatchOp><MatchOpDefinition public-id="exact"/>
                <Params><RateTableColumn><ColumnName>Deductible</ColumnName><PhysicalColumnName>Deductible</PhysicalColumnName>
                </RateTableColumn><RateTableColumn><ColumnName>COV_CODE</ColumnName><PhysicalColumnName>CovCode</PhysicalColumnName>
                </RateTableColumn></Params></RateTableMatchOp></MatchOps>
            </RateTableDefinition>{rows}</import>"""
        self.put('synthetic-source.xml', export(1, [(500,'1.10','PACollisionCov'),(1000,'0.90','PACollisionCov'),
                                                   (500,'1.00','PAComprehensiveCov')]))
        self.put('synthetic-proposed.xml', export(2, [(500,'1.25','PACollisionCov'),(250,'1.40','PACollisionCov'),
                                                     (500,'1.20','PAComprehensiveCov')]))
        self.put('synthetic-notes.md', 'Collision factor change notes for the synthetic ratebooks.')
        self.put('CollisionFunctions.gs', '''class CollisionFunctions {
  function fetchCollision(amount : BigDecimal) : BigDecimal {
    return lookupRateTable("CoverageFactors")
  }
  function dynamicCollision(amount : BigDecimal) : BigDecimal {
    return lookupRateTable(configuredName)
  }
}''')
        self.run_worker()
        endpoint = '/api/rating/change-impact'
        goal = 'Compare current and proposed Michigan Personal Auto editions for collision coverage'
        selection = self.client.post(endpoint,json={'goal':goal}).json()
        self.assertEqual(selection['status'],'select_editions')
        source, proposed = sorted(selection['editions'],key=lambda item:item['edition'])
        payload = {'goal':goal,'source_id':source['id'],'proposed_id':proposed['id']}
        with patch.object(api.models,'chat',return_value=('{"tool":"inspect_gosu"}','mock')) as planner, \
             patch('guidewire.ratebook_sync.httpx.put') as write:
            report = self.client.post(endpoint,json=payload).json()
            self.assertIsNone(report['target'])
            requested = json.loads(planner.call_args.args[1][-1]['content'])
            self.assertIn('fetchCollision(java.math.BigDecimal)',requested['evidence']['unresolved_operands'])
            self.assertEqual(report['steps'][-1]['tool'],'inspect_gosu')
            self.assertIn('Ollama',report['steps'][-1]['decision'])
            change, = report['changes']
            self.assertEqual(change['counts'],{'added':1,'updated':1,'removed':1})
            self.assertEqual(change['rows']['updated'][0]['before']['values']['Factor'],'1.10')
            self.assertEqual(change['rows']['updated'][0]['after']['values']['Factor'],'1.25')
            self.assertTrue(any(item['routine']=='Collision_PC_RR' for item in report['affected_routines']))
            self.assertTrue(any(item['routine']=='IndirectCollision' and item['kind'].startswith('Literal Gosu')
                                for item in report['affected_routines']))
            self.assertTrue(any(item['routine']=='DynamicCollision' and 'Gosu declaration' in item['reason']
                                for item in report['unresolved']))
            self.assertEqual(report['documents']['status'],'embeddings_pending')
            payload['target']='destination'
            report = self.client.post(endpoint,json=payload).json()
            self.assertEqual(report['target']['status'],'mapping_unavailable')
            self.assertTrue(report['target']['gaps'])
            mapped = replace(self.settings, impact_mappings={'destination':{'CoverageFactors':
                ImpactMapping(destination_table='collision_factor',
                              fields={'Deductible':'deductible','Factor':'factor','COV_CODE':'coverage'})}})
            with patch.object(api,'settings',mapped):
                target = self.client.post(endpoint,json=payload).json()['target']
            self.assertEqual(target['status'],'preview_ready')
            mapped_rows, = target['mapped_rows']
            update = next(row for row in mapped_rows['operations'] if row['operation']=='updated')
            self.assertEqual(update['after'], {'deductible':'500','factor':'1.25','coverage':'PACollisionCov'})
            write.assert_not_called()

            review = {'edition':proposed['id'],'comparison':source['id']}
            with patch.object(api.models, 'chat', side_effect=TimeoutError):
                cases = self.client.post('/api/rating/validation/scenarios', json=review).json()['items']
            case = cases[0]
            self.assertEqual(case['inputs']['Deductible'], '500')
            self.assertEqual(case['expected']['Factor'], '1.25')
            self.assertIn('Collision_PC_RR', case['routines'])
            self.assertTrue(all(ref['line'] for ref in case['sources']))
            validation = self.client.post('/api/rating/validation/validate', json=review).json()['items']
            self.assertTrue(any(item['record']=='DynamicCollision' for item in validation))

            receipt = 'a'*64
            target_request = dict(review, target='destination', receipt=receipt)
            receipt_list = {'items':[dict(source, id=receipt, project='fixture', path='synthetic-source.xml')]}
            with patch.object(api,'settings',mapped), patch('guidewire.validation.destination_get') as read:
                read.side_effect = [Mock(json=lambda: receipt_list),
                                    Mock(content=export(1, [(500,'1.10','PACollisionCov'),(1000,'0.90','PACollisionCov'),
                                                            (500,'1.00','PAComprehensiveCov')]).encode())]
                response = self.client.post('/api/rating/validation/preview', json=target_request)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['skipped'], [])
            operations = response.json()['operations']
            self.assertEqual({row['operation'] for row in operations}, {'added','updated','removed'})
            update = next(row for row in operations if row['operation']=='updated' and row['after']['coverage']=='PACollisionCov')
            self.assertEqual((update['before']['factor'],update['after']['factor']), ('1.10','1.25'))
            write.assert_not_called()

    def test_ai_source_action_preserves_selected_file_scope(self):
        self.put('guide.md','Guidewire pricing configuration uses jurisdiction for selection.')
        self.put('other.md','Guidewire pricing configuration uses product for selection.')
        self.run_worker()
        with patch.object(api.models,'chat',side_effect=TimeoutError):
            result = self.client.post('/api/chat', json={'question':'Why does pricing matching use this?',
                                      'target':'guide.md','source_project':'fixture'}).json()
        self.assertEqual(result['status'], 'evidence_only')
        self.assertEqual({item['path'] for item in result['sources']}, {'guide.md'})

    def test_ratebook_quotation_definition_answers_from_docs_without_waiting_for_ollama(self):
        self.put('definition.md', 'A Rate Book consists of rate tables and rate routines. Tables store factor '
                 'values and the routine defines the rating algorithm.')
        self.put('matching.md', 'Rate book matching attributes include policy line, coverage reference date, '
                 'activation date, offering, underwriting company, and jurisdiction.')
        self.run_worker()
        with patch.object(api.models,'chat') as chat, patch.object(api.models,'embed') as embed:
            for history in ([], [{'question':'Explain "demo.xml"', 'answer':'Here is the export. [S1]'}]):
                response = self.client.post('/api/chat', json={
                    'question':'what is ratebook and how it will work for quotetion',
                    'history':history,
                })
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result['status'], 'documentation_answer', result)
                self.assertEqual({item['path'] for item in result['sources']}, {'definition.md','matching.md'})
                self.assertIn('policy line', result['explanation'])
        chat.assert_not_called()
        embed.assert_not_called()

    def test_chat_prefers_the_source_requested_by_the_question(self):
        examples = {
            'What is a rate book and how does it work for a quotation?':'document',
            'How does quote selection work according to the documentation?':'document',
            'What effective date is in the ratebook XML?':'ratebook',
            'Explain how this PCF XML configuration works':'xml',
            'Explain how the Gosu function calculates premium':'code',
            'Explain how this ratebook XML calls the Gosu function':'hybrid',
        }
        for question, expected in examples.items():
            with self.subTest(question=question):
                self.assertEqual(route(question), expected)

    def test_chat_widens_a_weak_definition_search_but_respects_an_explicit_source(self):
        self.put('manual.md', 'Cancellation is a transaction type used to end coverage. The policy change is recorded with an effective date.')
        self.put('Eligibility.gs', '''class Eligibility {
          function check() : boolean {
            // Cancellation reinstatement eligibility is evaluated here.
            return true
          }
        }''')
        self.run_worker()
        reply = {'status':'citations_validated', 'answer':'Cited answer [S1]'}
        with patch.object(api, 'generate_answer', return_value=reply):
            result = self.client.post('/api/chat', json={
                'question':'What is cancellation reinstatement eligibility?',
                'history':[{'question':'Review the historic "other.xml"', 'answer':'Here is its context.'}],
            }).json()
            self.assertEqual(result['sources'][0]['path'], 'Eligibility.gs')
            result = self.client.post('/api/chat', json={
                'question':'What is cancellation reinstatement eligibility according to the documentation?',
            }).json()
            self.assertEqual({item['path'] for item in result['sources']}, {'manual.md'})
        with patch.object(api, 'generate_answer', return_value={'status':'abstained', 'limitations':''}):
            result = self.client.post('/api/chat', json={'question':'What is cancellation according to the documentation?'}).json()
        self.assertEqual(result['status'], 'evidence_only')
        self.assertIn('used to end coverage', result['explanation'])
        self.assertIn('[S1]', result['explanation'])

    def test_entity_definition_and_gosu_sample_use_indexed_sources(self):
        self.put('guide.md', 'The data model comprises metadata definitions of data entities that persist in the database.')
        self.put('Example.gs', 'class Example {\n  function check(account : Account) {\n    return account.AccountStatus\n  }\n}')
        self.run_worker()
        with patch.object(api.models,'chat') as chat, patch.object(api.models,'embed') as embed:
            response = self.client.post('/api/chat', json={
                'question':'what is entity in in gosu and give a smalple entity code',
                'history':[{'question':'Explain "demo.xml"', 'answer':'Here is the XML export.'}],
            })
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result['status'], 'documentation_answer', result)
        self.assertEqual(result['example']['code'], 'var status = account.AccountStatus')
        self.assertEqual({item['path'] for item in result['sources']}, {'guide.md','Example.gs'})
        chat.assert_not_called()
        embed.assert_not_called()

    def test_guidewire_pc_acronym_uses_documented_expansion(self):
        self.put('notes.md', 'Guidewire PolicyCenter (PC) — Policy administration.')
        self.run_worker()
        with patch.object(api.models,'chat') as model:
            result = self.client.post('/api/chat', json={
                'question':'what is PC in guidewire',
                'history':[{'question':'Explain "demo.xml"', 'answer':'Here is the export.'}],
            }).json()
        self.assertEqual(result['status'], 'documentation_answer', result)
        self.assertIn('PC stands for PolicyCenter', result['answer'])
        self.assertEqual(result['sources'][0]['path'], 'notes.md')
        model.assert_not_called()

    def test_quick_document_chat_returns_a_separate_cited_explanation(self):
        source = {'id':'S1','kind':'document','text':'A submission starts a new policy. A quote is generated after collecting details.'}
        output = {'answerable':True, 'direct':{'text':'A submission starts a new policy.', 'citations':['S1']},
                  'explanation':{'text':'First collect the applicant details. Then generate a quote. Then generate a quote.', 'citations':['S1']},
                  'limitation':''}
        with patch.object(api.models, 'chat', return_value=(json.dumps(output), 'mock')) as model:
            result = api.generate_answer('What is a policy submission?', [source], 'document')
        self.assertEqual(model.call_args.args[0], 'quick_document')
        self.assertIn('Then generate a quote. [S1]', result['explanation'])
        self.assertEqual(result['explanation'].count('Then generate a quote.'), 1)
        self.assertIn('explanation', model.call_args.kwargs['schema']['required'])

    def test_more_details_reuses_the_previous_topic_and_evidence(self):
        self.put('submission.md', 'A policy submission collects applicant details. The insurer then prepares a quote.')
        self.run_worker()
        with patch.object(api, 'generate_answer', return_value={'status':'citations_validated',
                           'answer':'Extended answer [S1]', 'explanation':'A detailed workflow [S1]'}) as model:
            response = self.client.post('/api/chat', json={
                'question':'i want more details explanation ..',
                'history':[{'question':'What is a policy submission?', 'answer':'A request for a new policy.'},
                           {'question':'More details please?', 'answer':'The insurer gathers details and prepares a quote.'}],
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['sources'][0]['path'], 'submission.md')
        self.assertEqual(model.call_args.args[0], 'What is a policy submission?')

    def test_chat_stream_reports_progress_then_the_cited_reply(self):
        self.put('submission.md', 'A policy submission collects applicant details. The insurer then prepares a quote.')
        self.run_worker()
        generated = {'status':'citations_validated', 'answer':'Prepare a quote after collecting details. [S1]'}
        with patch.object(api, 'generate_answer', return_value=generated) as model:
            response = self.client.post('/api/chat/stream', json={
                'question':'Give me an example',
                'history':[{'question':'What is a policy submission?', 'answer':'A request for a new policy.'}],
            })
        self.assertEqual(response.status_code, 200, response.text)
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event['type'] for event in events], ['progress','evidence','progress','result'])
        self.assertEqual(events[1]['sources'], events[-1]['data']['sources'])
        self.assertEqual(events[-1]['data']['answer'], generated['answer'])
        self.assertIn('What is a policy submission?', model.call_args.args[0])
        self.assertIn('Give me an example', model.call_args.args[0])

    def test_example_response_has_a_scenario_and_numbered_cited_steps(self):
        source = {'id':'S1','kind':'document','text':'A submission starts by collecting policy details and generating a quote.'}
        output = {'scenario':{'actor':'A small store', 'goal':'Get a new policy', 'citations':['S1']},
                  'steps':[{'text':'Record the store’s details.', 'citations':['S1']},
                           {'text':'Generate a quote for the requested coverage.', 'citations':['S1']}]}
        with patch.object(api.models,'chat',return_value=(json.dumps(output),'mock')) as model:
            result = api.generate_answer('Give me an example\nTopic: What is a policy submission?', [source], 'document')
        self.assertEqual(model.call_args.kwargs['schema']['required'], ['scenario','steps'])
        self.assertIn('small store', result['answer'])
        self.assertIn('2. Generate a quote', result['explanation'])

    def test_product_pcf_gosu_and_java_relationships(self):
        self.put('product.xml','<Product codeIdentifier="PersonalAuto"><Line policyLinePattern="PersonalAutoLine"/></Product>')
        self.put('line.xml','<PolicyLinePattern codeIdentifier="PersonalAutoLine"/>')
        self.put('coverage.xml','<CoveragePattern codeIdentifier="PACollisionCov" policyLinePattern="PersonalAutoLine"/>')
        self.put('book.xml',BOOK)
        self.put('Quote.gs','package pc.rating\nclass Quote {\n  function premium(base : int) : int {\n    return rating.apply(base)\n  }\n}')
        self.put('Quote.pcf','<PCF><Page id="Quote" action="rating.apply(base)"/></PCF>')
        self.put('Rating.java','package pc.rating;\npublic class Rating {\n int apply(int base) { return base; }\n}')
        self.run_worker()
        with connect(self.settings) as db:
            self.assertTrue(lexical(db,'rating apply',{'extension':'.pcf'},8))
            gosu=[row for row in symbols(db,'premium') if row['extension']=='.gs'][0]
            self.assertEqual(gosu['attrs']['return_type'],'int')
            java=[row for row in symbols(db,'apply') if row['extension']=='.java'][0]
            self.assertEqual(java['attrs']['return_type'],'int')
            result=graph(db,'PersonalAuto',depth=5)
            self.assertIn('resolved',[ref['resolution'] for ref in result['edges']])
            self.assertTrue(any(item['name']=='Collision' for item in result['matches']))
            pcf=graph(db,'apply')['edges']
            self.assertTrue(any(ref['relation']=='pcf_action' and ref['resolution']=='unresolved_dispatch' for ref in pcf))

    def test_failed_retry_and_incremental(self):
        self.put('bad.xml','<missing>')
        self.put('book.xml',BOOK)
        self.assertFalse(self.run_worker()['structured_scan_complete'])
        self.put('bad.xml',BOOK)
        retry=self.run_worker(retry=True)
        self.assertTrue(retry['structured_scan_complete'])
        self.assertEqual(retry['duplicate_copies'],1)
        self.assertEqual(self.run_worker()['job']['unchanged'],2)
        (self.root / 'bad.xml').unlink()
        self.assertEqual(self.run_worker()['files']['parsed'],1)

    def test_citations_validate_and_unsupported_count_abstains(self):
        self.put('manual.md','Guidewire Rate Book matching selects a book by jurisdiction.')
        self.run_worker()
        good=json.dumps({'answerable':True, 'direct':{'text':'A jurisdiction participates.','citations':['S1']},
                         'explanation':{'text':'The manual describes selection.','citations':['S1']},'limitation':''})
        with patch.object(api.models,'chat',return_value=(good,'mock')):
            response=self.client.post('/api/chat',json={'question':'Explain Rate Book matching'}).json()
            self.assertEqual(response['status'],'citations_validated')
            self.assertIn('[S1]',response['answer'])
        with patch.object(api.models,'chat',return_value=(good.replace('S1','S90'),'mock')):
            response=self.client.post('/api/chat',json={'question':'Explain Rate Book matching'}).json()
            self.assertEqual(response['status'],'evidence_only')
        with patch.object(api.models,'chat') as llm:
            response=self.client.post('/api/chat',json={'question':'How many Rate Tables mention the word special?'}).json()
            self.assertEqual(response['status'],'abstained')
            llm.assert_not_called()

    def test_document_locations_and_ocr_gate(self):
        from zipfile import ZipFile
        import pymupdf
        docx=self.root / 'guide.docx'
        with ZipFile(docx,'w') as z:
            z.writestr('word/document.xml','<w:d xmlns:w="urn:word"><w:p><w:t>Guidewire guide</w:t></w:p></w:d>')
        self.assertEqual(parse(docx).chunks[0][:2],('Guidewire guide','paragraph 1'))
        pptx=self.root / 'guide.pptx'
        with ZipFile(pptx,'w') as z:
            z.writestr('ppt/slides/slide1.xml','<p:s xmlns:p="urn:slide"><p:p><p:t>Rating</p:t></p:p></p:s>')
        self.assertEqual(parse(pptx).chunks[0][:2],('Rating','slide 1'))
        pdf=self.root / 'guide.pdf'
        with pymupdf.open() as doc:
            page=doc.new_page()
            page.insert_text((24,48),'Ordinary extraction yields a full sentence.')
            image=page.get_pixmap().tobytes('png')
            doc.new_page().insert_image(pymupdf.Rect(0,0,60,60),stream=image)
            doc.save(pdf)
        ocr=Mock(return_value='Scanned doc')
        self.assertEqual([chunk[1] for chunk in parse(pdf,ocr).chunks],['page 1','page 2 (OCR)'])
        ocr.assert_called_once()

    def test_memory_selects_fallback_and_dimensions_are_checked(self):
        m=Ollama(self.settings)
        self.addCleanup(m.close)
        names=[*self.settings.ollama['reasoning'],*self.settings.ollama['coding'],self.settings.ollama['embedding']]
        with patch.object(m,'tags',return_value={name.casefold():{'name':name} for name in names}), \
             patch('guidewire.models.lock_path',self.settings.state / 'model-test.lock'), \
             patch('guidewire.models.psutil.virtual_memory',return_value=Mock(available=0)):
            self.settings.state.mkdir(parents=True,exist_ok=True)
            self.assertEqual(m.candidates('coding')[0],self.settings.ollama['coding'][1])
            self.assertEqual(m.candidates('reasoning',complex=True)[0],self.settings.ollama['reasoning'][1])
            with patch.object(m,'request',return_value={'embeddings':[[0,1]]}):
                with self.assertRaises(ValueError):
                    m.embed(['test'])

    def test_background_embedding_yields_to_a_waiting_chat(self):
        model = Ollama(self.settings)
        self.addCleanup(model.close)
        self.settings.state.mkdir(parents=True, exist_ok=True)
        lock_path = self.settings.state / 'model-test.lock'
        with patch('guidewire.models.lock_path', lock_path):
            with FileLock(lock_path.with_name('guidewire-ollama-chat.lock')):
                with self.assertRaises(TimeoutError):
                    with model.inference('embedding', 'fixture', .05, background=True):
                        self.fail('A bulk batch should wait behind chat')


if __name__=='__main__':
    unittest.main()
