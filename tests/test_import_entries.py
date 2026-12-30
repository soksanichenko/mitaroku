import time
from datetime import UTC, date, datetime

from import_helpers import csv_bytes, row
from imports.entries import (
    AnimePart,
    EntryPlan,
    EpisodeViewing,
    Key,
    SeasonMark,
    build_entries,
)
from imports.yamtrack import parse
from tracking.services import MAX_NOTE_LENGTH


def plans(*rows: dict[str, str]) -> list[EntryPlan]:
    return build_entries(parse(csv_bytes(*rows)).rows)


def at(day: int, hour: int = 20) -> datetime:
    return datetime(2023, 4, day, hour, tzinfo=UTC)


def test_key_string():
    assert str(Key('tmdb_movie', '949')) == 'tmdb_movie:949'


def test_movie_with_dated_row_and_entry_row():
    [plan] = plans(
        row(
            media_id='949',
            media_type='movie',
            title='Heat',
            status='Completed',
            score='9.0',
            progress='1',
            notes='great',
        ),
        row(
            media_id='949',
            media_type='movie',
            title='Heat',
            status='Completed',
            progress='0',
            end_date='2023-04-06T20:00:00Z',
        ),
    )
    assert plan.key == Key('tmdb_movie', '949')
    assert plan.kind == 'movie'
    assert plan.name == 'Heat'
    assert plan.movie_viewings == [at(6)]
    assert plan.status == 'completed'
    assert plan.score == 9
    assert plan.note == 'great'
    assert plan.flags == set()


def test_movie_status_prefers_the_row_without_a_date():
    [plan] = plans(
        row(
            media_id='1',
            media_type='movie',
            status='Dropped',
            end_date='2023-04-06T20:00:00Z',
        ),
        row(media_id='1', media_type='movie', status='Completed'),
    )
    assert plan.status == 'completed'


def test_movie_score_is_the_largest_and_notes_are_joined_without_repeats():
    [plan] = plans(
        row(media_id='1', media_type='movie', score='6.0', notes='a'),
        row(media_id='1', media_type='movie', score='8.0', notes='b'),
        row(media_id='1', media_type='movie', score='7.0', notes='a'),
        row(media_id='1', media_type='movie', notes=''),
    )
    assert plan.score == 8
    assert plan.note == 'a\n\nb'


def test_movie_rewatch():
    [plan] = plans(
        row(media_id='1', media_type='movie', end_date='2023-04-06T20:00:00Z'),
        row(media_id='1', media_type='movie', end_date='2023-04-07T20:00:00Z'),
        row(media_id='1', media_type='movie', end_date='2023-04-08T20:00:00Z'),
    )
    assert plan.movie_viewings == [at(6), at(7), at(8)]
    [plan] = plans(
        row(media_id='1', media_type='movie', end_date='2023-04-06T20:00:00Z'),
        row(media_id='1', media_type='movie', end_date='2023-04-06T20:00:00Z'),
    )
    assert plan.movie_viewings == [at(6)]


def test_movie_without_any_date_uses_import_time():
    [plan] = plans(
        row(
            media_id='1',
            media_type='movie',
            status='Completed',
            progressed_at='2026-06-21T10:00:00Z',
        )
    )
    # Only a placeholder: it is written when the title has no other viewing.
    assert plan.movie_viewings == []
    assert plan.placeholder_viewings == [datetime(2026, 6, 21, 10, tzinfo=UTC)]
    assert plan.flags == set()


def test_completed_movie_without_any_moment_is_flagged():
    [plan] = plans(row(media_id='1', media_type='movie', status='Completed'))
    assert plan.movie_viewings == []
    assert plan.flags == {'bad_date'}


def test_unreadable_end_date_is_flagged():
    [plan] = plans(
        row(media_id='1', media_type='movie', status='Planning', end_date='soon')
    )
    assert plan.movie_viewings == []
    assert plan.flags == {'bad_date'}


def test_planned_movie_has_no_viewing():
    [plan] = plans(
        row(
            media_id='1',
            media_type='movie',
            status='Planning',
            progressed_at='2026-06-21T10:00:00Z',
        )
    )
    assert plan.status == 'planned'
    assert plan.movie_viewings == []
    assert plan.flags == set()


def test_tv_episode_rows_and_title_record():
    [plan] = plans(
        row(
            media_id='1396',
            media_type='tv',
            title='Breaking Bad',
            status='In progress',
            score='8.0',
            notes='slow start',
        ),
        row(
            media_id='1396',
            media_type='season',
            season_number='1',
            status='Completed',
            end_date='2023-04-08T20:00:00Z',
        ),
        row(
            media_id='1396',
            media_type='episode',
            season_number='1',
            episode_number='1',
            end_date='2023-04-06T20:00:00Z',
        ),
        row(
            media_id='1396',
            media_type='episode',
            season_number='1',
            episode_number='2',
            end_date='2023-04-07T20:00:00Z',
        ),
    )
    assert plan.key == Key('tmdb_tv', '1396')
    assert plan.kind == 'tv'
    assert plan.name == 'Breaking Bad'
    assert plan.status == 'watching'
    assert plan.score == 8
    assert plan.note == 'slow start'
    assert plan.episode_viewings == [
        EpisodeViewing(1, 1, at(6), '1396'),
        EpisodeViewing(1, 2, at(7), '1396'),
    ]
    assert plan.season_marks == []
    assert plan.flags == set()


def test_completed_season_without_episode_rows_is_a_mark():
    [plan] = plans(
        row(media_id='1', media_type='tv', status='Completed'),
        row(
            media_id='1',
            media_type='season',
            season_number='2',
            status='Completed',
            end_date='2023-04-06T20:00:00Z',
        ),
        row(
            media_id='1',
            media_type='season',
            season_number='3',
            status='In progress',
            end_date='2023-04-06T20:00:00Z',
        ),
    )
    assert plan.season_marks == [SeasonMark(2, at(6), '1')]
    assert plan.flags == set()


def test_viewings_of_a_show_without_an_id_carry_no_show():
    [plan] = plans(
        row(media_id='', media_type='tv', title='No Id', status='Completed'),
        row(
            media_id='',
            media_type='episode',
            title='No Id',
            season_number='1',
            episode_number='1',
            end_date='2023-04-06T20:00:00Z',
        ),
        row(
            media_id='',
            media_type='season',
            title='No Id',
            season_number='2',
            status='Completed',
            end_date='2023-04-06T20:00:00Z',
        ),
    )
    assert plan.key.provider == ''
    assert plan.episode_viewings == [EpisodeViewing(1, 1, at(6), '')]
    assert plan.season_marks == [SeasonMark(2, at(6), '')]


def test_completed_season_without_a_date_is_flagged():
    [plan] = plans(
        row(media_id='1', media_type='season', season_number='2', status='Completed')
    )
    assert plan.season_marks == []
    assert plan.flags == {'bad_date'}


def test_show_without_title_row_is_watching():
    [plan] = plans(
        row(
            media_id='1',
            media_type='episode',
            season_number='1',
            episode_number='1',
            end_date='2023-04-06T20:00:00Z',
        )
    )
    assert plan.status == 'watching'
    assert plan.score == 0


def test_episode_row_without_numbers_is_flagged():
    [plan] = plans(
        row(media_id='1', media_type='tv'),
        row(media_id='1', media_type='episode', end_date='2023-04-06T20:00:00Z'),
        row(
            media_id='1',
            media_type='episode',
            season_number='1',
            end_date='2023-04-06T20:00:00Z',
        ),
    )
    assert plan.episode_viewings == []
    assert plan.flags == {'bad_episode_row'}


def test_episode_row_without_a_date_is_ignored_and_flagged():
    [plan] = plans(
        row(media_id='1', media_type='episode', season_number='1', episode_number='1')
    )
    assert plan.episode_viewings == []
    assert plan.flags == {'bad_date'}


def test_anime_progress_and_date():
    [plan] = plans(
        row(
            source='mal',
            media_id='107',
            media_type='anime',
            title='Cowboy Bebop',
            status='Completed',
            score='9.0',
            progress='13',
            end_date='2023-04-06T20:00:00Z',
            notes='classic',
        )
    )
    assert plan.key == Key('mal', '107')
    assert plan.kind == 'anime'
    assert plan.anime_parts == [AnimePart('107', 13, at(6))]
    assert plan.status == 'completed'
    assert plan.score == 9
    assert plan.note == 'classic'


def test_anime_without_end_date_falls_back_to_import_time():
    plan, _ = plans(
        row(
            source='mal',
            media_id='107',
            media_type='anime',
            progress='13',
            progressed_at='2026-06-21T10:00:00Z',
        ),
        row(source='mal', media_id='108', media_type='anime', progress='2'),
    )
    assert plan.anime_parts == [
        AnimePart('107', 13, datetime(2026, 6, 21, 10, tzinfo=UTC))
    ]


def test_anime_part_without_any_date_has_no_moment():
    [plan] = plans(row(source='mal', media_id='107', media_type='anime', progress='2'))
    assert plan.anime_parts == [AnimePart('107', 2, None)]


def test_unusable_ids_get_a_title_key():
    empty, manual, letters, anime_on_tmdb = plans(
        row(media_type='movie', title='The Title'),
        row(source='manual', media_id='5', media_type='tv', title='The Title'),
        row(media_id='x1', media_type='anime', title='The Title'),
        row(media_id='5', source='tmdb', media_type='anime', title='Other'),
    )
    assert empty.key == Key('', 'The Title')
    assert manual.key == Key('', 'The Title')
    assert letters.key == Key('', 'The Title')
    assert anime_on_tmdb.key == Key('', 'Other')
    assert [p.kind for p in (empty, manual, letters)] == ['movie', 'tv', 'anime']


def test_rows_with_the_same_title_and_no_id_make_one_entry():
    [plan] = plans(
        row(media_type='movie', title='The Title', end_date='2023-04-06T20:00:00Z'),
        row(media_type='movie', title='The Title', status='Completed'),
    )
    assert plan.key == Key('', 'The Title')
    assert plan.movie_viewings == [at(6)]
    assert plan.status == 'completed'


def test_long_note_is_cut():
    [plan] = plans(row(media_id='1', media_type='movie', notes='x' * 6000))
    assert len(plan.note) == MAX_NOTE_LENGTH == 5000
    assert plan.flags == {'note_cut'}


def test_order_of_first_appearance():
    result = plans(
        row(media_id='3', media_type='movie'),
        row(media_id='1', media_type='tv'),
        row(media_id='3', media_type='movie'),
        row(source='mal', media_id='2', media_type='anime'),
        row(media_id='1', media_type='episode', season_number='1', episode_number='1'),
    )
    assert [str(p.key) for p in result] == ['tmdb_movie:3', 'tmdb_tv:1', 'mal:2']


def test_title_keyed_movie_and_show_have_different_refs():
    movie, show = plans(
        row(media_type='movie', title='The Title'),
        row(media_type='tv', title='The Title'),
    )
    assert movie.key == show.key == Key('', 'The Title')
    assert movie.ref != show.ref


def test_refs_are_unique_and_stable():
    rows = (
        row(media_id='603', media_type='movie', title='The Matrix'),
        row(media_id='603', media_type='tv', title='The Matrix'),
        row(media_type='movie', title='The Title'),
        row(source='mal', media_type='anime', title='The Title'),
    )
    first = [p.ref for p in plans(*rows)]
    assert len(set(first)) == 4
    assert first == [p.ref for p in plans(*rows)]


def test_id_based_ref_is_the_key_string():
    [plan] = plans(row(media_id='603', media_type='movie'))
    assert plan.ref == 'tmdb_movie:603'


def test_planned_movie_with_an_end_date_still_has_a_viewing():
    [plan] = plans(
        row(
            media_id='1',
            media_type='movie',
            status='Planning',
            end_date='2023-04-06T20:00:00Z',
        )
    )
    assert plan.status == 'planned'
    assert plan.movie_viewings == [at(6)]


def test_a_zero_padded_show_id_is_the_show_the_resolver_finds():
    [plan] = plans(
        row(
            media_id='01396',
            media_type='episode',
            title='Show',
            season_number='1',
            episode_number='1',
            end_date='2024-01-05',
        ),
        row(
            media_id='01396',
            media_type='season',
            title='Show',
            season_number='2',
            status='Completed',
            end_date='2024-02-05',
        ),
    )

    assert plan.key == Key('tmdb_tv', '01396')
    assert [v.show for v in plan.episode_viewings] == ['1396']
    assert [m.show for m in plan.season_marks] == ['1396']


def test_planning_many_episode_rows_of_one_show_is_fast():
    rows = [
        row(
            media_id='1396',
            media_type='episode',
            title='Long show',
            season_number=str(number // 1000 + 1),
            episode_number=str(number % 1000 + 1),
            end_date='2024-01-05',
        )
        for number in range(20_000)
    ]
    parsed = parse(csv_bytes(*rows)).rows

    started = time.monotonic()
    [plan] = build_entries(parsed)

    assert time.monotonic() - started < 2
    assert len(plan.episode_viewings) == 20_000
    assert plan.episode_viewings[0] == EpisodeViewing(1, 1, date(2024, 1, 5), '1396')
    assert plan.episode_viewings[-1].episode == 1000
    assert plan.episode_viewings[-1].season == 20


def test_repeated_rows_are_planned_once_in_order():
    [plan] = plans(
        *(
            row(
                media_id='1396',
                media_type='episode',
                season_number=str(season),
                episode_number='1',
                end_date='2024-01-05',
            )
            for season in (2, 1, 2, 1)
        )
    )

    assert [v.season for v in plan.episode_viewings] == [2, 1]
