from datetime import UTC, date, datetime, timedelta

import pytest
from catalog.models import Episode, Season
from imports.entries import (
    NOTE_LIMIT,
    AnimePart,
    EntryPlan,
    EpisodeViewing,
    Key,
    SeasonMark,
)
from imports.write import merge, write_title
from providers.models import AnimeMapping
from tracking.models import LibraryEntry, WatchEvent
from tracking_helpers import TODAY, make_ova_first_anime, make_show

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)
LONG_AGO = datetime(2024, 1, 5, 20, 0, tzinfo=UTC)
PLACEHOLDER = datetime(2026, 6, 21, 10, 0, tzinfo=UTC)


def plan(kind: str = 'tv', **fields) -> EntryPlan:
    values = {
        'key': Key('tmdb_tv', '1396'),
        'kind': kind,
        'name': 'Name',
        'status': 'watching',
        'score': 0,
        'note': '',
    }
    values.update(fields)
    return EntryPlan(**values)


def write(user, title, entry_plan, overwrite=False):
    return write_title(
        user, title, entry_plan, overwrite=overwrite, now=NOW, today=TODAY
    )


def events(user, title):
    return WatchEvent.objects.for_user(user).filter(title=title)


def entry_of(user, title):
    return LibraryEntry.objects.for_user(user).get(title=title)


def test_merge_status_score_notes():
    merged = merge(
        [
            plan(status='completed', score=8, note='first'),
            plan(status='planned', score=9, note='second'),
            plan(status='planned', score=0, note='first'),
        ]
    )
    assert merged.status == 'watching'
    assert merged.score == 9  # 8.5 rounds half up, the unrated entry is ignored
    assert merged.note == 'first\n\nsecond'

    assert merge([plan(score=0), plan(score=0)]).score == 0
    assert merge([plan(note='same'), plan(note='same')]).note == 'same'

    cut = merge([plan(note='a' * 3000), plan(note='b' * 2001)])
    assert len(cut.note) == NOTE_LIMIT
    assert 'note_cut' in cut.flags


def test_merge_concatenates_what_the_entries_carry():
    a = plan(
        movie_viewings=[LONG_AGO],
        episode_viewings=[EpisodeViewing(1, 1, LONG_AGO)],
        flags={'bad_date'},
    )
    b = plan(
        season_marks=[SeasonMark(2, LONG_AGO)],
        anime_parts=[AnimePart('5', 2, LONG_AGO)],
        placeholder_viewings=[PLACEHOLDER],
        flags={'import_dated'},
    )
    merged = merge([a, b])
    assert merged.movie_viewings == [LONG_AGO]
    assert merged.episode_viewings == [EpisodeViewing(1, 1, LONG_AGO)]
    assert merged.season_marks == [SeasonMark(2, LONG_AGO)]
    assert merged.anime_parts == [AnimePart('5', 2, LONG_AGO)]
    assert merged.placeholder_viewings == [PLACEHOLDER]
    assert merged.flags == {'bad_date', 'import_dated'}
    assert merge([a]) is a


def test_merge_all_same_status_keeps_it():
    assert merge([plan(status='completed'), plan(status='completed')]).status == (
        'completed'
    )


def test_new_entry_is_created_as_in_the_file(alice, synced_show):
    result = write(
        alice,
        synced_show,
        plan(
            status='planned',
            score=7,
            note='hello',
            episode_viewings=[EpisodeViewing(1, 1, LONG_AGO)],
        ),
    )
    entry = entry_of(alice, synced_show)
    assert result.entry == 'added'
    assert (entry.status, entry.score, entry.note) == ('planned', 7, 'hello')
    assert result.viewings_added == 1


def test_empty_status_becomes_watching(alice, synced_movie):
    write(alice, synced_movie, plan('movie', status=''))
    assert entry_of(alice, synced_movie).status == 'watching'


def test_existing_entry_wins_without_overwrite(alice, synced_show):
    LibraryEntry.objects.create(
        user=alice, title=synced_show, status='dropped', score=3
    )
    result = write(
        alice,
        synced_show,
        plan(
            status='completed',
            score=9,
            note='new',
            episode_viewings=[EpisodeViewing(1, 1, LONG_AGO)],
        ),
    )
    entry = entry_of(alice, synced_show)
    assert result.entry == 'kept'
    assert (entry.status, entry.score, entry.note) == ('dropped', 3, '')
    assert result.viewings_added == 1


def test_overwrite_replaces_but_never_erases(alice, synced_show):
    LibraryEntry.objects.create(
        user=alice, title=synced_show, status='dropped', score=3, note='mine'
    )
    result = write(
        alice, synced_show, plan(status='planned', score=0, note=''), overwrite=True
    )
    entry = entry_of(alice, synced_show)
    assert result.entry == 'overwritten'
    assert (entry.status, entry.score, entry.note) == ('planned', 3, 'mine')

    write(
        alice,
        synced_show,
        plan(status='', score=6, note='theirs'),
        overwrite=True,
    )
    entry = entry_of(alice, synced_show)
    assert (entry.status, entry.score, entry.note) == ('planned', 6, 'theirs')


def test_other_users_data_is_untouched(alice, bob, synced_show):
    LibraryEntry.objects.create(user=bob, title=synced_show, status='dropped', score=2)
    write(
        alice,
        synced_show,
        plan(episode_viewings=[EpisodeViewing(1, 1, LONG_AGO)]),
        overwrite=True,
    )
    assert entry_of(bob, synced_show).status == 'dropped'
    assert not events(bob, synced_show).exists()
    assert events(alice, synced_show).count() == 1


def test_movie_viewings_date_only_uses_the_users_zone(alice, synced_movie):
    alice.profile.timezone = 'Europe/Moscow'
    alice.profile.save()
    write(alice, synced_movie, plan('movie', movie_viewings=[date(2024, 2, 9)]))
    [event] = events(alice, synced_movie)
    assert event.episode_id is None
    assert event.watched_at == datetime(2024, 2, 9, 9, 0, tzinfo=UTC)


def test_a_date_only_movie_viewing_is_not_added_again_after_a_zone_change(
    alice, synced_movie
):
    entry_plan = plan('movie', movie_viewings=[date(2024, 2, 9)])
    first = write(alice, synced_movie, entry_plan)
    alice.profile.timezone = 'Europe/Moscow'
    alice.profile.save()

    second = write(alice, synced_movie, entry_plan)

    assert (first.viewings_added, second.viewings_added) == (1, 0)
    assert second.viewings_existing == 1
    assert events(alice, synced_movie).count() == 1


def test_a_date_only_episode_viewing_is_not_added_again_after_a_zone_change(
    alice, synced_show
):
    entry_plan = plan(episode_viewings=[EpisodeViewing(1, 1, date(2024, 2, 9))])
    write(alice, synced_show, entry_plan)
    alice.profile.timezone = 'Europe/Moscow'
    alice.profile.save()

    second = write(alice, synced_show, entry_plan)

    assert second.viewings_added == 0
    assert second.viewings_existing == 1
    assert events(alice, synced_show).count() == 1


def test_a_date_only_viewing_next_to_an_exact_one_of_the_day_is_existing(
    alice, synced_movie
):
    write(
        alice,
        synced_movie,
        plan('movie', movie_viewings=[datetime(2024, 2, 9, 20, 0, tzinfo=UTC)]),
    )

    result = write(
        alice, synced_movie, plan('movie', movie_viewings=[date(2024, 2, 9)])
    )

    assert (result.viewings_added, result.viewings_existing) == (0, 1)


def test_date_only_viewings_of_consecutive_days_are_two_viewings(alice, synced_movie):
    entry_plan = plan('movie', movie_viewings=[date(2024, 2, 9), date(2024, 2, 10)])
    write(alice, synced_movie, entry_plan)
    alice.profile.timezone = 'Europe/Moscow'
    alice.profile.save()

    result = write(alice, synced_movie, entry_plan)

    assert events(alice, synced_movie).count() == 2
    assert (result.viewings_added, result.viewings_existing) == (0, 2)


def test_exact_moments_are_still_matched_by_the_exact_instant(alice, synced_movie):
    first = datetime(2024, 2, 9, 20, 0, tzinfo=UTC)
    entry_plan = plan('movie', movie_viewings=[first, first + timedelta(hours=1)])

    result = write(alice, synced_movie, entry_plan)

    assert result.viewings_added == 2


def test_a_placeholder_viewing_is_written_for_a_title_with_none(alice, synced_movie):
    entry_plan = plan('movie', status='completed', placeholder_viewings=[PLACEHOLDER])

    result = write(alice, synced_movie, entry_plan)

    assert result.viewings_added == 1
    assert result.flags == {'import_dated': 1}
    [event] = events(alice, synced_movie)
    assert event.watched_at == PLACEHOLDER


def test_a_placeholder_viewing_is_no_rewatch_of_an_existing_viewing(
    alice, synced_movie
):
    WatchEvent.objects.create(user=alice, title=synced_movie, watched_at=LONG_AGO)
    entry_plan = plan('movie', status='completed', placeholder_viewings=[PLACEHOLDER])

    result = write(alice, synced_movie, entry_plan)

    assert (result.viewings_added, result.viewings_existing) == (0, 1)
    assert result.flags == {}
    assert events(alice, synced_movie).count() == 1


def test_a_placeholder_viewing_is_no_rewatch_of_a_viewing_of_the_same_plan(
    alice, synced_movie
):
    entry_plan = plan(
        'movie',
        status='completed',
        movie_viewings=[LONG_AGO],
        placeholder_viewings=[PLACEHOLDER],
    )

    result = write(alice, synced_movie, entry_plan)

    assert (result.viewings_added, result.viewings_existing) == (1, 1)
    [event] = events(alice, synced_movie)
    assert event.watched_at == LONG_AGO


def test_a_placeholder_viewing_is_written_once(alice, synced_movie):
    entry_plan = plan('movie', status='completed', placeholder_viewings=[PLACEHOLDER])

    write(alice, synced_movie, entry_plan)
    second = write(alice, synced_movie, entry_plan)

    assert (second.viewings_added, second.viewings_existing) == (0, 1)
    assert events(alice, synced_movie).count() == 1


def test_second_write_adds_nothing(alice, synced_movie, synced_show):
    movie_plan = plan(
        'movie',
        movie_viewings=[LONG_AGO, date(2024, 2, 9), LONG_AGO + timedelta(days=1)],
    )
    show_plan = plan(
        episode_viewings=[
            EpisodeViewing(1, 1, LONG_AGO),
            EpisodeViewing(1, 1, LONG_AGO + timedelta(days=9)),
            EpisodeViewing(1, 2, LONG_AGO),
        ],
        season_marks=[SeasonMark(1, date(2025, 3, 1))],
    )
    for title, entry_plan in ((synced_movie, movie_plan), (synced_show, show_plan)):
        first = write(alice, title, entry_plan)
        count = events(alice, title).count()
        second = write(alice, title, entry_plan)
        assert first.viewings_added == count
        assert second.viewings_added == 0
        # The show's plan has three viewings and a mark over three aired episodes.
        assert second.viewings_existing == (6 if title is synced_show else count)
        assert events(alice, title).count() == count
        assert second.entry == 'kept'


def test_future_and_unaired_are_skipped(alice, synced_show, synced_movie):
    unaired = Episode.objects.get(season__title=synced_show, season__number=1, number=4)
    result = write(
        alice,
        synced_show,
        plan(
            episode_viewings=[
                EpisodeViewing(1, 1, datetime(2027, 1, 1, tzinfo=UTC)),
                EpisodeViewing(1, unaired.number, LONG_AGO),
                EpisodeViewing(1, 5, LONG_AGO),
            ]
        ),
    )
    assert result.viewings_added == 0
    assert result.flags == {'future': 1, 'not_aired': 2}
    assert not events(alice, synced_show).exists()

    movie = write(alice, synced_movie, plan('movie', movie_viewings=[date(2027, 1, 1)]))
    assert movie.flags == {'future': 1}


def test_episode_lookup_by_tmdb_numbers(alice, synced_show):
    second = Episode.objects.get(season__title=synced_show, season__number=1, number=2)
    Episode.objects.filter(pk=second.pk).update(
        tmdb_season_number=4, tmdb_episode_number=11
    )
    result = write(
        alice,
        synced_show,
        plan(
            episode_viewings=[
                EpisodeViewing(4, 11, LONG_AGO),
                EpisodeViewing(4, 99, LONG_AGO),
            ]
        ),
    )
    assert result.viewings_added == 1
    assert result.flags == {'episode_not_found': 1}
    assert events(alice, synced_show).get().episode_id == second.pk


def test_episode_lookup_falls_back_to_catalog_numbers(alice, synced_show):
    result = write(
        alice, synced_show, plan(episode_viewings=[EpisodeViewing(1, 3, LONG_AGO)])
    )
    assert result.viewings_added == 1
    assert events(alice, synced_show).get().episode.number == 3


def test_season_mark_marks_aired_episodes(alice, synced_show):
    first = Episode.objects.get(season__title=synced_show, season__number=1, number=1)
    earlier = LONG_AGO - timedelta(days=30)
    WatchEvent.objects.create(
        user=alice, title=synced_show, episode=first, watched_at=earlier
    )
    when = date(2025, 3, 1)
    result = write(alice, synced_show, plan(season_marks=[SeasonMark(1, when)]))
    numbers = {
        (e.episode.season.number, e.episode.number) for e in events(alice, synced_show)
    }
    # Three episodes aired; the extra season is not part of season 1.
    assert numbers == {(1, 1), (1, 2), (1, 3)}
    assert result.viewings_added == 2
    assert result.viewings_existing == 1
    assert events(alice, synced_show).filter(episode=first).count() == 1


def test_anime_progress_marks_the_first_n_episodes(alice):
    title = make_ova_first_anime()
    Season.objects.filter(title=title, number=2).update(anilist_id=71)
    AnimeMapping.objects.create(anilist_id=71, mal_id=5114)
    result = write(
        alice,
        title,
        plan(
            'anime',
            key=Key('mal', '5114'),
            anime_parts=[AnimePart('5114', 2, LONG_AGO), AnimePart('999', 3, LONG_AGO)],
        ),
    )
    marked = events(alice, title)
    assert sorted(e.episode.number for e in marked) == [1, 2]
    assert {e.episode.season.number for e in marked} == {2}
    assert {e.watched_at for e in marked} == {LONG_AGO}
    assert result.viewings_added == 2
    assert result.flags == {'anime_season_not_found': 1}


def test_anime_part_without_a_moment_writes_nothing(alice):
    title = make_ova_first_anime()
    Season.objects.filter(title=title, number=2).update(anilist_id=71)
    AnimeMapping.objects.create(anilist_id=71, mal_id=5114)
    result = write(
        alice,
        title,
        plan('anime', key=Key('mal', '5114'), anime_parts=[AnimePart('5114', 2, None)]),
    )
    assert result.flags == {'bad_date': 1}
    assert not events(alice, title).exists()


def test_incomplete_flag(alice):
    title, _, _ = make_show(dated=(-30, -23, -16))
    first = plan(status='completed', episode_viewings=[EpisodeViewing(1, 1, LONG_AGO)])
    assert write(alice, title, first).flags == {'incomplete': 1}

    rest = plan(
        status='completed',
        episode_viewings=[
            EpisodeViewing(1, 2, LONG_AGO),
            EpisodeViewing(1, 3, LONG_AGO),
        ],
    )
    assert write(alice, title, rest).flags == {}

    other, _, _ = make_show('Other', dated=(-30, -23))
    assert write(alice, other, plan(status='planned')).flags == {}


def test_failure_rolls_back_the_title(alice, synced_show, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError('database went away')

    monkeypatch.setattr(WatchEvent.objects, 'bulk_create', boom)
    with pytest.raises(RuntimeError):
        write(
            alice,
            synced_show,
            plan(episode_viewings=[EpisodeViewing(1, 1, LONG_AGO)]),
        )
    assert not LibraryEntry.objects.for_user(alice).filter(title=synced_show).exists()
    assert not events(alice, synced_show).exists()


def numbers(user, title):
    """Return the ``(season, episode)`` of every event of the title, sorted."""
    return sorted(
        (e.episode.season.number, e.episode.number) for e in events(user, title)
    )


def two_shows():
    """Return an anime franchise holding TMDB season 1 of two shows.

    Season 2 (3 episodes) belongs to show 100 and season 3 (the second episode
    has not aired) to show 200; the OVA season 1 has no show.
    """
    title = make_ova_first_anime()
    Season.objects.filter(title=title, number=2).update(tmdb_tv_id=100)
    Season.objects.filter(title=title, number=3).update(tmdb_tv_id=200)
    Episode.objects.filter(season__title=title, season__number=3).update(
        tmdb_season_number=1
    )
    return title


def test_season_mark_prefers_tmdb_numbers_over_catalog_numbers(alice):
    title = make_ova_first_anime()
    # A main season that has no TMDB numbers next to the one that has them.
    Season.objects.filter(title=title, number=1).update(is_extra=False, kind='tv')
    write(alice, title, plan(season_marks=[SeasonMark(1, LONG_AGO)]))
    assert numbers(alice, title) == [(2, 1), (2, 2), (2, 3)]


def test_season_mark_falls_back_to_catalog_numbers(alice):
    title = make_ova_first_anime()
    Season.objects.filter(title=title, number=1).update(is_extra=False, kind='tv')
    # No TMDB season 9 anywhere, and no catalog season 9: nothing to mark.
    result = write(alice, title, plan(season_marks=[SeasonMark(9, LONG_AGO)]))
    assert result.flags == {'episode_not_found': 1}
    # The numberless season is found by its catalog number when TMDB has none.
    Episode.objects.filter(season__title=title).update(tmdb_season_number=None)
    write(alice, title, plan(season_marks=[SeasonMark(1, LONG_AGO)]))
    assert numbers(alice, title) == [(1, 1)]


def test_episode_viewing_of_a_show_marks_only_that_show(alice):
    title = two_shows()
    write(
        alice,
        title,
        plan(
            key=Key('tmdb_tv', '200'),
            episode_viewings=[EpisodeViewing(1, 1, LONG_AGO, '200')],
        ),
    )
    assert numbers(alice, title) == [(3, 1)]


def test_season_mark_of_a_show_marks_only_that_show(alice):
    title = two_shows()
    write(
        alice,
        title,
        plan(key=Key('tmdb_tv', '200'), season_marks=[SeasonMark(1, LONG_AGO, '200')]),
    )
    # Season 3's second episode has not aired.
    assert numbers(alice, title) == [(3, 1)]
    write(
        alice,
        title,
        plan(key=Key('tmdb_tv', '100'), season_marks=[SeasonMark(1, LONG_AGO, '100')]),
    )
    assert numbers(alice, title) == [(2, 1), (2, 2), (2, 3), (3, 1)]


def test_a_show_never_picks_the_episodes_of_another_show(alice):
    title = two_shows()
    result = write(
        alice,
        title,
        plan(
            key=Key('tmdb_tv', '300'),
            episode_viewings=[EpisodeViewing(1, 2, LONG_AGO, '300')],
            season_marks=[SeasonMark(1, LONG_AGO, '300')],
        ),
    )
    # Only the season with no show id is left to fall back on, and it holds
    # neither TMDB season 1 nor an episode 2.
    assert numbers(alice, title) == []
    assert result.flags == {'episode_not_found': 2}


def test_a_show_falls_back_to_seasons_with_no_show_id(alice, synced_show):
    result = write(
        alice,
        synced_show,
        plan(
            key=Key('tmdb_tv', '1396'),
            episode_viewings=[EpisodeViewing(1, 2, LONG_AGO, '1396')],
        ),
    )
    assert result.viewings_added == 1
    assert numbers(alice, synced_show) == [(1, 2)]


def anime_title():
    title = make_ova_first_anime()
    Season.objects.filter(title=title, number=2).update(anilist_id=71)
    AnimeMapping.objects.create(anilist_id=71, mal_id=5114)
    return title


def anime_plan(progress: int, when) -> EntryPlan:
    return plan(
        'anime',
        key=Key('mal', '5114'),
        anime_parts=[AnimePart('5114', progress, when)],
    )


def test_updated_anime_export_adds_only_the_new_episodes(alice):
    title = anime_title()
    later = datetime(2024, 2, 1, 12, 0, tzinfo=UTC)
    write(alice, title, anime_plan(2, LONG_AGO))
    result = write(alice, title, anime_plan(3, date(2024, 2, 1)))
    assert result.viewings_added == 1
    assert result.viewings_existing == 2
    assert events(alice, title).count() == 3
    assert events(alice, title).get(episode__number=3).watched_at == later
    assert events(alice, title).get(episode__number=1).watched_at == LONG_AGO


def test_anime_part_leaves_a_hand_tracked_episode_alone(alice):
    title = anime_title()
    first = Episode.objects.get(season__title=title, season__number=2, number=1)
    mine = LONG_AGO - timedelta(days=100)
    WatchEvent.objects.create(user=alice, title=title, episode=first, watched_at=mine)
    result = write(alice, title, anime_plan(2, LONG_AGO))
    assert result.viewings_added == 1
    assert result.viewings_existing == 1
    assert [e.watched_at for e in events(alice, title).filter(episode=first)] == [mine]


def test_anime_part_written_twice_adds_nothing(alice):
    title = anime_title()
    write(alice, title, anime_plan(2, LONG_AGO))
    second = write(alice, title, anime_plan(2, LONG_AGO))
    assert (second.viewings_added, second.viewings_existing) == (0, 2)
    assert events(alice, title).count() == 2


def test_a_completed_series_with_unwatched_episodes_is_stored_as_watching(
    alice, synced_show
):
    # Three episodes have aired; one is dated later and one has no date yet.
    write(
        alice,
        synced_show,
        plan(status='completed', season_marks=[SeasonMark(1, date(2025, 3, 1))]),
    )
    assert entry_of(alice, synced_show).status == 'watching'


def test_a_series_with_every_main_episode_watched_is_stored_as_completed(alice):
    title, _, _ = make_show(dated=(-30, -23), extra=False)
    write(
        alice,
        title,
        plan(status='watching', season_marks=[SeasonMark(1, date(2025, 3, 1))]),
    )
    assert entry_of(alice, title).status == 'completed'


def test_an_overwritten_entry_is_settled_too(alice):
    title, _, _ = make_show(dated=(-30, -23), extra=False)
    LibraryEntry.objects.create(user=alice, title=title, status='dropped')
    write(
        alice,
        title,
        plan(status='watching', season_marks=[SeasonMark(1, date(2025, 3, 1))]),
        overwrite=True,
    )
    assert entry_of(alice, title).status == 'completed'


def test_a_planned_or_dropped_series_keeps_its_status_whatever_was_watched(alice):
    for status in ('planned', 'dropped'):
        title, _, _ = make_show(status, dated=(-30, -23), extra=False)
        write(
            alice,
            title,
            plan(status=status, season_marks=[SeasonMark(1, date(2025, 3, 1))]),
        )
        assert entry_of(alice, title).status == status


def test_a_completed_movie_stays_completed(alice, synced_movie):
    write(alice, synced_movie, plan('movie', status='completed'))
    assert entry_of(alice, synced_movie).status == 'completed'
