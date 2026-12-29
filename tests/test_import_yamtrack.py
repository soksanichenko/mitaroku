import time
from datetime import UTC, date, datetime

import pytest
from import_helpers import COLUMNS, csv_bytes, row
from imports import limits
from imports.records import Row, Skipped
from imports.yamtrack import FormatError, parse


def one(**overrides: str) -> Row:
    parsed = parse(csv_bytes(row(media_type='movie', title='Heat', **overrides)))
    assert len(parsed.rows) == 1
    return parsed.rows[0]


def test_reads_columns_by_name():
    cells = row(
        media_id='949',
        media_type='movie',
        title='Heat',
        score='8.0',
        progress='1',
        status='Completed',
        notes='good',
    )
    shuffled = [
        'foo',
        'title',
        'status',
        'media_id',
        'progress',
        'media_type',
        'source',
        'score',
        'notes',
        'season_number',
        'episode_number',
        'end_date',
        'progressed_at',
    ]
    plain = parse(csv_bytes(cells))
    other = parse(csv_bytes({**cells, 'foo': 'x'}, columns=shuffled))
    assert other.rows == plain.rows
    assert plain.rows[0].media_id == '949'
    assert plain.rows[0].status == 'completed'
    assert plain.rows[0].progress == 1
    assert plain.rows[0].note == 'good'
    assert plain.rows[0].line == 2


def test_bom_and_quotes():
    parsed = parse(
        csv_bytes(
            row(media_type='movie', title='Ёжик в тумане, "1975"'),
            row(media_type='tv', title='進撃の巨人'),
            bom=True,
        )
    )
    assert [r.title for r in parsed.rows] == ['Ёжик в тумане, "1975"', '進撃の巨人']
    assert [r.line for r in parsed.rows] == [2, 3]


def test_multiline_note_keeps_line_of_next_row():
    parsed = parse(
        csv_bytes(
            row(media_type='movie', title='A', notes='one\ntwo\nthree'),
            row(media_type='movie', title='B'),
        )
    )
    assert [r.line for r in parsed.rows] == [2, 5]
    assert parsed.rows[0].note == 'one\ntwo\nthree'


@pytest.mark.parametrize(
    ('cell', 'expected'),
    [('8.0', 8), ('7.5', 8), ('8.5', 9), ('', 0), ('10.0', 10), ('x', 0)],
)
def test_scores_round_to_whole_numbers(cell, expected):
    assert one(score=cell).score == expected


@pytest.mark.parametrize(
    ('word', 'expected'),
    [
        ('Completed', 'completed'),
        ('In progress', 'watching'),
        ('Planning', 'planned'),
        ('Dropped', 'dropped'),
        ('Paused', 'watching'),
        ('', ''),
        ('Whatever', ''),
    ],
)
def test_status_mapping(word, expected):
    assert one(status=word).status == expected


def test_dates():
    assert one(end_date='2024-02-09').end == date(2024, 2, 9)
    assert one(end_date='2024-02-09T12:00:00Z').end == datetime(
        2024, 2, 9, 12, tzinfo=UTC
    )
    parsed = one(progressed_at='2026-06-29 09:20:00+00:00')
    assert parsed.imported_at == datetime(2026, 6, 29, 9, 20, tzinfo=UTC)
    assert parsed.end is None
    assert parsed.bad_date is False
    assert one(end_date='').bad_date is False

    bad = one(end_date='garbage')
    assert bad.end is None
    assert bad.bad_date is True


def test_naive_datetime_is_a_bad_date():
    bad = one(end_date='2024-02-09 12:00:00')
    assert bad.end is None
    assert bad.bad_date is True


def test_season_and_episode_numbers():
    parsed = parse(
        csv_bytes(
            row(media_type='episode', season_number='2', episode_number='5'),
            row(media_type='tv'),
        )
    )
    assert (parsed.rows[0].season, parsed.rows[0].episode) == (2, 5)
    assert (parsed.rows[1].season, parsed.rows[1].episode) == (None, None)


def test_tracked_kinds_are_rows():
    kinds = ['movie', 'tv', 'season', 'episode', 'anime']
    parsed = parse(csv_bytes(*(row(media_type=kind, title=kind) for kind in kinds)))
    assert [r.media_type for r in parsed.rows] == kinds
    assert parsed.skipped == []


def test_untracked_kinds_are_skipped():
    kinds = ['game', 'manga', 'comic', 'book', 'boardgame', 'animeseries']
    parsed = parse(
        csv_bytes(*(row(media_type=kind, title=f't-{kind}') for kind in kinds))
    )
    assert parsed.rows == []
    assert parsed.skipped == [Skipped(kind, f't-{kind}', 'type') for kind in kinds]


def test_missing_required_column_is_refused():
    columns = [c for c in COLUMNS if c != 'media_type']
    with pytest.raises(FormatError, match='media_type'):
        parse(csv_bytes(row(title='Heat'), columns=columns))


@pytest.mark.parametrize(
    'data',
    [
        b'<html><body>Not a csv</body></html>',
        b'\x00\x01\x02\xff\xfe',
        b'\xff\xfe\xfa',
        b'',
    ],
)
def test_not_a_csv(data):
    with pytest.raises(FormatError):
        parse(data)


def test_row_cap(monkeypatch):
    monkeypatch.setattr(limits, 'MAX_ROWS', 3)
    rows = [row(media_type='movie', title=str(i)) for i in range(4)]
    assert len(parse(csv_bytes(*rows[:3])).rows) == 3
    with pytest.raises(FormatError):
        parse(csv_bytes(*rows))


HOSTILE_NUMBERS = [
    'NaN',
    'sNaN',
    'Infinity',
    '-Infinity',
    'inf',
    '1e5000000',
    '1e50000',
    '9' * 5000,
    '-1',
    '1_0',
]


@pytest.mark.parametrize(
    'column', ['score', 'progress', 'season_number', 'episode_number']
)
@pytest.mark.parametrize('value', HOSTILE_NUMBERS)
def test_hostile_numbers_fall_back(column, value):
    started = time.monotonic()
    parsed = one(**{column: value})
    assert time.monotonic() - started < 1
    assert (parsed.score, parsed.progress, parsed.season, parsed.episode) == (
        0,
        0,
        None,
        None,
    )


def test_numbers_in_range_are_kept():
    parsed = one(score='10.0', progress='100000', season_number='3.0')
    assert (parsed.score, parsed.progress, parsed.season) == (10, 100000, 3)
    assert one(score='15').score == 10
    assert one(score='9' * 30).score == 10
    assert one(score='-3').score == 0
    assert one(score='0.' + '9' * 30).score == 1
    assert one(progress='100001').progress == 0


def test_nul_characters_are_dropped():
    parsed = parse(
        csv_bytes(
            row(media_type='movie', title='He\x00at', notes='a\x00b'),
            row(media_type='game', title='Ze\x00lda'),
        )
    )

    assert [(r.title, r.note) for r in parsed.rows] == [('Heat', 'ab')]
    assert [s.title for s in parsed.skipped] == ['Zelda']


@pytest.mark.parametrize('prefix', ['=', '+', '-', '@', '\t', '\r'])
def test_the_exports_formula_apostrophe_is_taken_off(prefix):
    parsed = parse(
        csv_bytes(
            row(media_type='movie', title=f"'{prefix}Heat", notes=f"'{prefix}good")
        )
    )

    [movie] = parsed.rows
    assert movie.note == f'{prefix}good'
    # A title cell is stripped of blanks, so only the visible prefixes survive.
    assert movie.title == f'{prefix}Heat'.strip()


def test_other_apostrophes_are_kept():
    [movie] = parse(
        csv_bytes(row(media_type='movie', title="'Allo 'Allo", notes="'quoted' note"))
    ).rows

    assert (movie.title, movie.note) == ("'Allo 'Allo", "'quoted' note")
