"""Read PolicyCenter routine instruction sheets from XLSX exports (stdlib only)."""
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
RID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'


def normalize(value):
    return re.sub(r'[^a-z0-9]', '', value.lower())


def workbook_routine_search(directory, question, filename=None):
    results = []
    wanted = {int(n) for n in re.findall(r'\b(?:edition|ed|version|v)\.?\s*#?\s*(\d+)', question.lower())}
    query = normalize(question)
    paths = [directory / filename] if filename else sorted(directory.glob('*.xlsx'))
    for path in paths:
        if path.name.startswith('~$'):
            continue
        with zipfile.ZipFile(path) as archive:
            strings = []
            if 'xl/sharedStrings.xml' in archive.namelist():
                strings = [''.join(si.itertext()) for si in ET.fromstring(
                    archive.read('xl/sharedStrings.xml')).findall('s:si', NS)]
            relationships = {r.get('Id'): r.get('Target') for r in ET.fromstring(
                archive.read('xl/_rels/workbook.xml.rels'))}
            sheets = []
            edition = None
            for sheet in ET.fromstring(archive.read('xl/workbook.xml')).findall('s:sheets/s:sheet', NS):
                target = relationships[sheet.get(RID)]
                target = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
                cells = {}
                for cell in ET.fromstring(archive.read(target)).findall('s:sheetData/s:row/s:c', NS):
                    value = cell.findtext('s:v', '', NS)
                    if cell.get('t') == 's':
                        value = strings[int(value)]
                    elif cell.get('t') == 'inlineStr':
                        value = ''.join(cell.find('s:is', NS).itertext())
                    cells[cell.get('r')] = value
                if cells.get('A5') == 'Edition':
                    edition = int(float(cells['B5']))
                sheets.append((sheet.get('name'), cells))
            if wanted and edition not in wanted:
                continue
            for sheet, cells in sheets:
                if cells.get('B3') != 'Code' or cells.get('A16') != 'Steps':
                    continue
                code, name = cells.get('C3', ''), cells.get('C4', '')
                if not any(normalize(label) and normalize(label) in query for label in (code, name, sheet)):
                    continue
                rows = sorted({int(re.search(r'\d+', address).group()) for address in cells
                               if int(re.search(r'\d+', address).group()) >= 18})
                lines = []
                last_row = 17
                for row in rows:
                    values = [cells.get(f'{col}{row}', '') for col in 'BCDEFG']
                    if not any(v.strip() for v in values):
                        continue
                    instruction, op, left, operand, right, comment = values
                    line = ' '.join(v for v in (instruction.strip(), op, left, operand, right) if v)
                    if comment:
                        line += ' // ' + comment
                    lines.append(line if instruction.strip() else '  ' + line)
                    last_row = row
                results.append({'file': path.name, 'sheet': sheet, 'edition': edition,
                                'routine': code, 'name': name, 'range': f'A17:G{last_row}',
                                'code': '\n'.join(lines)})
    return results


def workbook_routine_answer(results):
    return 'Routine instructions from Excel (as exported):\n\n' + '\n\n'.join(
        f"{r['routine']} — Edition {r['edition']}\nFile: {r['file']}\n"
        f"Sheet: {r['sheet']}!{r['range']}\n\n{r['code']}" for r in results)
