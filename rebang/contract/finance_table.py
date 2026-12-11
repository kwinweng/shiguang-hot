"""Bounded ChattyMoney table data carried by a legacy text block."""

SOURCE = 'chattymoney'
MAX_COLUMNS = 12
MAX_ROWS = 60
MAX_CELL = 300
MAX_NOTE = 600
MAX_TABLE_TEXT = 16000


def _text(value, limit):
    return (isinstance(value, str) and len(value) <= limit and value == value.strip()
            and all(ch.isprintable() for ch in value))


def table_texts(table):
    yield table['caption']
    yield from table['columns']
    for row in table['rows']:
        yield from (cell['text'] for cell in row)
    yield table['note']


def table_fallback(table):
    # Keep each cell on its own line so the legacy language gate can still
    # recognize a standalone ticker, amount, or term. Blank lines mark rows.
    rows = ['\n'.join(table['columns'])]
    rows.extend('\n'.join(cell['text'] for cell in row) for row in table['rows'])
    return '\n\n'.join(part for part in (table['caption'], *rows, table['note']) if part).strip()


def valid_finance_table(block):
    table = block.get('table')
    if block.get('type') != 'pre' or not isinstance(table, dict) or set(table) != {'caption', 'columns', 'rows', 'note'}:
        return False
    columns, rows = table['columns'], table['rows']
    if not (isinstance(columns, list) and 2 <= len(columns) <= MAX_COLUMNS
            and all(_text(cell, MAX_CELL) for cell in columns) and any(columns)
            and isinstance(rows, list) and 1 <= len(rows) <= MAX_ROWS
            and _text(table['caption'], MAX_NOTE) and isinstance(table['note'], str)
            and len(table['note']) <= MAX_NOTE
            and all(_text(line, MAX_NOTE) for line in table['note'].split('\n'))):
        return False
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            return False
        if any(not isinstance(cell, dict) or set(cell) != {'text', 'header'}
               or type(cell['header']) is not bool or not _text(cell['text'], MAX_CELL)
               for cell in row):
            return False
    fallback = table_fallback(table)
    return len(fallback) <= MAX_TABLE_TEXT and block.get('text') == fallback


def without_invalid_table_metadata(blocks):
    """Drop damaged extensions, leaving the original text for the regular body gate."""
    if not isinstance(blocks, list):
        return blocks
    clean = None
    for index, block in enumerate(blocks):
        if isinstance(block, dict) and 'table' in block and not valid_finance_table(block):
            if clean is None:
                clean = blocks.copy()
            clean[index] = {key: value for key, value in block.items() if key != 'table'}
    return blocks if clean is None else clean
