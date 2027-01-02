from datetime import date, timedelta

from catalog.sync.dates import WINDOW_DAYS, keep_earlier, merge_date

SUNDAY = date(2026, 11, 1)
FRIDAY = date(2026, 10, 30)


def test_the_earlier_streaming_date_wins():
    assert merge_date(SUNDAY, FRIDAY) == (FRIDAY, True)


def test_a_later_tvmaze_date_is_ignored():
    assert merge_date(FRIDAY, SUNDAY) == (FRIDAY, False)


def test_equal_dates_keep_tmdb():
    assert merge_date(SUNDAY, SUNDAY) == (SUNDAY, False)


def test_the_window_edge_is_fourteen_days():
    assert WINDOW_DAYS == 14
    assert merge_date(SUNDAY, SUNDAY - timedelta(days=14)) == (
        SUNDAY - timedelta(days=14),
        True,
    )
    assert merge_date(SUNDAY, SUNDAY - timedelta(days=15)) == (SUNDAY, False)


def test_a_missing_tmdb_date_takes_the_tvmaze_date():
    assert merge_date(None, FRIDAY) == (FRIDAY, True)


def test_a_missing_tvmaze_date_keeps_tmdb():
    assert merge_date(SUNDAY, None) == (SUNDAY, False)


def test_two_missing_dates_stay_missing():
    assert merge_date(None, None) == (None, False)


def test_an_earlier_stored_date_is_kept_when_tvmaze_is_down():
    assert keep_earlier(SUNDAY, FRIDAY) == (FRIDAY, True)


def test_a_later_missing_or_distant_stored_date_gives_way_to_tmdb():
    assert keep_earlier(FRIDAY, SUNDAY) == (FRIDAY, False)
    assert keep_earlier(SUNDAY, None) == (SUNDAY, False)
    far = SUNDAY - timedelta(days=WINDOW_DAYS + 1)
    assert keep_earlier(SUNDAY, far) == (SUNDAY, False)


def test_a_stored_date_survives_a_tmdb_date_that_went_missing():
    assert keep_earlier(None, FRIDAY) == (FRIDAY, True)
