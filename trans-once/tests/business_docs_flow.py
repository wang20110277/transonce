"""业务文档离线读写回归，全部使用临时文件。"""
import sys
import tempfile
import unittest
from pathlib import Path

import docx
import fitz
import openpyxl
from pptx import Presentation

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import workspace_docs as docs


class Documents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_word(self):
        path = self.root / '报告.docx'
        doc = docx.Document()
        p = doc.add_paragraph('前言')
        p.add_run('重点').bold = True
        doc.add_table(1, 1).cell(0, 0).text = '旧'
        doc.save(path)
        blocks = docs.read_document(path)['doc']['blocks']
        blocks[1]['rows'][0][0] = '新'
        blocks.append({'type': 'paragraph', 'text': '尾注'})
        path.write_bytes(docs.save_document(path, {'blocks': blocks}))
        doc = docx.Document(path)
        self.assertTrue(doc.paragraphs[0].runs[1].bold)
        self.assertEqual(doc.tables[0].cell(0, 0).text, '新')
        self.assertEqual(doc.paragraphs[1].text, '尾注')

    def test_excel(self):
        path = self.root / '数据.xlsx'
        wb = openpyxl.Workbook()
        wb.active['A1'] = '=B1+1'
        wb.save(path)
        path.write_bytes(docs.save_document(path, {'changes': [dict(sheet='Sheet', row=0, col=1, value='22')]}))
        cells = docs.read_document(path)['doc']['sheets'][0]['rows'][0]
        self.assertEqual(cells, [{'v': '=B1+1', 'f': '=B1+1'}, {'v': '22'}])

    def test_csv(self):
        path = self.root / '数据.csv'
        path.write_text('a,"b,c"\n' * 201)
        path.write_bytes(docs.save_document(path, {'changes': [dict(row=0, col=0, value='新')]}))
        self.assertEqual(path.read_text().count('"b,c"'), 201)
        with self.assertRaises(ValueError):
            docs.save_document(path, {'changes': [dict(row=999999, col=0, value='')]})

    def test_ppt(self):
        path = self.root / '空白.pptx'
        path.touch()
        docs.read_document(path)
        path.write_bytes(docs.save_document(path, {'slides': [dict(index=0, shapes=[dict(index=0, paragraphs=['标题'])])]}))
        self.assertEqual(Presentation(path).slides[0].shapes.title.text, '标题')

    def test_pdf(self):
        path = self.root / '预览.pdf'
        with fitz.open() as pdf:
            pdf.new_page()
            pdf.save(path)
        self.assertEqual(docs.read_document(path)['doc']['pages'], 1)
        self.assertTrue(docs.render_pdf_page(path, 1).startswith(b'\x89PNG'))
        with self.assertRaises(ValueError):
            docs.render_pdf_page(path, 2)


if __name__ == '__main__':
    unittest.main()
