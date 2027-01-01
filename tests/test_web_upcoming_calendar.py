from datetime import date, timedelta

import pytest
from catalog.models import Episode, Season, Title, TitleTranslation
from tracking.models import LibraryEntry
from web.views import upcoming as views

pytestmark = pytest.mark.django_db

TODAY = date(2027, 1, 15)


def show_on(user, name: str, *days: date, status: str = 'watching') -> Title:
    """Create a tracked show with one main episode on each of ``days``."""
    title = Title.objects.create(
        kind=Title.Kind.TV, original_title=name, status='airing'
    )
    season = Season.objects.create(
        title=title,
        number=1,
        kind=Season.Kind.TV,
        episode_count=len(days),
        episode_source=Season.EpisodeSource.TMDB,
    )
    for number, day in enumerate(days, start=1):
        Episode.objects.create(
            season=season, number=number, absolute_number=number, air_date=day
        )
    LibraryEntry.objects.create(user=user, title=title, status=status)
    return title


def cells(month: views.Month) -> dict[date, views.CalDay]:
    """Return the days of ``month`` by date."""
    return {d.date: d for d in month.days}


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('2027-02', date(2027, 2, 1)),
        ('2000-01', date(2000, 1, 1)),
        ('2100-12', date(2100, 12, 1)),
        ('', date(2027, 1, 1)),
        ('abc', date(2027, 1, 1)),
        ('2027-13', date(2027, 1, 1)),
        ('2027-00', date(2027, 1, 1)),
        ('2027-1', date(2027, 1, 1)),
        ('0000-01', date(2027, 1, 1)),
        ('1999-12', date(2027, 1, 1)),
        ('2101-01', date(2027, 1, 1)),
        ('2027-02-03', date(2027, 1, 1)),
    ],
)
def test_parse_month(value, expected):
    assert views.parse_month(value, TODAY) == expected


@pytest.mark.parametrize(
    ('first', 'start', 'end', 'length'),
    [
        (date(2027, 1, 1), date(2026, 12, 28), date(2027, 1, 31), 35),
        (date(2027, 2, 1), date(2027, 2, 1), date(2027, 2, 28), 28),
        (date(2024, 2, 1), date(2024, 1, 29), date(2024, 3, 3), 35),
        (date(2027, 5, 1), date(2027, 4, 26), date(2027, 6, 6), 42),
    ],
)
def test_grid_days_are_whole_weeks_from_monday(first, start, end, length):
    days = views.grid_days(first)
    assert (days[0], days[-1], len(days)) == (start, end, length)
    assert days[0].weekday() == 0
    assert days[-1].weekday() == 6
    assert all(b - a == timedelta(days=1) for a, b in zip(days, days[1:]))


def test_a_leap_february_has_its_29th():
    assert date(2024, 2, 29) in views.grid_days(date(2024, 2, 1))


def test_the_month_marks_its_days(alice):
    month = views.build_month(alice, date(2027, 1, 1), TODAY)
    by_date = cells(month)
    assert by_date[date(2026, 12, 31)].in_month is False
    assert by_date[date(2027, 1, 1)].in_month is True
    assert by_date[date(2027, 1, 15)].is_today is True
    assert by_date[date(2027, 1, 14)].is_past is True
    assert by_date[date(2027, 1, 15)].is_past is False
    assert by_date[date(2027, 1, 16)].is_past is False
    assert sum(d.is_today for d in month.days) == 1


def test_the_neighbouring_months_and_the_limits(alice):
    month = views.build_month(alice, date(2027, 1, 1), TODAY)
    assert (month.previous, month.next) == (date(2026, 12, 1), date(2027, 2, 1))
    first = views.build_month(alice, date(2000, 1, 1), TODAY)
    assert first.previous is None
    assert first.next == date(2000, 2, 1)
    last = views.build_month(alice, date(2100, 12, 1), TODAY)
    assert last.previous == date(2100, 11, 1)
    assert last.next is None


def test_a_release_lands_on_its_day_and_month_ends_are_kept(alice):
    title = show_on(
        alice, 'Edge', date(2027, 1, 31), date(2027, 2, 1), date(2027, 1, 1)
    )
    january = cells(views.build_month(alice, date(2027, 1, 1), TODAY))
    assert [i.title for i in january[date(2027, 1, 31)].items] == [title]
    assert [i.title for i in january[date(2027, 1, 1)].items] == [title]
    february = cells(views.build_month(alice, date(2027, 2, 1), TODAY))
    assert [i.title for i in february[date(2027, 2, 1)].items] == [title]
    assert date(2027, 1, 31) not in february


def test_the_days_of_a_neighbouring_month_stay_empty(alice):
    show_on(alice, 'Before', date(2026, 11, 30))
    december = cells(views.build_month(alice, date(2026, 12, 1), TODAY))
    assert december[date(2026, 11, 30)].in_month is False
    assert december[date(2026, 11, 30)].items == []


def test_a_leap_day_release_lands(alice):
    title = show_on(alice, 'Leap', date(2024, 2, 29))
    month = cells(views.build_month(alice, date(2024, 2, 1), TODAY))
    assert [i.title for i in month[date(2024, 2, 29)].items] == [title]


def test_several_episodes_of_one_show_land_on_several_days(alice):
    show_on(alice, 'Weekly', date(2027, 1, 7), date(2027, 1, 14), date(2027, 1, 21))
    month = cells(views.build_month(alice, date(2027, 1, 1), TODAY))
    with_items = sorted(d for d, cell in month.items() if cell.items)
    assert with_items == [date(2027, 1, 7), date(2027, 1, 14), date(2027, 1, 21)]


def test_a_day_sorts_its_releases_by_the_title_in_the_users_language(alice):
    day = date(2027, 1, 8)
    zed = show_on(alice, 'Zed', day)
    abe = show_on(alice, 'Abe', day)
    month = cells(views.build_month(alice, date(2027, 1, 1), TODAY))
    assert [i.title for i in month[day].items] == [abe, zed]
    TitleTranslation.objects.create(title=zed, language='ru', name='А-первый')
    TitleTranslation.objects.create(title=abe, language='ru', name='Я-последний')
    alice.profile.metadata_language = 'ru'
    alice.profile.save()
    month = cells(views.build_month(alice, date(2027, 1, 1), TODAY))
    assert [i.title for i in month[day].items] == [zed, abe]
