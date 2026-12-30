import csv
import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from catalog.models import Episode, ExternalId, Season, Title
from django.db import connection
from django.test.utils import CaptureQueriesContext
from exports import backup, yamtrack
from exports.csv_safe import escape
from import_helpers import COLUMNS
from imports import yamtrack as importer
from imports.entries import build_entries
from providers.models import AnimeMapping
from tracking.models import LibraryEntry, WatchEvent
from tracking_helpers import TODAY, make_movie, make_ova_first_anime, make_show

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)
FIRST = datetime(2025, 3, 1, 20, 30, tzinfo=UTC)
SECOND = datetime(2026, 1, 2, 21, 15, 30, 250000, tzinfo=UTC)


def track(user, title, status='watching', score=0, note=''):
    """Put ``title`` into the library of ``user``."""
    return LibraryEntry.objects.create(
        user=user, title=title, status=status, score=score, note=note
    )


def view(user, title, at, episode=None):
    """Create one watch event."""
    return WatchEvent.objects.create(
        user=user, title=title, episode=episode, watched_at=at
    )


def link(title, provider, external_id):
    """Give ``title`` an external id."""
    return ExternalId.objects.create(
        title=title, provider=provider, external_id=str(external_id)
    )


def movie_of(user, name='The Matrix', tmdb=603, **fields):
    """Create a movie in the library with two viewings."""
    title = make_movie(name)
    link(title, 'tmdb_movie', tmdb)
    track(user, title, status='completed', score=9, **fields)
    view(user, title, FIRST)
    view(user, title, SECOND)
    return title


def show_of(user, watched=2, name='Breaking Bad', tmdb=1396, **fields):
    """Create a show with TMDB numbers; ``watched`` of its aired episodes are seen.

    The show has aired episodes 1 to 3 (days -30, -23, -16 from ``TODAY``), one
    that airs later, one undated and an extra season with one aired episode.
    """
    title, episodes, extra = make_show(name)
    link(title, 'tmdb_tv', tmdb)
    for episode in episodes:
        episode.tmdb_season_number = 1
        episode.tmdb_episode_number = episode.number
        episode.save()
    extra.tmdb_season_number = 0
    extra.tmdb_episode_number = 1
    extra.save()
    track(user, title, **fields)
    for index, episode in enumerate(episodes[:watched]):
        view(user, title, FIRST + timedelta(days=index), episode)
    return title, episodes, extra


def anime_of(
    user, watched=3, status='completed', score=7, note='Good', mal=5114, anilist=70
):
    """Create an anime franchise whose TMDB season 1 (entry 2) has a MAL id."""
    title = make_ova_first_anime()
    link(title, 'anilist', anilist)
    season = Season.objects.get(title=title, number=2)
    season.anilist_id = anilist
    season.save()
    if mal:
        AnimeMapping.objects.create(anilist_id=anilist, mal_id=mal)
    track(user, title, status=status, score=score, note=note)
    for index, episode in enumerate(season.episodes.all()[:watched]):
        view(user, title, FIRST + timedelta(days=index), episode)
    return title, season


def table(user, now=NOW):
    """Return the Yamtrack export of ``user`` as dicts keyed by column."""
    lines = list(yamtrack.rows(user, now=now))
    assert lines[0] == COLUMNS
    return [dict(zip(COLUMNS, cells, strict=True)) for cells in lines[1:]]


def test_escape_formula_cells():
    for cell in ('=1+1', '+1', '-1', '@x', '\tx', '\rx'):
        assert escape(cell) == f"'{cell}"
    assert escape('plain') == 'plain'
    assert escape('a=b') == 'a=b'
    assert escape('') == ''


def test_backup_structure(alice, bob):
    movie = movie_of(alice, note='Rewatch')
    show, episodes, _ = show_of(alice)
    anime, season = anime_of(alice)
    movie_of(bob, name='Bobs Movie', tmdb=1)

    data = backup.build(alice, NOW)

    assert data['format'] == 'mitaroku-backup'
    assert data['version'] == 1
    assert data['exported_at'] == '2026-10-19T12:00:00+00:00'
    by_title = {entry['title']: entry for entry in data['entries']}
    assert set(by_title) == {'The Matrix', 'Breaking Bad', 'Franchise'}

    one = by_title['The Matrix']
    assert one['kind'] == 'movie'
    assert one['external_ids'] == {'tmdb_movie': '603'}
    assert (one['status'], one['score'], one['note']) == ('completed', 9, 'Rewatch')
    assert (
        one['added_at']
        == LibraryEntry.objects.for_user(alice).get(title=movie).added_at.isoformat()
    )
    empty = {
        'season': None,
        'episode': None,
        'tmdb_season': None,
        'tmdb_episode': None,
        'anilist_id': None,
    }
    assert one['viewings'] == [
        {'at': FIRST.isoformat(), **empty},
        {'at': SECOND.isoformat(), **empty},
    ]

    two = by_title['Breaking Bad']
    assert two['kind'] == 'tv'
    assert two['external_ids'] == {'tmdb_tv': '1396'}
    assert [v for v in two['viewings']] == [
        {
            'at': (FIRST + timedelta(days=index)).isoformat(),
            'season': 1,
            'episode': index + 1,
            'tmdb_season': 1,
            'tmdb_episode': index + 1,
            'anilist_id': None,
        }
        for index in range(2)
    ]

    # The catalog numbers are the entry's own; the TMDB ones are what TMDB says.
    three = by_title['Franchise']
    assert three['kind'] == 'anime'
    assert three['external_ids'] == {'anilist': '70'}
    assert three['viewings'] == [
        {
            'at': (FIRST + timedelta(days=index)).isoformat(),
            'season': 2,
            'episode': index + 1,
            'tmdb_season': 1,
            'tmdb_episode': index + 1,
            'anilist_id': 70,
        }
        for index in range(3)
    ]
    assert 'Bobs Movie' not in backup.dumps(alice, NOW)


def test_backup_keeps_the_catalog_and_tmdb_numbers_of_an_extra_season_apart(alice):
    title, episodes, extra = show_of(alice, watched=0)
    view(alice, title, FIRST, extra)

    [viewing] = backup.build(alice, NOW)['entries'][0]['viewings']

    assert (viewing['season'], viewing['episode']) == (2, 1)
    assert (viewing['tmdb_season'], viewing['tmdb_episode']) == (0, 1)


def test_backup_has_no_tmdb_numbers_when_tmdb_has_none_and_dumps_utf8(alice):
    title, episodes, _ = make_show('Ёлки')
    track(alice, title, note='Заметка')
    view(alice, title, FIRST, episodes[0])

    text = backup.dumps(alice, NOW)

    assert 'Ёлки' in text and 'Заметка' in text  # not \u-escaped
    data = json.loads(text)
    viewing = data['entries'][0]['viewings'][0]
    assert (viewing['season'], viewing['episode']) == (1, 1)
    assert (viewing['tmdb_season'], viewing['tmdb_episode']) == (None, None)
    assert '\n  ' in text  # indented


def test_yamtrack_columns_and_quoting(alice):
    title = movie_of(alice, note='=cmd')

    text = yamtrack.dumps(alice, now=NOW)

    lines = text.splitlines()
    assert lines[0] == ','.join(f'"{column}"' for column in COLUMNS)
    assert '"\'=cmd"' in text
    for cells in csv.reader(io.StringIO(text)):
        assert len(cells) == len(COLUMNS)
    # Every cell is quoted, empty ones too.
    assert all(line.startswith('"') and line.endswith('"') for line in lines)
    assert title.original_title in text


def test_yamtrack_row_pattern(alice):
    movie_of(alice)
    show_of(alice, watched=2, note='Great')
    anime_of(alice)
    # A season with viewings but without a MAL id is not exported.
    other, season = anime_of(alice, mal=None, anilist=80)
    other.original_title = 'Unmapped'
    other.save()

    rows = table(alice)

    kinds = [(r['media_type'], r['title']) for r in rows]
    assert kinds == [
        ('anime', 'Franchise'),
        ('tv', 'Breaking Bad'),
        ('season', 'Breaking Bad'),
        ('episode', 'Breaking Bad'),
        ('episode', 'Breaking Bad'),
        ('movie', 'The Matrix'),
        ('movie', 'The Matrix'),
        ('movie', 'The Matrix'),
    ]
    anime = rows[0]
    assert (anime['source'], anime['media_id'], anime['progress']) == (
        'mal',
        '5114',
        '3',
    )
    assert anime['status'] == 'Completed'
    assert anime['score'] == '7.0'
    assert anime['end_date'] == (FIRST + timedelta(days=2)).isoformat()

    tv, season_row, ep1, ep2 = rows[1:5]
    assert (tv['source'], tv['media_id'], tv['progress'], tv['status']) == (
        'tmdb',
        '1396',
        '2',
        'In progress',
    )
    assert tv['notes'] == 'Great' and tv['score'] == ''
    assert (season_row['season_number'], season_row['status']) == ('1', 'In progress')
    assert season_row['end_date'] == (FIRST + timedelta(days=1)).isoformat()
    assert [(r['season_number'], r['episode_number']) for r in (ep1, ep2)] == [
        ('1', '1'),
        ('1', '2'),
    ]
    assert ep1['end_date'] == FIRST.isoformat()
    assert ep1['status'] == ''

    entry, first, second = rows[5:]
    assert (entry['source'], entry['media_id'], entry['progress']) == (
        'tmdb',
        '603',
        '1',
    )
    assert (entry['status'], entry['score'], entry['end_date']) == (
        'Completed',
        '9.0',
        '',
    )
    assert entry['created_at'] != ''
    assert [(r['progress'], r['status'], r['end_date']) for r in (first, second)] == [
        ('0', '', FIRST.isoformat()),
        ('0', '', SECOND.isoformat()),
    ]


def test_yamtrack_season_is_completed_when_every_aired_episode_is_seen(alice):
    show_of(alice, watched=3)

    season_row = next(r for r in table(alice) if r['media_type'] == 'season')

    assert season_row['status'] == 'Completed'


def test_yamtrack_leaves_out_unaired_viewings(alice):
    title, episodes, _ = show_of(alice, watched=0)
    view(alice, title, FIRST, episodes[3])  # airs a week after TODAY
    view(alice, title, FIRST, episodes[0])

    rows = [r for r in table(alice) if r['media_type'] == 'episode']

    assert [r['episode_number'] for r in rows] == ['1']


def test_yamtrack_anime_without_viewings_keeps_its_entry(alice):
    anime_of(alice, watched=0, status='planned', score=0, note='')

    rows = table(alice)

    assert [
        (r['media_type'], r['media_id'], r['progress'], r['status']) for r in rows
    ] == [('anime', '5114', '0', 'Planning')]
    assert rows[0]['end_date'] == '' and rows[0]['progressed_at'] != ''


def test_yamtrack_leaves_out_other_users(alice, bob):
    movie_of(alice)
    movie_of(bob, name='Bobs Movie', tmdb=1)

    assert 'Bobs Movie' not in yamtrack.dumps(alice, now=NOW)


def test_round_trip(alice):
    movie_of(alice, note='Seen twice')
    show_of(alice, watched=2, note='A good one', status='watching', score=8)
    anime_of(alice)

    data = yamtrack.dumps(alice, now=NOW).encode()
    plans = {plan.kind: plan for plan in build_entries(importer.parse(data).rows)}

    movie = plans['movie']
    assert (movie.status, movie.score, movie.note) == ('completed', 9, 'Seen twice')
    assert set(movie.movie_viewings) == {FIRST, SECOND}

    tv = plans['tv']
    assert (tv.status, tv.score, tv.note) == ('watching', 8, 'A good one')
    assert tv.key.external_id == '1396'
    assert {(v.season, v.episode, v.when) for v in tv.episode_viewings} == {
        (1, 1, FIRST),
        (1, 2, FIRST + timedelta(days=1)),
    }
    assert tv.season_marks == []

    anime = plans['anime']
    assert (anime.status, anime.score, anime.note) == ('completed', 7, 'Good')
    assert [(p.mal_id, p.progress, p.when) for p in anime.anime_parts] == [
        ('5114', 3, FIRST + timedelta(days=2))
    ]
    assert not any(plan.flags for plan in plans.values())


def test_round_trip_keeps_formula_like_notes_exactly(alice):
    movie_of(alice, note='=1+1')
    show_of(alice, watched=1, note='- good film')

    data = yamtrack.dumps(alice, now=NOW).encode()

    # The file holds the protected form; reading takes the protection off again.
    assert "'=1+1" in data.decode() and "'- good film" in data.decode()
    notes = {plan.kind: plan.note for plan in build_entries(importer.parse(data).rows)}
    assert notes == {'movie': '=1+1', 'tv': '- good film'}


def count_queries(user, build):
    """Return how many queries ``build(user)`` runs."""
    with CaptureQueriesContext(connection) as queries:
        build(user)
    return len(queries)


def test_queries_do_not_grow_with_viewings(django_user_model, alice, bob):
    def library(user, count):
        title = make_movie('Many')
        link(title, 'tmdb_movie', 1000 + count)
        track(user, title)
        for index in range(count):
            view(user, title, FIRST + timedelta(hours=index))
        show = Title.objects.create(kind='tv', original_title='Long', status='ended')
        link(show, 'tmdb_tv', 2000 + count)
        season = Season.objects.create(title=show, number=1, kind='tv')
        track(user, show)
        for number in range(1, count + 1):
            episode = Episode.objects.create(
                season=season,
                number=number,
                tmdb_season_number=1,
                tmdb_episode_number=number,
                air_date=TODAY - timedelta(days=100),
            )
            view(user, show, FIRST + timedelta(hours=number), episode)
        franchise = make_ova_first_anime()
        link(franchise, 'anilist', 70 + count)
        track(user, franchise)
        parts = Season.objects.get(title=franchise, number=2)
        parts.anilist_id = 70 + count
        parts.save()
        AnimeMapping.objects.create(anilist_id=70 + count, mal_id=900 + count)
        for index, episode in enumerate(parts.episodes.all()):
            view(user, franchise, FIRST + timedelta(hours=index), episode)

    library(alice, 3)
    library(bob, 30)

    def csv_rows(user):
        return list(yamtrack.rows(user, now=NOW))

    def build_backup(user):
        return backup.dumps(user, NOW)

    for build in (csv_rows, build_backup):
        assert count_queries(alice, build) == count_queries(bob, build)
    assert len(csv_rows(bob)) > len(csv_rows(alice))
