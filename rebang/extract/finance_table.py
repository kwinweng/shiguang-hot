"""Read simple publisher tables. The ordinary text walker handles other shapes."""

from bs4 import Comment, NavigableString, Tag

from rebang.contract.finance_table import MAX_COLUMNS, MAX_ROWS, table_fallback, valid_finance_table

_INLINE = frozenset('a abbr b br cite code del em i ins mark p s small span strong sub sup time u'.split())


def _parts(node, allowed):
    return all((child.name in allowed if isinstance(child, Tag) else isinstance(child, Comment) or not child.strip())
               for child in node.children)


def _text(node):
    if node is None:
        return ''
    if any(tag.name not in _INLINE for tag in node.find_all(True)):
        return None
    chunks = []
    for child in node.descendants:
        if isinstance(child, NavigableString) and not isinstance(child, Comment):
            chunks.append(str(child))
        elif child.name in ('br', 'p'):
            chunks.append(' ')
    return ' '.join(''.join(chunks).split())


def _cells(row):
    if not _parts(row, {'th', 'td'}):
        return []
    cells = row.find_all(['th', 'td'], recursive=False, limit=MAX_COLUMNS + 1)
    if len(cells) > MAX_COLUMNS:
        return []
    if any(cell.get(attr, '1') != '1' for cell in cells for attr in ('colspan', 'rowspan')):
        return []
    if any(cell.has_attr('headers') for cell in cells):
        return []
    return cells


def _footnote(footer, width):
    rows = footer.find_all('tr', recursive=False)
    if len(rows) != 1 or not _parts(footer, {'tr'}) or not _parts(rows[0], {'td'}):
        return None
    cells = rows[0].find_all('td', recursive=False)
    if (len(cells) != 1 or cells[0].get('colspan') != str(width)
            or cells[0].get('rowspan', '1') != '1'):
        return None
    return _text(cells[0])


def parse_finance_table(node):
    note = None
    table = node
    if node.name == 'figure':
        if not _parts(node, {'table', 'figcaption'}):
            return None
        tables = node.find_all('table', recursive=False)
        notes = node.find_all('figcaption', recursive=False)
        if len(tables) != 1 or len(notes) > 1 or (notes and tables[0].find_next_sibling() is not notes[0]):
            return None
        table, note = tables[0], next(iter(notes), None)
    if not _parts(table, {'caption', 'thead', 'tbody', 'tr', 'tfoot'}):
        return None
    captions = table.find_all('caption', recursive=False)
    heads = table.find_all('thead', recursive=False)
    footers = table.find_all('tfoot', recursive=False)
    if len(captions) > 1 or len(heads) > 1 or len(footers) > 1 or (footers and footers[0].find_next_sibling()):
        return None
    rows = []
    for section in table.find_all(['thead', 'tbody', 'tr'], recursive=False):
        if section.name == 'tr':
            rows.append(section)
        elif _parts(section, {'tr'}):
            rows.extend(section.find_all('tr', recursive=False, limit=MAX_ROWS + 2))
        else:
            return None
        if len(rows) > MAX_ROWS + 1:
            return None
    if not rows or (heads and (rows[0].parent is not heads[0] or len(heads[0].find_all('tr', recursive=False)) != 1)):
        return None
    headers = _cells(rows[0])
    if not headers or any(cell.name != 'th' or cell.get('scope', 'col') != 'col' for cell in headers):
        return None
    data = []
    for row in rows[1:]:
        cells = _cells(row)
        if len(cells) != len(headers) or any(
                cell.get('scope') != 'row' and (cell.has_attr('scope') or (cell.name == 'th' and index != 0))
                for index, cell in enumerate(cells)):
            return None
        data.append([{'text': _text(cell), 'header': cell.name == 'th'} for cell in cells])
    notes = [_footnote(footers[0], len(headers)) if footers else '', _text(note)]
    columns = [_text(cell) for cell in headers]
    caption = _text(next(iter(captions), None))
    if (caption is None or None in notes or None in columns
            or any(cell['text'] is None for row in data for cell in row)):
        return None
    result = {'caption': caption, 'columns': columns, 'rows': data, 'note': '\n'.join(filter(None, notes))}
    block = {'type': 'pre', 'table': result, 'text': table_fallback(result)}
    return block if valid_finance_table(block) else None
