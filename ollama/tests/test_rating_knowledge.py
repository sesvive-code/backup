import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from core import rating_knowledge as knowledge
from assistant import rating_mcp_server
class RatingKnowledgeTests(unittest.TestCase):
    def test_actual_tutorials_are_searchable_with_citations(self):
        index=knowledge.get_index()
        self.assertGreaterEqual(len(index.files),9)
        self.assertFalse(index.errors)
        text=knowledge.tutorial_context('How do rate routines use parameter sets?',3)
        self.assertIn('slide ',text)
        self.assertIn('parameter set',text.lower())
        self.assertIn('.pptx',text)

    def test_combined_context_contains_excel_and_tutorials(self):
        text=knowledge.rating_context('Underinsured_Motorist_Property_Damage_Limit_PC_RR')
        self.assertIn('LOCAL RATEBOOK DATA',text)
        self.assertIn('Routine instructions from Excel',text)
        self.assertIn('UIMPDCombinedRiskFactor',text)
        self.assertTrue('RATING TUTORIAL PASSAGES' in text or 'HYBRID INDEXED EVIDENCE' in text)

    def test_nested_documents_slide_order_and_missing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'notes.md').write_text('Premium worksheets explain factor calculations.')
            with zipfile.ZipFile(root/'demo.pptx','w') as archive:
                for number in (10,2):
                    archive.writestr(f'ppt/slides/slide{number}.xml',f'<p xmlns:a="urn:a"><a:p><a:r><a:t>Rate routine slide {number}</a:t></a:r></a:p></p>')
            self.assertEqual([location for location,text in knowledge.extract(root/'demo.pptx')],['slide 2','slide 10'])
            index=knowledge.TutorialIndex(root)
            self.assertEqual(index.search('unrelatedword'),[])
            self.assertIn('worksheets',index.search('worksheets')[0].text)
            with patch.object(knowledge,'get_index',return_value=index):
                self.assertIn('No matching',knowledge.tutorial_context('unrelatedword'))
            (root/'new.txt').write_text('new data')
            self.assertNotEqual(index.signature,index.snapshot(root))

    def test_rating_server_inventory(self):
        tools=asyncio.run(rating_mcp_server.mcp.list_tools())
        self.assertEqual({tool.name for tool in tools},{'ask_rating','search_rating_docs','list_rating_sources',
                                                     'ask_ratebook','ratebook_lookup','ratebook_compare','list_ratebooks','search_rating_code',
                                                     'retrieve_knowledge','trace_code_flow','rag_status'})

    def test_local_rating_code_without_angular_index(self):
        text=knowledge.rating_code_context('PARatingCommonConstants Underinsured_Motorist_Property_Damage_Limit_PC_RR')
        self.assertIn('rating/PARatingCommonConstants.gs',text)
        self.assertIn('PAUIMPDCov',text)
        self.assertIn('lines ',text)


if __name__=='__main__':unittest.main()
