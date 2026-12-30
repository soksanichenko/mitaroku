"""Reader of Yamtrack CSV exports."""

import csv
import io
import logging
import re
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from tracking.models import LibraryEntry

from . import limits
from .records import Moment, ParsedFile, Row, Skipped

logger = logging.getLogger(__name__)

# Numeric cells are validated as text first: Decimal accepts NaN and huge exponents.
PLAIN_NUMBER = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)')
MAX_NUMBER_LENGTH = 32
MAX_COUNT = 100_000
# Our export prefixes an apostrophe to a cell that starts with one of these (see
# ``exports.csv_safe``); reading takes it off again so a round trip is exact.
FORMULA_STARTS = ('=', '+', '-', '@', '\t', '\r')
TRACKED_KINDS = frozenset({'movie', 'tv', 'season', 'episode', 'anime'})
REQUIRED_COLUMNS = (
    'media_id',
    'source',
    'media_type',
    'title',
    'season_number',
    'episode_number',
    'score',
    'progress',
    'status',
    'end_date',
    'notes',
    'progressed_at',
)
# The library has no paused state, so Paused is a show still being watched.
STATUSES = {
    'Completed': LibraryEntry.Status.COMPLETED,
    'In progress': LibraryEntry.Status.WATCHING,
    'Planning': LibraryEntry.Status.PLANNED,
    'Dropped': LibraryEntry.Status.DROPPED,
    'Paused': LibraryEntry.Status.WATCHING,
}


class FormatError(ValueError):
    """The uploaded file is not a Yamtrack export; the message says why."""


def _parse_moment(value: str) -> Moment | None:
    """Read a date or an aware timestamp.

    Args:
        value: Cell text, ``YYYY-MM-DD`` or an ISO 8601 timestamp with a zone.

    Returns:
        A ``date`` for a bare day, an aware UTC ``datetime`` for a timestamp, or
        ``None`` when the text is neither.
    """
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None or moment.utcoffset() is None:
        return None
    return moment.astimezone(UTC)


def _plain_number(value: str) -> Decimal | None:
    """Read plain decimal text; ``None`` for anything else.

    Exponents, ``NaN``, ``Infinity`` and over-long digit strings are refused before
    any conversion, so a hostile cell can neither raise nor take long.
    """
    if len(value) > MAX_NUMBER_LENGTH or not PLAIN_NUMBER.fullmatch(value):
        return None
    return Decimal(value)


def _parse_score(value: str) -> int:
    """Round a Yamtrack score (``8.0``) half up to a whole number from 0 to 10.

    A cell that is not a plain number scores 0 (unrated).
    """
    number = _plain_number(value)
    if number is None:
        return 0
    # Clamp first: quantize raises when the result needs more than 28 digits.
    number = max(Decimal(0), min(Decimal(10), number))
    return int(number.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _parse_int(value: str) -> int | None:
    """Read a whole number cell, tolerating ``2.0``.

    Returns:
        The number, or ``None`` if the cell is not a plain number from 0 to
        ``MAX_COUNT``.
    """
    number = _plain_number(value)
    if number is None or not 0 <= number <= MAX_COUNT:
        return None
    return int(number)


def _read_row(cells: dict[str, str | None], line: int) -> Row:
    """Turn the cells of one tracked row into a ``Row``."""

    def cell(name: str) -> str:
        return (cells.get(name) or '').strip()

    def unescaped(text: str) -> str:
        """Take off the apostrophe our export puts before a formula-like cell."""
        if text[:1] == "'" and text[1:2] in FORMULA_STARTS:
            return text[1:]
        return text

    end = None
    bad_date = False
    if cell('end_date'):
        end = _parse_moment(cell('end_date'))
        bad_date = end is None
    imported_at = _parse_moment(cell('progressed_at'))
    return Row(
        line=line,
        media_type=cell('media_type').lower(),
        source=cell('source').lower(),
        media_id=cell('media_id'),
        title=unescaped(cell('title')).strip(),
        season=_parse_int(cell('season_number')),
        episode=_parse_int(cell('episode_number')),
        score=_parse_score(cell('score')),
        status=STATUSES.get(cell('status'), ''),
        note=unescaped(cells.get('notes') or ''),
        progress=_parse_int(cell('progress')) or 0,
        end=end,
        imported_at=imported_at if isinstance(imported_at, datetime) else None,
        bad_date=bad_date,
    )


def parse(data: bytes) -> ParsedFile:
    """Read a Yamtrack CSV export.

    Columns are found by name, so their order does not matter and unknown ones are
    ignored. Rows of kinds other than movie, tv, season, episode and anime are
    returned as skipped.

    Args:
        data: The uploaded file.

    Returns:
        The tracked rows and the skipped ones, in file order.

    Raises:
        FormatError: The file is not UTF-8 text, is empty, lacks a required column,
            is not valid CSV or has more than ``limits.MAX_ROWS`` data rows.
    """
    try:
        # PostgreSQL cannot store a NUL in text or JSON.
        text = data.decode('utf-8-sig').replace('\x00', '')
    except UnicodeDecodeError as exc:
        raise FormatError('The file is not UTF-8 text.') from exc

    parsed = ParsedFile(rows=[], skipped=[])
    reader = csv.DictReader(io.StringIO(text, newline=''))
    try:
        header = [name.strip() for name in reader.fieldnames or []]
        if not header:
            raise FormatError('The file is empty.')
        missing = [name for name in REQUIRED_COLUMNS if name not in header]
        if missing:
            raise FormatError('Missing columns: %s.' % ', '.join(missing))
        reader.fieldnames = header

        count = 0
        for cells in reader:
            count += 1
            if count > limits.MAX_ROWS:
                raise FormatError(
                    'The file has more than %s rows.' % f'{limits.MAX_ROWS:,}'
                )
            # line_num is where the record ends; notes may span several lines.
            line = reader.line_num - sum(
                value.count('\n') for value in cells.values() if isinstance(value, str)
            )
            row = _read_row(cells, line)
            if row.media_type in TRACKED_KINDS:
                parsed.rows.append(row)
            else:
                parsed.skipped.append(Skipped(row.media_type, row.title, 'type'))
    except csv.Error as exc:
        raise FormatError('The file is not a valid CSV.') from exc

    logger.info(
        'Parsed a Yamtrack file: %s rows, %s skipped',
        len(parsed.rows),
        len(parsed.skipped),
    )
    return parsed
