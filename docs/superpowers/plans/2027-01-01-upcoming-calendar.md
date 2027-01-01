# Upcoming month calendar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Upcoming page shows a month calendar of the releases of the user's Watching titles, with the old list one toggle away.

**Architecture:** A new query returns every dated release of the Watching titles between two dates. `web/views/upcoming.py` groups them by day into a `Month` of `CalDay` objects and renders one markup (a list of days) that CSS draws as a 7-column grid on a desktop and as an agenda on a phone. Month links are plain links that HTMX upgrades to swap only the calendar region.

**Tech Stack:** Django 6.1, HTMX, Alpine (only for "+N more"), plain CSS in `sources/web/static/web/app.css`, pytest.

**Spec:** `docs/superpowers/specs/2027-01-01-upcoming-calendar-design.md`

## Global Constraints

- Python: single quotes, Google-style docstrings on public functions, type annotations, English text in code and comments.
- Every query on user data goes through `.for_user(user)` (the scoping test forbids unscoped `.objects` in `web/` and `tracking/`).
- New interface strings get Russian entries in `sources/locale/ru/LC_MESSAGES/django.po`.
- Default view is the calendar; the list is `?view=list`. The week starts on Monday. `month=YYYY-MM`, limited to 2000-2100; a missing or bad value means the current month.
- Only Watching titles; main seasons only (`season.is_extra=False`); past and watched releases are included.
- The page works without JavaScript: month and view links are plain links; without Alpine every release is visible.
- The calendar is read-only: no marking, no status change.

## Review Focus

- A release on the first or last day of a month, on 29 February, and on the grid days of a neighbouring month (they show as empty, greyed cells).
- The month navigation at the limits (Jan 2000 has no "previous", Dec 2100 has no "next") and bad `month` values (`2027-13`, `abc`, `2027-1`, `0000-01`).
- A title with several episodes in one month, and with several on the same day.
- Another user's library, a Planned or Dropped title and an extra-season episode never appear.
- Titles with hostile names (HTML in the name) are escaped in the cell.

---

### Task 1: The query of the releases in a date range

**Files:**
- Modify: `sources/tracking/queries.py` (next to `upcoming`)
- Test: `tests/test_tracking_queries.py`

**Interfaces:**
- Produces: `releases_between(user, start: date, end: date) -> list[UpcomingItem]`, inclusive on both ends, sorted by `(date, title.original_title, pk)`. Each item has `title`, `episode` (None for a movie) and `date`.

- [ ] **Step 1: Write the failing tests** (`tests/test_tracking_queries.py`), using `make_show` and `make_movie` from `tests/tracking_helpers.py` and the `alice`, `bob` fixtures:
  - `test_releases_between_returns_every_dated_episode_in_the_range`: a show dated `(-2, 5, 12)` from today returns the two episodes whose dates are inside `[today, today + 12]`, each with `.date == episode.air_date` and the episode set.
  - `test_releases_between_is_inclusive_on_both_ends`: episodes on `start` and on `end` are returned, the days before and after are not.
  - `test_releases_between_includes_past_and_watched_releases`: an episode the user watched (`watch(alice, episode)`) on a past day is returned.
  - `test_releases_between_returns_a_movie_on_its_release_date`: a Watching movie with `release_date` in range gives an item with `episode is None`; watched or not.
  - `test_releases_between_only_lists_watching_titles`: Planned, Dropped and Completed entries give nothing.
  - `test_releases_between_skips_extras_and_undated_episodes`: the extra episode from `make_show(extra=True)` and an episode with `air_date=None` are absent.
  - `test_releases_between_is_scoped_to_the_user`: `bob`'s Watching title is not returned for `alice`.
  - `test_releases_between_sorts_by_date_then_title`.
  - `test_releases_between_query_count_is_constant`: 1 title and 5 titles cost the same number of queries (use `CaptureQueriesContext` as `test_web_upcoming.py` does).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_tracking_queries.py -q -k releases_between`. Expected: FAIL (`AttributeError: ... releases_between`).
- [ ] **Step 3: Implement** `releases_between` in `sources/tracking/queries.py`: the ids of the Watching titles come from `LibraryEntry.objects.for_user(user).filter(status=WATCHING).values('title_id')`; episodes are `Episode.objects.filter(season__is_extra=False, season__title_id__in=ids, air_date__range=(start, end)).select_related('season__title')`; movies are `Title.objects.filter(kind=MOVIE, pk__in=ids, release_date__range=(start, end))`. Two queries in total, merged and sorted in Python.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: query the releases of the watched titles in a date range (#49)`.

### Task 2: The month model

**Files:**
- Modify: `sources/web/views/upcoming.py`
- Test: `tests/test_web_upcoming_calendar.py` (new)

**Interfaces:**
- Consumes: `queries.releases_between`.
- Produces (all in `web/views/upcoming.py`):
  - `MIN_YEAR = 2000`, `MAX_YEAR = 2100`
  - `parse_month(value: str, today: date) -> date`: the first day of the month in `YYYY-MM` (two-digit month, year in range), else the first day of today's month.
  - `grid_days(first: date) -> list[date]`: whole weeks, Monday first, from the Monday on or before `first` to the Sunday on or after the last day of the month (35 or 42 dates; 28 for a February that starts on a Monday).
  - `@dataclass(frozen=True) CalDay`: `date: date`, `in_month: bool`, `is_today: bool`, `is_past: bool`, `items: list[queries.UpcomingItem]` (empty for days outside the month).
  - `@dataclass(frozen=True) Month`: `first: date`, `days: list[CalDay]`, `previous: date | None`, `next: date | None` (first days of the neighbouring months, None at the limits).
  - `build_month(user, first: date, today: date) -> Month`.

- [ ] **Step 1: Write the failing tests** (`tests/test_web_upcoming_calendar.py`; pure functions need no database, `build_month` tests use `django_db`):
  - `parse_month`: `'2027-02'` gives `date(2027, 2, 1)`; `''`, `'abc'`, `'2027-13'`, `'2027-1'`, `'0000-01'`, `'1999-12'`, `'2101-01'` give today's month.
  - `grid_days`: January 2027 (starts on Friday) begins on Monday 28 Dec 2026 and ends on Sunday 31 Jan, 35 days; February 2027 (starts on Monday, 28 days) is exactly 28 days; February 2024 (leap, 29 days, starts on Thursday) has its 29th; a month that needs 6 weeks (May 2027 starts on Saturday) gives 42 days. Every list starts on a Monday and its length divides by 7.
  - `build_month` marks `in_month`, `is_today`, `is_past` correctly, and `previous`/`next` for January 2000 and December 2100 are `None`.
  - Placement: a release on 31 Jan and one on 1 Feb land on the right days of the respective months; a release on 29 Feb 2024 lands; the releases of 1 Feb 2027 do not appear in the January grid (their cell is out of month and empty).
  - Several episodes of one show on different days land on different days; two releases on one day are sorted by the title name in the user's language.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_web_upcoming_calendar.py -q`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** the functions above. `build_month` calls `releases_between(user, days[0], days[-1])`, keeps only the releases that fall in the month, prefetches the title and episode translations the way `upcoming()` in the same file already does, and sorts each day by `localized_title(title, language)[0]` (case-folded), ties by title pk.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: build the month of releases for the calendar (#49)`.

### Task 3: The view, the templates and the toggle

**Files:**
- Modify: `sources/web/views/upcoming.py` (the `upcoming` view), `sources/web/templates/web/upcoming.html`
- Create: `sources/web/templates/web/_upcoming_calendar.html` (the whole region, with the loop over the days).
- Modify: `tests/test_web_upcoming.py` (the existing tests read the list: `upcoming()` helper requests `/upcoming/?view=list`)
- Test: `tests/test_web_upcoming_calendar.py`

**Interfaces:**
- Consumes: `build_month`, `parse_month`, `_groups` (for the undated block: the items of the `tba` group).
- Produces: `GET /upcoming/` with `view` (`calendar` default | `list`) and `month`. The HTMX request (`HX-Request: true`, not a history restore) for the calendar view answers with only `_upcoming_calendar.html` plus an out-of-band `<p id="up-live" hx-swap-oob="innerHTML">` holding the month heading; the response is `Vary: HX-Request`.
- The region (`<section id="up-calendar">`) contains: the navigation (`<a>` for previous, next, today; each with `hx-get` of its own `href`, `hx-target="#up-calendar"`, `hx-swap="outerHTML"`, `hx-push-url="true"`, and an `aria-label` naming the month; the previous/next link is absent at the limits), `<h2 id="up-month">` with the month and year (`F Y` format in the active language), the weekday header (`aria-hidden="true"`), the day list `<ol class="mt-cal-grid">` with one `<li class="mt-cal-day">` per day (classes `is-out`, `is-today`, `is-past` as they apply) holding `<time datetime="YYYY-MM-DD">` and a `<ul>` of releases, and the undated block `<section aria-labelledby="up-tba">` (only when there are undated items).
- A release is `<li class="mt-cal-ev">` with a link to the title page, the poster thumb (`web/components/_poster.html`, `variant='thumb'`), the title name (`title_name`), and the episode code (`episode_code`) or "Movie premiere". Events beyond the third in a day get `mt-cal-extra`; when a day has more than three, it also holds `<button type="button" class="mt-cal-more">` with the text "+N more".
- The page has a persistent `<p id="up-live" class="mt-sr-only" role="status">` outside the region, and the toggle `List | Calendar` (two links; the current one has `aria-current="page"`).

- [ ] **Step 1: Write the failing tests** in `tests/test_web_upcoming_calendar.py` (use `client`, `portal_headers`, `alice`, `today` fixtures; set dates relative to the `today` fixture, 2026-10-19):
  - the default view is the calendar (`id="up-calendar"` present, no `mt-up-group`); `?view=list` shows the old list (`mt-up-group`); the toggle has two links and marks the current one.
  - `test_a_release_is_in_the_cell_of_its_day`: parse the HTML so that the `<time datetime="2026-10-22">` cell contains the title name and the code `S1E3`; the other cells of the show are empty.
  - a movie shows "Movie premiere" on its date; a title name with `<script>` is escaped.
  - `test_more_than_three_releases_get_a_more_button`: four titles on one day give three visible and one `mt-cal-extra`, and the button text `+1 more`; exactly three give no button.
  - `?month=2026-11` shows November with its heading; `?month=garbage` shows the current month; the previous and next links carry `month=2026-09` and `month=2026-11`; at `?month=2000-01` there is no previous link and at `?month=2100-12` no next link.
  - `test_the_undated_block_shows_in_both_views`: a Watching airing show with only undated episodes appears under "Date not announced" in the calendar and the list; with none, the block is absent.
  - `test_the_htmx_answer_is_only_the_calendar_region`: with `HTTP_HX_REQUEST='true'` the body has `id="up-calendar"` and `id="up-live"` with `hx-swap-oob`, and no `<html`; `Vary` contains `HX-Request`; without the header the full page is returned; a history restore request (`HX-History-Restore-Request: true`) returns the full page.
  - only Watching titles, no extras, and other users' titles never show (one test each); a past and a watched release show with `is-past`; today's cell has `is-today`.
  - `test_the_query_count_does_not_grow_with_the_releases` as in `test_web_upcoming.py`.
  - `test_the_day_cells_are_labelled`: every day has a `<time>` whose `datetime` is its ISO date, and the weekday header is `aria-hidden="true"`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_web_upcoming_calendar.py tests/test_web_upcoming.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the view branch (`view == 'list'` keeps the existing code path and template blocks unchanged), the region template and the page template (toggle, live region, the include). Use the same HTMX-request check as `web.views.library._is_fragment_request`.
- [ ] **Step 4: Run** the same command plus `tests/test_tracking_scoping.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: show Upcoming as a month calendar with a list toggle (#49)`.

### Task 4: Styling and "+N more"

**Files:**
- Modify: `sources/web/static/web/app.css`, `sources/web/templates/web/_upcoming_calendar.html`
- Test: `tests/test_web_upcoming_calendar.py` (markup hooks only; the look is checked in a browser)

**Interfaces:**
- Consumes: the classes of Task 3 (`mt-cal-grid`, `mt-cal-day`, `is-out`, `is-today`, `is-past`, `mt-cal-ev`, `mt-cal-extra`, `mt-cal-more`).

- [ ] **Step 1: Write the failing tests**: the region's day cells carry `x-data="{ open: false }"`, `x-init="$el.classList.add('is-js')"` and `:class="{ 'is-open': open }"`; the "+N more" button has `@click="open = true"`, `aria-expanded` bound to `open`, and an `aria-label` naming how many more releases there are; the CSS file has a rule for `.mt-cal-grid` with `grid-template-columns: repeat(7` inside a `min-width: 720px` block and a rule hiding `.mt-cal-extra` only for `.mt-cal-day.is-js:not(.is-open)` (read the CSS as `tests/test_web_library.py::desktop_rule` does).
- [ ] **Step 2: Run** the tests. Expected: FAIL.
- [ ] **Step 3: Implement** the CSS with the existing tokens: below 720px the list of days is the agenda (`.is-out` days and days without releases are hidden, the date heading shows the full date from the `<time>`, releases are rows with a thumb); from 720px the list is a 7-column grid with a minimum cell height that fits three releases, a weekday header row, cell borders, `is-out` greyed, `is-past` releases dimmed, `is-today` outlined; "+N more" is shown only on a desktop and only when `.is-js`; extras are hidden on a desktop only while `.is-js:not(.is-open)`. Focus outlines are visible on links and the button. Light and dark themes both work.
- [ ] **Step 4: Run** the tests. Then look at it in headless Chromium (a throwaway test dumps the page with static files rewritten to `file://`, as done for the library filters) at 1100px and 390px wide, in both themes, with a day of five releases and an empty month; and run the "+N more" click in a real browser with Alpine (Playwright in a scratch venv). Delete every throwaway file.
- [ ] **Step 5: Commit** `feat: style the Upcoming calendar and open a busy day in place (#49)`.

### Task 5: Strings, docs, whole-suite checks

**Files:**
- Modify: `sources/locale/ru/LC_MESSAGES/django.po`, `README.md`, the comment block of `sources/web/templates/web/upcoming.html`
- Test: `tests/test_web_upcoming_calendar.py`

- [ ] **Step 1: Write the failing test** `test_the_calendar_is_translated_to_russian` (as `test_upcoming_is_translated_to_russian` does): with the user's interface language set to Russian, the heading is `Январь 2027`-style (`F Y`), and the toggle, the month links' labels, "+N more" (`ещё N`) and the live region text are Russian.
- [ ] **Step 2: Run** it. Expected: FAIL.
- [ ] **Step 3: Add** the Russian entries (strings for "Calendar", "List", "Previous month", "Next month", "Today" if missing, "+%(count)s more", the labels), update the README sentence on the Upcoming screen and the page comment, and run `msgfmt --check` on the catalog.
- [ ] **Step 4: Run** the whole suite (`.venv/bin/python -m pytest -q -p no:cacheprovider`) and pre-commit; do mutation checks (ignore the `is_extra` filter, drop the Watching filter, drop the `.for_user`, make `parse_month` accept any year, swap the grid start to Sunday) and confirm each fails the suite. Expected: all pass; every mutation fails.
- [ ] **Step 5: Commit** `feat: translate the Upcoming calendar and document it (#49)`.
