"""Upcoming view: the next episode or premiere of every title the user follows."""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from catalog.models import EpisodeTranslation, TitleTranslation
from catalog.translations import FALLBACK_LANGUAGE, localized_title
from django.db.models import Prefetch, prefetch_related_objects
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import dateformat, timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.vary import vary_on_headers
from tracking import queries

# Days from today up to which a date belongs to "This week".
WEEK_DAYS = 7
# The calendar shows months from January of the first year to December of the last.
MIN_YEAR = 2000
MAX_YEAR = 2100
MONTH = re.compile(r'(\d{4})-(\d{2})')


@dataclass(frozen=True)
class Group:
    """A block of releases that share a distance from today.

    Attributes:
        key: Identifier used in the DOM (``today``, ``tomorrow``, ``week``,
            ``later`` or ``tba``).
        heading: The translated heading.
        date: The date the heading stands for (today and tomorrow), or None.
        note: A translated sub-line shown instead of a date, or ''.
        items: The releases, in the order of ``tracking.queries.upcoming``.
    """

    key: str
    heading: str
    date: date | None
    note: str
    items: list[queries.UpcomingItem]


def _bucket(item: queries.UpcomingItem, today: date) -> str:
    """Return the key of the group ``item`` belongs to."""
    if item.date is None:
        return 'tba'
    days = (item.date - today).days
    if days <= 0:
        return 'today'
    if days == 1:
        return 'tomorrow'
    return 'week' if days < WEEK_DAYS else 'later'


def _groups(items: list[queries.UpcomingItem], today: date) -> list[Group]:
    """Split the releases into groups, leaving out the empty ones."""
    blueprint = (
        ('today', _('Today'), today, ''),
        ('tomorrow', _('Tomorrow'), today + timedelta(days=1), ''),
        ('week', _('This week'), None, ''),
        ('later', _('Later'), None, ''),
        ('tba', _('Date not announced'), None, _('No date yet')),
    )
    buckets: dict[str, list[queries.UpcomingItem]] = {row[0]: [] for row in blueprint}
    for item in items:
        buckets[_bucket(item, today)].append(item)
    return [
        Group(key, heading, day, note, buckets[key])
        for key, heading, day, note in blueprint
        if buckets[key]
    ]


@dataclass(frozen=True)
class CalDay:
    """A day of the calendar grid.

    Attributes:
        date: The day.
        in_month: False for the days of a neighbouring month that fill the first
            and the last week; they never hold releases.
        is_today: Whether it is today.
        is_past: Whether it is before today.
        items: The releases of the day, sorted by the title name.
    """

    date: date
    in_month: bool
    is_today: bool
    is_past: bool
    items: list[queries.UpcomingItem]


@dataclass(frozen=True)
class Month:
    """A month of the calendar.

    Attributes:
        first: The first day of the month.
        days: The days of the grid, whole weeks from Monday to Sunday.
        previous: The first day of the month before, or None at the limit.
        next: The first day of the month after, or None at the limit.
    """

    first: date
    days: list[CalDay]
    previous: date | None
    next: date | None

    @property
    def has_releases(self) -> bool:
        """Whether any day of the month holds a release."""
        return any(day.items for day in self.days)


def parse_month(value: str, today: date) -> date:
    """Return the first day of the month named by ``value`` (``YYYY-MM``).

    Args:
        value: The ``month`` query parameter.
        today: The current date.

    Returns:
        The first day of that month; of the current month when ``value`` is not a
        month or lies outside ``MIN_YEAR`` to ``MAX_YEAR``.
    """
    found = MONTH.fullmatch(value)
    if found:
        year, month = int(found.group(1)), int(found.group(2))
        if MIN_YEAR <= year <= MAX_YEAR and 1 <= month <= 12:
            return date(year, month, 1)
    return today.replace(day=1)


def _shift(first: date, months: int) -> date | None:
    """Return the first day of the month ``months`` after ``first`` (None if out)."""
    index = first.year * 12 + first.month - 1 + months
    year, month = divmod(index, 12)
    if not MIN_YEAR <= year <= MAX_YEAR:
        return None
    return date(year, month + 1, 1)


def grid_days(first: date) -> list[date]:
    """Return the days of the grid of a month: whole weeks, Monday first.

    Args:
        first: The first day of the month.

    Returns:
        The dates from the Monday on or before ``first`` to the Sunday on or after
        the last day of the month.
    """
    following = _shift(first, 1) or date(MAX_YEAR + 1, 1, 1)
    last = following - timedelta(days=1)
    start = first - timedelta(days=first.weekday())
    end = last + timedelta(days=6 - last.weekday())
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


def _load_names(items: list[queries.UpcomingItem], language: str) -> None:
    """Load the name texts of the titles and episodes of ``items`` in two queries."""
    languages = [language, FALLBACK_LANGUAGE]
    prefetch_related_objects(
        [item.title for item in items],
        Prefetch(
            'translations',
            queryset=TitleTranslation.objects.filter(language__in=languages),
        ),
    )
    prefetch_related_objects(
        [item.episode for item in items if item.episode],
        Prefetch(
            'translations',
            queryset=EpisodeTranslation.objects.filter(language__in=languages),
        ),
    )


def build_month(user, first: date, today: date) -> Month:
    """Build the calendar of the month that starts on ``first``.

    Args:
        user: The owner of the library.
        first: The first day of the month.
        today: The current date.

    Returns:
        The month with the releases of the Watching titles on their days.
    """
    language = user.profile.metadata_language
    dates = grid_days(first)
    found = [
        item
        for item in queries.releases_between(user, dates[0], dates[-1])
        if item.date.month == first.month
    ]
    _load_names(found, language)
    by_day: dict[date, list[queries.UpcomingItem]] = {}
    for item in found:
        by_day.setdefault(item.date, []).append(item)
    days = []
    for day in dates:
        items = sorted(
            by_day.get(day, []),
            key=lambda i: (
                localized_title(i.title, language)[0].casefold(),
                i.title.pk,
                i.episode.season.number if i.episode else 0,
                i.episode.number if i.episode else 0,
            ),
        )
        days.append(
            CalDay(
                date=day,
                in_month=day.month == first.month,
                is_today=day == today and day.month == first.month,
                is_past=day < today,
                items=items,
            )
        )
    return Month(first, days, _shift(first, -1), _shift(first, 1))


def _weekdays() -> list[str]:
    """Return the abbreviated weekday names, Monday first, in the active language."""
    monday = date(2024, 1, 1)
    return [dateformat.format(monday + timedelta(days=n), 'D') for n in range(7)]


def _is_fragment_request(request: HttpRequest) -> bool:
    """Tell whether only the calendar region is wanted.

    HTMX restoring a page from history asks with ``HX-Request`` too but needs the
    whole page.
    """
    return request.headers.get('HX-Request') == 'true' and not request.headers.get(
        'HX-History-Restore-Request'
    )


@vary_on_headers('HX-Request', 'HX-History-Restore-Request')
def upcoming(request: HttpRequest) -> HttpResponse:
    """Render the releases of the Watching titles.

    ``view=calendar`` (the default) shows a month (``month=YYYY-MM``) as a
    calendar; ``view=list`` shows the next release of each title grouped by how far
    away it is. HTMX asks for the calendar region alone when it changes the month.

    Args:
        request: The request, with optional ``view`` and ``month`` parameters.

    Returns:
        The page, or the calendar region for a month change.
    """
    today = timezone.localdate()
    items = queries.upcoming(request.user, today=today)
    # The names are looked up by the template tags.
    language = request.user.profile.metadata_language
    _load_names(items, language)
    groups = _groups(items, today)
    if request.GET.get('view') == 'list':
        return render(
            request,
            'web/upcoming.html',
            {'view': 'list', 'groups': groups, 'today': today},
        )
    month = build_month(
        request.user, parse_month(request.GET.get('month', ''), today), today
    )
    context = {
        'view': 'calendar',
        'month': month,
        'weekdays': _weekdays(),
        'undated': next((g.items for g in groups if g.key == 'tba'), []),
        'today': today,
    }
    if _is_fragment_request(request):
        return render(request, 'web/_upcoming_calendar_answer.html', context)
    return render(request, 'web/upcoming.html', context)
