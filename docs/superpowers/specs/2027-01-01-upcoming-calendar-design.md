# Upcoming as a month calendar

Issue: #49. Reference: the release calendar of SteamDB (steamdb.info/calendar).

## 1. Intent

The Upcoming page lists the next release of each followed title, grouped by distance
(today, tomorrow, this week, later). The owner wants a month calendar instead, to
**just see** what comes out and when, at a glance. It is a reading view: nothing is
planned, marked or edited in it.

## 2. Goals, non-goals, anti-goals

Goals:

- A month grid (desktop) that turns into a day-by-day agenda (phone), with month
  navigation, a "today" highlight and the existing list one toggle away.
- Every dated release of the user's Watching titles in the month shows on its day: a
  series shows each of its episodes (several on different days), a movie its premiere.
- Releases without a date stay in their own block under the calendar.

Non-goals:

- No marking as watched, no status change, no day detail page, no export to a calendar
  file, no Planned titles (only Watching, as the list does today).
- No per-user setting for the first weekday or the default view.
- No time of day: an episode has a date only.

Anti-goals:

- A day with many releases must not break or stretch the grid unreasonably.
- The page must stay usable without JavaScript (the month links are plain links).

## 3. Constraints and facts found

- `tracking.queries.upcoming` gives one item per title (its next unwatched episode), so
  it cannot feed a calendar. A new query is needed; the undated block can keep using the
  existing one.
- `Episode.air_date` is a plain date. Anime times are already turned into a JST date
  when they are stored. A date cannot be shifted into the user's timezone, so a release
  sits on the day it is stored under. The acceptance line "in the user's timezone" of the
  issue therefore reads: the day as stored. When #59 moves the dates to the streaming
  release, the calendar follows without a change.
- The page is server-rendered with HTMX and Alpine; supported locales are `en` and `ru`.
- The scoping test forbids unscoped `.objects` in `web/` and `tracking/`.

## 4. Approaches

- **A. One page, one markup, layout by CSS (chosen).** The server renders
  `/upcoming/?view=calendar&month=YYYY-MM`; HTMX swaps the calendar region and updates
  the address. The markup is a list of days; CSS draws it as a 7-column grid on a
  desktop and as an agenda (days without releases hidden) on a phone. One template and
  one set of tests; the same reading order and keyboard path in both layouts.
- **B. Two markups, a grid and an agenda.** Each is simpler, but there are two templates
  and both sit in the DOM with one hidden by CSS. Rejected for the duplication.
- **C. Client-side rendering from JSON.** Does not fit the stack: everything else is
  rendered by the server and works without scripts. Rejected.

## 5. The design

**URL and views.** `view=calendar|list`, `month=YYYY-MM`. Without `view` the page shows
the calendar (my call: the owner wants the calendar; the list stays at `?view=list`
and behind the toggle "List / Calendar"). A missing or bad `month`, or one outside
2000-2100, means the current month; the navigation never leaves that range.

**Data.** A new query in `tracking/queries.py` returns the releases of the Watching
titles between two dates: the dated episodes of the main seasons (extras excluded) and the
release date of movies. Past and watched releases are included (it is a view of the
month, not of what is left to watch). The view groups them by day and sorts each day
by title name. The undated block is the existing query's items without a date, shown
under the calendar in both views.

**The grid.** The weeks of the month, Monday first in both locales (my call: one rule,
no setting). Days of the neighbouring months fill the first and last week, greyed and
empty. Each day holds a `<time datetime>` with its full date and up to three releases:
the poster thumb, the title, and the code (`S1E4`) or "Movie premiere". Further releases
sit behind a "+N more" button that opens them in place; without JavaScript, and on a
phone, all releases are visible. Today has an outline; days before today are dimmed.
A release links to its title page.

**The phone.** The same list of days; only days with releases show, each headed by
its date ("Fri, Jan 8"), with the releases as rows.

**Navigation.** "Previous", "Next" and "Today" are links that work without scripts; HTMX
swaps the calendar region and pushes the address. The heading names the month; the
weekday headers are decoration, because each day carries its own full date for
screen readers. After a swap the new month is announced in a polite live region.
The toggle List / Calendar is a pair of links too.

**Strings.** New interface strings get Russian translations (plural forms where they
count).

## 6. Tests

- Placement: a release lands on its day; several episodes of one title land on several
  days; two releases on one day are sorted by title name.
- Month boundaries: the last and the first day of a month, a leap-year February, the
  December to January step, and the range limits; bad `month` values fall back.
- Scope: only Watching titles; no extras; a watched and a past release still show; a
  movie premiere shows; another user's library never shows.
- The undated block in both views; "+N more" past three releases; the toggle and the
  default view; the HTMX answer is only the calendar region and keeps the address.
- Markup for assistive technology: one `<time>` per day, the live region, and
  the links' labels.

## 7. Left to the builder

Colours and exact spacing follow the existing tokens in `app.css`; the grid gets a
minimum cell height so a day with three releases fits; how "+N more" keeps the cell
readable (a larger row height for that week is fine).
