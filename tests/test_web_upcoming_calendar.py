import re
from datetime import date, timedelta

import pytest
from catalog.models import Episode, Season, Title, TitleTranslation
from django.db import connection
from django.test.utils import CaptureQueriesContext
from test_web_library import APP_CSS, desktop_rule
from tracking.models import LibraryEntry
from tracking_helpers import make_movie, make_show, watch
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


# The page. The ``today`` fixture freezes the date at 2026-10-19.

HTMX = {'HTTP_HX_REQUEST': 'true'}


def page(client, headers, query: str = '', **extra) -> str:
    """Return the HTML of ``/upcoming/`` with ``query``."""
    response = client.get(f'/upcoming/{query}', **headers, **extra)
    assert response.status_code == 200
    return response.content.decode()


def cell(html: str, iso: str) -> str:
    """Return the HTML of the day cell of ``iso`` (empty if there is none)."""
    grid = html.split('<ol class="mt-cal-grid">')[-1].split('</ol>')[0]
    for part in grid.split('<li class="mt-cal-day')[1:]:
        if f'datetime="{iso}"' in part:
            return part
    return ''


def track(user, title, status: str = 'watching') -> LibraryEntry:
    """Put ``title`` into the library of ``user``."""
    return LibraryEntry.objects.create(user=user, title=title, status=status)


def watching_show(user, name: str, *offsets: int, **fields):
    """Create a tracked main-season show with episodes ``offsets`` days from today."""
    title, episodes, _ = make_show(name, dated=offsets, extra=False, **fields)
    track(user, title)
    return title, episodes


def test_the_calendar_is_the_default_view_and_the_list_is_one_toggle_away(
    client, portal_headers, alice, today
):
    watching_show(alice, 'Weekly', 3)
    html = page(client, portal_headers)
    assert 'id="up-calendar"' in html
    assert 'mt-up-group' not in html
    listing = page(client, portal_headers, '?view=list')
    assert 'mt-up-group' in listing
    assert 'id="up-calendar"' not in listing
    assert re.search(r'<a[^>]*href="/upcoming/\?view=list"', html)
    assert re.search(r'<a[^>]*aria-current="page"[^>]*>\s*Calendar', html)
    assert re.search(r'<a[^>]*aria-current="page"[^>]*>\s*List', listing)


def test_a_release_is_in_the_cell_of_its_day(client, portal_headers, alice, today):
    watching_show(alice, 'Weekly', 3, 10)
    html = page(client, portal_headers)
    first = cell(html, '2026-10-22')
    assert 'Weekly' in first and 'S1E1' in first
    assert 'Weekly' in cell(html, '2026-10-29')
    assert 'Weekly' not in cell(html, '2026-10-23')


def test_a_movie_is_a_premiere_on_its_day(client, portal_headers, alice, today):
    track(alice, make_movie('Film', release_offset=4))
    assert 'Movie premiere' in cell(page(client, portal_headers), '2026-10-23')


def test_titles_are_escaped(client, portal_headers, alice, today):
    watching_show(alice, '<script>alert(1)</script>', 3)
    html = page(client, portal_headers)
    assert '<script>alert(1)' not in html
    assert '&lt;script&gt;alert(1)' in cell(html, '2026-10-22')


def test_more_than_three_releases_get_a_more_button(
    client, portal_headers, alice, today
):
    for index in range(4):
        watching_show(alice, f'Show {index}', 3)
    day = cell(page(client, portal_headers), '2026-10-22')
    assert day.count('class="mt-cal-ev') == 4
    assert day.count('mt-cal-extra') == 1
    assert re.search(r'<button[^>]*mt-cal-more[^>]*>\s*(<span[^>]*>)?\s*\+1 more', day)


def test_three_releases_need_no_more_button(client, portal_headers, alice, today):
    for index in range(3):
        watching_show(alice, f'Show {index}', 3)
    day = cell(page(client, portal_headers), '2026-10-22')
    assert day.count('class="mt-cal-ev') == 3
    assert 'mt-cal-more' not in day and 'mt-cal-extra' not in day


def test_the_month_parameter_chooses_the_month(client, portal_headers, alice, today):
    assert '>October 2026<' in page(client, portal_headers)
    html = page(client, portal_headers, '?month=2026-11')
    assert '>November 2026<' in html
    assert cell(html, '2026-11-15')
    assert '>October 2026<' in page(client, portal_headers, '?month=garbage')


def test_the_month_links_lead_to_the_neighbours(client, portal_headers, alice, today):
    html = page(client, portal_headers)
    previous = re.search(r'<a [^>]*mt-cal-prev[^>]*>', html).group()
    following = re.search(r'<a [^>]*mt-cal-next[^>]*>', html).group()
    assert 'href="/upcoming/?month=2026-09"' in previous
    assert 'href="/upcoming/?month=2026-11"' in following
    assert 'aria-label="Previous month: September 2026"' in previous
    assert 'aria-label="Next month: November 2026"' in following
    assert 'hx-get="/upcoming/?month=2026-09"' in previous
    assert 'hx-get="/upcoming/?month=2026-11"' in following
    for link in (previous, following):
        assert 'hx-target="#up-calendar"' in link
        assert 'hx-swap="outerHTML"' in link
        assert 'hx-push-url="true"' in link


def test_the_month_links_end_at_the_limits(client, portal_headers, alice, today):
    first = page(client, portal_headers, '?month=2000-01')
    assert 'mt-cal-prev' not in first and 'mt-cal-next' in first
    last = page(client, portal_headers, '?month=2100-12')
    assert 'mt-cal-next' not in last and 'mt-cal-prev' in last


def test_the_undated_block_shows_in_both_views(client, portal_headers, alice, today):
    title, _, _ = make_show('Waiting', dated=(None,), extra=False)
    track(alice, title)
    for query in ('', '?view=list'):
        html = page(client, portal_headers, query)
        assert 'Date not announced' in html
        assert 'Waiting' in html.split('Date not announced', 1)[1]
    Title.objects.filter(pk=title.pk).update(status='ended')
    assert 'Date not announced' not in page(client, portal_headers)


def test_the_htmx_answer_is_only_the_calendar_region(
    client, portal_headers, alice, today
):
    response = client.get('/upcoming/?month=2026-11', **portal_headers, **HTMX)
    html = response.content.decode()
    assert 'id="up-calendar"' in html
    assert '<html' not in html
    assert re.search(
        r'<p id="up-live"[^>]*hx-swap-oob="innerHTML"[^>]*>November 2026<', html
    )
    assert 'HX-Request' in response['Vary']
    full = client.get('/upcoming/?month=2026-11', **portal_headers)
    assert '<html' in full.content.decode()
    restore = client.get(
        '/upcoming/?month=2026-11',
        **portal_headers,
        **HTMX,
        HTTP_HX_HISTORY_RESTORE_REQUEST='true',
    )
    assert '<html' in restore.content.decode()


def test_the_page_has_a_live_region_outside_the_region(
    client, portal_headers, alice, today
):
    html = page(client, portal_headers)
    assert re.search(r'<p id="up-live"[^>]*role="status"', html)
    assert html.index('id="up-live"') < html.index('id="up-calendar"')


def test_only_watching_titles_appear(client, portal_headers, alice, today):
    for index, status in enumerate(['planned', 'dropped', 'completed']):
        title, _, _ = make_show(f'Not {status}', dated=(3,), extra=False)
        track(alice, title, status)
    track(alice, make_movie('Not film', release_offset=3), 'planned')
    assert 'Not ' not in cell(page(client, portal_headers), '2026-10-22')


def test_extra_episodes_do_not_appear(client, portal_headers, alice, today):
    title, _, extra = make_show('Specials', dated=(40,), extra=True)
    Episode.objects.filter(pk=extra.pk).update(air_date=date(2026, 10, 22))
    track(alice, title)
    assert 'Specials' not in cell(page(client, portal_headers), '2026-10-22')


def test_other_users_titles_do_not_appear(client, portal_headers, alice, bob, today):
    watching_show(bob, 'Bobs', 3)
    assert 'Bobs' not in page(client, portal_headers)


def test_past_and_watched_releases_show_dimmed_and_today_is_marked(
    client, portal_headers, alice, today
):
    _, episodes = watching_show(alice, 'Done', -3, 0)
    watch(alice, episodes[0])
    html = page(client, portal_headers)
    past = cell(html, '2026-10-16')
    assert 'Done' in past and 'is-past' in past.split('>')[0]
    current = cell(html, '2026-10-19')
    assert 'is-today' in current.split('>')[0] and 'Done' in current
    assert 'is-past' not in current.split('>')[0]


def test_every_day_is_named_for_screen_readers(client, portal_headers, alice, today):
    html = page(client, portal_headers)
    grid = html.split('<ol class="mt-cal-grid">')[-1].split('</ol>')[0]
    days = re.findall(r'<time datetime="(\d{4}-\d{2}-\d{2})"', grid)
    assert days[0] == '2026-09-28' and days[-1] == '2026-11-01'
    assert len(days) == len(set(days)) == 35
    assert re.search(r'class="mt-cal-dow"[^>]*aria-hidden="true"', html)
    assert 'Thu, Oct 22' in cell(html, '2026-10-22')


def test_the_query_count_does_not_grow_with_the_releases(
    client, portal_headers, alice, today
):
    def count() -> int:
        with CaptureQueriesContext(connection) as ran:
            page(client, portal_headers)
        return len(ran)

    watching_show(alice, 'First', 2, 9)
    count()  # the first request also creates the session and the profile
    before = count()
    for index in range(5):
        watching_show(alice, f'More {index}', 3, 10, 17)
    assert count() == before


def test_a_busy_day_opens_in_place_with_alpine(client, portal_headers, alice, today):
    for index in range(4):
        watching_show(alice, f'Show {index}', 3)
    watching_show(alice, 'Solo', 4)
    html = page(client, portal_headers)
    busy = cell(html, '2026-10-22')
    opening = busy.split('>')[0]
    assert 'x-data="{ open: false }"' in opening
    assert 'x-init="$el.classList.add(\'is-js\')"' in opening
    assert ':class="{ \'is-open\': open }"' in opening
    button = re.search(r'<button[^>]*mt-cal-more[^>]*>', busy).group()
    assert '@click="open = !open"' in button
    assert ':aria-expanded="open"' in button and 'aria-expanded="false"' in button
    assert 'aria-label="1 more release on Thu, Oct 22"' in button
    assert 'x-data' not in cell(html, '2026-10-23').split('>')[0]
    assert re.search(r'<span x-show="open" x-cloak>Show less</span>', busy)
    assert 'hidden' not in re.search(r'<span x-show="open"[^>]*>', busy).group()


def css_rule(selector: str) -> str:
    """Return the body of the rule of exactly ``selector`` (outside any media query)."""
    found = re.search(
        rf'(?m)^{re.escape(selector)}\s*{{([^}}]*)}}', APP_CSS.read_text()
    )
    assert found, selector
    return found.group(1)


def test_the_calendar_is_a_grid_on_a_desktop_and_an_agenda_on_a_phone():
    assert 'repeat(7' in desktop_rule('.mt-cal-grid')
    assert 'display: none' in css_rule('.mt-cal-day.is-empty')
    assert 'display: none' in css_rule('.mt-cal-day.is-out')
    assert 'display: none' in css_rule('.mt-cal-dnum')
    assert 'display: block' in desktop_rule('.mt-cal-day.is-empty')
    assert 'display: block' in desktop_rule('.mt-cal-day.is-out')
    assert 'display: inline-block' in desktop_rule('.mt-cal-dnum')
    assert 'clip-path' in desktop_rule('.mt-cal-dfull')


def test_the_extras_hide_only_on_a_desktop_and_only_with_javascript():
    assert 'display: none' in desktop_rule(
        '.mt-cal-day.is-js:not(.is-open) .mt-cal-extra'
    )
    assert 'display: none' in css_rule('.mt-cal-more')
    assert 'display: block' in desktop_rule('.mt-cal-day.is-js .mt-cal-more')
    phone_css = (
        APP_CSS.read_text()
        .split('/* Upcoming calendar.')[-1]
        .split('@media (min-width: 720px)')[0]
    )
    assert '.mt-cal-extra' not in phone_css


def test_the_busy_day_and_the_links_can_be_focused_and_seen():
    css = APP_CSS.read_text()
    assert re.search(r'\.mt-cal-link:focus-visible\s*{[^}]*outline', css)
    assert re.search(r'\.mt-cal-more:focus-visible\s*{[^}]*outline', css)
    assert re.search(r'\.mt-cal-btn:focus-visible\s*{[^}]*outline', css)


def test_the_view_toggle_marks_the_current_view():
    css = APP_CSS.read_text()
    assert re.search(r"\.mt-up-toggle a\[aria-current='page'\]\s*{[^}]*background", css)
    assert re.search(r'\.mt-up-toggle a:focus-visible\s*{[^}]*outline', css)


def test_the_calendar_is_translated_to_russian(client, portal_headers, alice, today):
    alice.profile.interface_language = 'ru'
    alice.profile.save()
    for index in range(4):
        watching_show(alice, f'Show {index}', 3)
    track(alice, make_movie('Film', release_offset=4))
    html = page(client, portal_headers)
    for text in (
        '>Октябрь 2026<',
        'Календарь',
        'Список',
        'aria-label="Предыдущий месяц: Сентябрь 2026"',
        'aria-label="Следующий месяц: Ноябрь 2026"',
        'aria-label="ещё 1 релиз, Чт, 22 окт."',
        'ещё 1',
        'Свернуть',
        'Премьера фильма',
        'Сегодня',
    ):
        assert text in html, text
    for english in (
        'Previous month',
        'Next month',
        '+1 more',
        'more release',
        'Show less',
    ):
        assert english not in html, english
    live = client.get('/upcoming/?month=2026-11', **portal_headers, **HTMX)
    assert re.search(r'id="up-live"[^>]*>Ноябрь 2026<', live.content.decode())


def test_the_month_links_keep_the_keyboard_focus_across_the_swap(
    client, portal_headers, alice, today
):
    html = page(client, portal_headers)
    for name in ('prev', 'next', 'today'):
        link = re.search(rf'<a [^>]*mt-cal-{name}[^>]*>', html).group()
        assert f'id="up-{name}"' in link
        assert f"@click=\"mtFocusAfter('up-{name}', 'up-month')\"" in link
    heading = re.search(r'<h2 [^>]*id="up-month"[^>]*>', html).group()
    assert 'tabindex="-1"' in heading
    limit = page(client, portal_headers, '?month=2100-12')
    assert 'id="up-next"' not in limit
    assert "mtFocusAfter('up-next', 'up-month')" not in limit


def test_an_empty_month_says_so_and_links_to_the_library(
    client, portal_headers, alice, today
):
    html = page(client, portal_headers)
    assert 'No releases this month' in html
    assert 'href="/library/"' in html.split('No releases this month')[1][:400]
    watching_show(alice, 'Weekly', 3)
    assert 'No releases this month' not in page(client, portal_headers)
    assert 'No releases this month' in page(client, portal_headers, '?month=2027-05')


def test_a_failed_month_change_shows_the_error_block(
    client, portal_headers, alice, today
):
    html = page(client, portal_headers)
    root = re.search(r'<div class="mt-upcoming"[^>]*>', html).group()
    assert 'x-data="{ failed: false }"' in root
    assert '@htmx:response-error="failed = true"' in root
    assert '@htmx:send-error="failed = true"' in root
    assert '@htmx:timeout="failed = true"' in root
    assert '@htmx:after-swap="failed = false"' in root
    error = re.search(r'<div id="up-error"[^>]*>', html).group()
    assert 'x-show="failed"' in error and 'x-cloak' in error
    assert 'role="alert"' in html.split('id="up-error"')[1]
    assert 'id="up-error"' not in page(client, portal_headers, '?view=list')


def test_the_open_button_is_named_for_its_state(client, portal_headers, alice, today):
    for index in range(4):
        watching_show(alice, f'Show {index}', 3)
    busy = cell(page(client, portal_headers), '2026-10-22')
    button = re.search(r'<button[^>]*mt-cal-more[^>]*>', busy).group()
    assert "open ? 'Show less' : '1 more release on Thu, Oct 22'" in button


def test_episodes_of_one_show_on_one_day_keep_their_order(alice):
    title = Title.objects.create(
        kind=Title.Kind.TV, original_title='Drop', status='airing'
    )
    season = Season.objects.create(
        title=title,
        number=1,
        kind=Season.Kind.TV,
        episode_count=3,
        episode_source=Season.EpisodeSource.TMDB,
    )
    for number in (3, 1, 2):
        Episode.objects.create(
            season=season,
            number=number,
            absolute_number=number,
            air_date=date(2027, 1, 8),
        )
    LibraryEntry.objects.create(user=alice, title=title, status='watching')
    month = cells(views.build_month(alice, date(2027, 1, 1), TODAY))
    assert [i.episode.number for i in month[date(2027, 1, 8)].items] == [1, 2, 3]


def test_today_is_marked_only_inside_its_month(alice):
    today = date(2026, 11, 1)
    october = cells(views.build_month(alice, date(2026, 10, 1), today))
    assert october[date(2026, 11, 1)].in_month is False
    assert october[date(2026, 11, 1)].is_today is False
    assert sum(d.is_today for d in october.values()) == 0
    november = cells(views.build_month(alice, date(2026, 11, 1), today))
    assert november[date(2026, 11, 1)].is_today is True
