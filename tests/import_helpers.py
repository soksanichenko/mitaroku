"""Builders of Yamtrack CSV files for the import tests."""

import csv
import io

COLUMNS = [
    'media_id',
    'source',
    'media_type',
    'title',
    'image',
    'season_number',
    'episode_number',
    'score',
    'progress',
    'status',
    'start_date',
    'end_date',
    'notes',
    'created_at',
    'progressed_at',
]


def row(**overrides: str) -> dict[str, str]:
    """Build one CSV row: every column empty except ``source='tmdb'``.

    Args:
        **overrides: Cell values by column name.

    Returns:
        The row as a dict keyed by column.
    """
    cells = dict.fromkeys(COLUMNS, '')
    cells['source'] = 'tmdb'
    cells.update(overrides)
    return cells


def csv_bytes(
    *rows: dict[str, str], columns: list[str] = COLUMNS, bom: bool = False
) -> bytes:
    """Encode rows as a Yamtrack CSV with every cell quoted.

    Args:
        *rows: Rows as built by ``row``; cells missing from a row are empty.
        columns: The header, in file order.
        bom: Whether to start the file with a UTF-8 byte order mark.

    Returns:
        The file as UTF-8 bytes.
    """
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator='\n')
    writer.writerow(columns)
    for cells in rows:
        writer.writerow([cells.get(column, '') for column in columns])
    data = out.getvalue().encode('utf-8')
    return b'\xef\xbb\xbf' + data if bom else data
