# Streaming episode dates from TVmaze (issue #59)

## Intent

The owner wants to see a TV episode on the day it becomes available online, not
on the day a linear network broadcasts it. TMDB holds a plain `air_date`, and for
a show that streams first it can hold the later linear date. Example: "Dexter:
Resurrection" season 2 is stored as Sundays (2026-11-01 to 2027-01-03) while the
service releases it on Fridays (2026-10-30 to 2027-01-01). The Upcoming calendar
and the 09:00 episode notification both read `Episode.air_date`, so both are two
days late.

## Goals

- For a TV show, the stored episode date is the earliest date the episode is
  available online when a second source knows it.
- TMDB stays the base: the episode list, names and overviews never depend on the
  second source.
- A failing or unknown second source never fails a sync.
- The source of the dates is recorded per season.
- The new client cannot exceed the provider's request limit.

## Non-goals

- Anime (dates come from AniList) and movies.
- A manual per-title date override.
- Times of day or time zones: an episode still has only a date.
- Storing the TVmaze id on the title.
- A user-facing credits line in the UI (see Attribution).

## Approaches

Second source. TVmaze lists the example show as a web channel release, and its
season 2 dates are the streaming Fridays that Wikipedia and IMDb show. Simkl
returns the linear Sundays (it stores the linear schedule) and its API terms
require user login and sync, which the project already ruled out. TheTVDB needs a
paid per-user subscription or a commercial licence. Trakt builds on the same
upstream data. **Chosen by the owner: TVmaze.** Free tier: 20 calls per 10
seconds per IP, no key, CC BY-SA.

Rule for two dates. (A) earliest of the two when they differ by at most 14 days;
(B) TVmaze wins only for web-channel shows; (C) manual override. **Chosen by the
owner: A.** B needs extra network-versus-channel logic; C needs an interface and
hand work per show.

## Design

- `providers/tvmaze.py`: `TvmazeClient(http: ProviderHttp)` with
  `episode_dates(imdb_id) -> dict[tuple[int, int], date] | None`. It resolves the
  show through `GET /lookup/shows?imdb=` (the server redirects to the show, so the
  client follows redirects), then reads `GET /shows/{id}/episodes` and maps
  `(season, number)` to `airdate`. `airdate` is used, not `airstamp`, because the
  stamp carries a fixed placeholder hour. Episodes without an `airdate` are
  skipped. Unknown show (404) gives `None`.
- Rate limit: it goes through the shared `ProviderHttp`, which already spaces
  requests with a Redis slot shared by all processes, retries 429 and 5xx with
  `Retry-After`, caches responses and serves a stale copy on error. New setting
  `providers.tvmaze_min_interval`, default 0.8 s. The lookup endpoint redirects, so an uncached
  show costs three HTTP calls in two spaced requests: at most about 19 calls per
  10 s against a limit of 20. `get_tvmaze()` in `providers/clients.py`; `Clients` gets a
  `tvmaze` field that is always present, because there is no key.
- `catalog/sync/dates.py`: pure `merge_date(tmdb, tvmaze, stored)` and the window
  constant `WINDOW_DAYS = 14`. Per episode, with `tvmaze` the TVmaze date:
  - no TVmaze date: the TMDB date;
  - no TMDB date: the TVmaze date (my call: better than an empty date);
  - both, and `tvmaze < tmdb` and the gap is at most 14 days: the TVmaze date;
  - otherwise the TMDB date. A later TVmaze date or a gap beyond 14 days (likely
    a mismatched season layout) is ignored.
  - TVmaze is trusted for a season only when it numbers exactly the same episodes
    as TMDB (added after the review: the window cannot notice a numbering offset
    such as a double premiere counted twice on one side). Otherwise the whole
    season keeps its TMDB dates.
- `catalog/sync/tv.py`: after reading TMDB and before the transaction, when the
  show has an IMDb id, ask TVmaze inside `try`. `ProviderError` is logged as a
  warning and the sync goes on with TMDB dates. When TVmaze failed, a stored date
  that an earlier TVmaze pass set (the season's `date_source` is `tvmaze`) and
  that is earlier than TMDB's within the window is kept, so an outage does not
  push dates back to the linear ones. The season `start_date` is computed from the
  merged dates.
- `Season.date_source` (`tmdb` default, `tvmaze`) with a migration. A season is
  `tvmaze` when at least one of its dates came from TVmaze. It is separate from
  `episode_source`, which says where the episode list came from.
- Attribution: README names TVmaze next to TMDB and AniList and says which dates
  it supplies. TMDB and AniList have no credit in the UI today either; a shared
  credits line is a separate follow-up issue.

## Tests

`tests/test_tvmaze.py` (client: lookup and redirect, unknown show, unscheduled
episode, request interval setting); `tests/test_sync_dates.py` (the merge rule:
earlier within the window, later ignored, beyond the window ignored, missing
either date, stored date kept on failure); sync integration in the style of
`tests/test_sync_tmdb.py` (Sundays from TMDB and Fridays from TVmaze store the
Fridays and mark the season `tvmaze`; TVmaze down keeps TMDB; no IMDb id skips
the call; a show TVmaze does not know keeps TMDB).

## Left to the builder

Exact field names in the TVmaze JSON beyond `season`, `number`, `airdate`; the
log wording; the migration name.

## Rollout

Existing titles pick up the new dates at their next scheduled resync
(`next_sync_at`); no data migration. The live check is a resync of the example
show.
