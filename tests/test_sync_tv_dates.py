from datetime import UTC, date, datetime, timedelta

import pytest
from catalog.models import Episode, ExternalId, Season, Title
from catalog.sync import sync_title
from catalog.sync.common import Clients
from fakes import FakeAniList, FakeTmdb, FakeTvmaze, tmdb_season, tmdb_show
from providers.http import ProviderError

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)
# Season 2 on TMDB airs on Sundays; the streaming service releases on Fridays.
SUNDAY = date(2026, 11, 1)
FRIDAY = date(2026, 10, 30)
IMDB = 'tt1'


def tv_title():
    title = Title.objects.create(kind='tv', original_title='placeholder')
    ExternalId.objects.create(title=title, provider='tmdb_tv', external_id='1000')
    return title


def tmdb_client(imdb_id=IMDB):
    seasons = {
        1: tmdb_season(1, 2, date(2025, 7, 13)),
        2: tmdb_season(2, 3, SUNDAY),
    }
    show = tmdb_show(1000, list(seasons.values()), 'Returning Series', 'Show', imdb_id)
    return FakeTmdb(shows={1000: (show, seasons)})


def fridays(offset_days=-2, count=3):
    """TVmaze dates for season 2: the TMDB Sundays moved by ``offset_days``."""
    return {
        (2, n + 1): SUNDAY + timedelta(days=7 * n + offset_days) for n in range(count)
    }


def run(title, tvmaze, tmdb=None):
    clients = Clients(tmdb=tmdb or tmdb_client(), anilist=FakeAniList(), tvmaze=tvmaze)
    sync_title(title, clients, NOW)


def dates(title, season):
    return list(
        Episode.objects.filter(season__title=title, season__number=season)
        .order_by('number')
        .values_list('air_date', flat=True)
    )


def test_streaming_dates_replace_the_later_linear_ones():
    title = tv_title()
    run(title, FakeTvmaze({IMDB: fridays()}))
    assert dates(title, 2) == [FRIDAY, FRIDAY + timedelta(7), FRIDAY + timedelta(14)]
    season = title.seasons.get(number=2)
    assert (season.date_source, season.start_date) == ('tvmaze', FRIDAY)
    assert title.seasons.get(number=1).date_source == 'tmdb'
    assert dates(title, 1) == [date(2025, 7, 13), date(2025, 7, 20)]


def test_a_tvmaze_outage_on_the_first_sync_keeps_the_tmdb_dates():
    title = tv_title()
    run(title, FakeTvmaze(error=ProviderError('down')))
    assert dates(title, 2)[0] == SUNDAY
    assert title.seasons.get(number=2).date_source == 'tmdb'


def test_a_tvmaze_outage_on_a_resync_does_not_bring_back_the_linear_dates():
    title = tv_title()
    run(title, FakeTvmaze({IMDB: fridays()}))
    run(title, FakeTvmaze(error=ProviderError('down')))
    assert dates(title, 2)[0] == FRIDAY
    assert title.seasons.get(number=2).date_source == 'tvmaze'
    assert title.seasons.get(number=2).start_date == FRIDAY


def test_a_show_without_an_imdb_id_never_asks_tvmaze():
    title = tv_title()
    tvmaze = FakeTvmaze({IMDB: fridays()})
    run(title, tvmaze, tmdb_client(imdb_id=''))
    assert tvmaze.calls == []
    assert dates(title, 2)[0] == SUNDAY


def test_a_show_tvmaze_does_not_know_keeps_the_tmdb_dates():
    title = tv_title()
    tvmaze = FakeTvmaze({})
    run(title, tvmaze)
    assert tvmaze.calls == [IMDB]
    assert dates(title, 2)[0] == SUNDAY
    assert title.seasons.get(number=2).date_source == 'tmdb'


def test_a_gap_beyond_the_window_keeps_the_tmdb_dates():
    title = tv_title()
    run(title, FakeTvmaze({IMDB: fridays(offset_days=-30)}))
    assert dates(title, 2)[0] == SUNDAY
    assert title.seasons.get(number=2).date_source == 'tmdb'


def test_an_extra_tvmaze_episode_keeps_the_tmdb_dates_for_the_whole_season():
    # TVmaze counts a double premiere as two episodes: its numbering is shifted by
    # one against TMDB, so a date a week earlier would be the wrong episode's.
    title = tv_title()
    shifted = {(2, 1): SUNDAY, (2, 2): SUNDAY}
    shifted |= {(2, n + 1): SUNDAY + timedelta(days=7 * n - 7) for n in range(2, 4)}
    run(title, FakeTvmaze({IMDB: shifted}))
    assert dates(title, 2) == [SUNDAY, SUNDAY + timedelta(7), SUNDAY + timedelta(14)]
    assert title.seasons.get(number=2).date_source == 'tmdb'


def test_a_missing_tvmaze_episode_keeps_the_tmdb_dates_for_the_whole_season():
    title = tv_title()
    partial = {key: value for key, value in fridays().items() if key != (2, 3)}
    run(title, FakeTvmaze({IMDB: partial}))
    assert dates(title, 2)[0] == SUNDAY
    assert title.seasons.get(number=2).date_source == 'tmdb'


def test_a_healthy_resync_is_idempotent():
    title = tv_title()
    tvmaze = FakeTvmaze({IMDB: fridays()})
    run(title, tvmaze)
    before = dates(title, 2)
    run(title, tvmaze)
    assert dates(title, 2) == before
    assert Episode.objects.filter(season__title=title, season__number=2).count() == 3
    assert Season.objects.get(title=title, number=2).date_source == 'tvmaze'


def test_a_sync_without_a_tvmaze_client_uses_the_tmdb_dates():
    title = tv_title()
    sync_title(title, Clients(tmdb=tmdb_client(), anilist=FakeAniList()), NOW)
    assert dates(title, 2)[0] == SUNDAY
