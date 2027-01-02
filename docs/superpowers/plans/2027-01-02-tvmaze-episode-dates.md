# Streaming episode dates from TVmaze Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** For a TV show, store the earliest date an episode is available online by merging the TMDB date with the TVmaze date, without ever failing a sync.

**Architecture:** A new `TvmazeClient` goes through the existing `ProviderHttp` (Redis request interval, 429 retries, cache, stale-on-error). Two pure functions in `catalog/sync/dates.py` decide which date wins. `sync_tv` asks TVmaze by IMDb id before its transaction, merges per episode, and records the source on a new `Season.date_source` field. TMDB stays the base for the episode list.

**Tech Stack:** Django 6.1, httpx, Redis, pytest.

**Spec:** `docs/superpowers/specs/2027-01-02-tvmaze-episode-dates-design.md`

## Global Constraints

- Single quotes for strings, type annotations everywhere, Google-style docstrings on public functions, classes and methods, comments explain why.
- Run tests with `.venv/bin/python -m pytest -q -p no:cacheprovider`. Never touch the dev database `mitaroku`; tests use their own `test_` database.
- Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Do not push; the controller asks the owner first.
- `TVMAZE` limit: 20 calls per 10 seconds per IP, no key. `providers.tvmaze_min_interval` defaults to `0.6`.
- Rule for two dates: the earlier of TMDB and TVmaze when they differ by at most `WINDOW_DAYS = 14`; a later TVmaze date or a larger gap is ignored; a missing TMDB date takes the TVmaze date.
- Anime (AniList) and movies are not touched.
- Every YAML change keeps the file's existing `...` ending; the scoping test `tests/test_tracking_scoping.py` covers only `tracking/`, `web/`, `imports/`, `exports/`.

## Review Focus

- A TVmaze episode with `number: null` (a special) or an empty or missing `airdate` must be skipped, not crash the client or the sync.
- A show whose TVmaze seasons are laid out differently from TMDB (dates far apart) must keep the TMDB dates.
- A TVmaze outage during a resync must not push dates back from the streaming date to the linear one.
- A show with no IMDb id, or one TVmaze does not know, syncs exactly as before.
- A resync with healthy sources must not create duplicate rows or flip `date_source` back and forth.

---

### Task 1: TVmaze client, setting and factory

**Files:**
- Create: `sources/providers/tvmaze.py`, `tests/test_tvmaze.py`
- Modify: `sources/mitaroku/config.py` (ProvidersConfig), `sources/providers/clients.py`, `sources/catalog/sync/common.py` (`Clients`, `default_clients`), `config.example.yaml`, `tests/test_config.py`, `tests/fakes.py`

**Interfaces:**
- Consumes: `providers.http.ProviderHttp.get_json(url, *, params=None, ttl=None) -> object | None` (None on HTTP 404; raises `ProviderError`).
- Produces:
  - `providers.tvmaze.TvmazeClient(http: ProviderHttp)` with `episode_dates(imdb_id: str) -> dict[tuple[int, int], date] | None`: maps `(season, number)` to the `airdate`; `None` when TVmaze does not know the show.
  - `providers.clients.get_tvmaze() -> TvmazeClient`.
  - `ProvidersConfig.tvmaze_min_interval: float = 0.6`.
  - `Clients.tvmaze: TvmazeClient | None = None` as the third dataclass field (existing positional `Clients(tmdb, anilist)` calls keep working); `default_clients()` sets it with `get_tvmaze()`.
  - `tests/fakes.py: FakeTvmaze(dates=None, error=None)` with `calls: list[str]` and `episode_dates(imdb_id)` returning `dates.get(imdb_id)` or raising `error`.

- [ ] **Step 1: Write the failing tests** in `tests/test_tvmaze.py`, using the `provider_http` fixture (`provider_http(handler, name='tvmaze')`). The handler answers `/lookup/shows` with `{'id': 78665}` and `/shows/78665/episodes` with a list.
  - `test_episode_dates_map_season_and_number_to_the_air_date`: episodes `(2, 1, '2026-10-30')` and `(2, 2, '2026-11-06')` give `{(2, 1): date(2026, 10, 30), (2, 2): date(2026, 11, 6)}`.
  - `test_the_lookup_is_by_imdb_id`: the lookup request carries `imdb=tt33043892`.
  - `test_an_unknown_show_gives_none_and_no_episode_request`: lookup answers 404; result is `None`; the episodes path was never requested.
  - `test_specials_and_unscheduled_episodes_are_skipped`: items with `number: None`, `airdate: ''`, `airdate: None` and a missing `airdate` are left out; a valid one stays.
  - `test_a_server_error_raises_provider_error`: every request answers 503; `pytest.raises(ProviderError)`.
  - `test_get_tvmaze_follows_redirects`: `get_tvmaze()` returns a `TvmazeClient` whose underlying `httpx.Client` has `follow_redirects` true (the lookup endpoint answers with a redirect to the show; inspect `client._http._client.follow_redirects` and say so in a comment).
  In `tests/test_config.py` add `test_tvmaze_interval_default_keeps_under_the_free_limit`: `Settings().providers.tvmaze_min_interval == 0.6`.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_tvmaze.py tests/test_config.py -q -p no:cacheprovider`
Expected: FAIL (import error for `providers.tvmaze`, missing setting).

- [ ] **Step 3: Implement** `TvmazeClient` in `sources/providers/tvmaze.py` (`BASE = 'https://api.tvmaze.com'`): call `get_json(f'{BASE}/lookup/shows', params={'imdb': imdb_id})`, return `None` on `None`, then `get_json(f'{BASE}/shows/{id}/episodes')`; parse `airdate` with `date.fromisoformat` inside `try`, skip on `ValueError`/`TypeError`, skip items whose `number` is `None`. Add `tvmaze_min_interval: float = 0.6` with a docstring line to `ProvidersConfig`, a commented line to `config.example.yaml` (`tvmaze_min_interval: 0.6  # seconds between TVmaze requests (its free limit is 20 per 10 seconds)`), `get_tvmaze()` in `clients.py` (an `httpx.Client` with `follow_redirects=True`, `TIMEOUT`, the shared `User-Agent`, `ProviderHttp('tvmaze', ..., min_interval=config.tvmaze_min_interval)`), the `tvmaze` field on `Clients`, and `tvmaze=get_tvmaze()` in `default_clients()`. Add `FakeTvmaze` to `tests/fakes.py`.

- [ ] **Step 4: Run them to see them pass, then the whole suite**

Run: `.venv/bin/python -m pytest tests/test_tvmaze.py tests/test_config.py -q -p no:cacheprovider` then `.venv/bin/python -m pytest -q -p no:cacheprovider`
Expected: PASS; full suite green.

- [ ] **Step 5: Commit**

```bash
git add sources/providers/tvmaze.py sources/providers/clients.py sources/mitaroku/config.py sources/catalog/sync/common.py config.example.yaml tests/test_tvmaze.py tests/test_config.py tests/fakes.py
git commit -m "feat: add a rate-limited TVmaze client (#59)" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

### Task 2: The merge rule

**Files:**
- Create: `sources/catalog/sync/dates.py`, `tests/test_sync_dates.py`

**Interfaces:**
- Produces (pure functions, `from datetime import date`):
  - `WINDOW_DAYS = 14`
  - `merge_date(tmdb: date | None, tvmaze: date | None) -> tuple[date | None, bool]`: the date to store and whether it came from TVmaze.
  - `keep_earlier(tmdb: date | None, stored: date | None) -> tuple[date | None, bool]`: used when TVmaze failed; the second value is true when the stored date was kept.

- [ ] **Step 1: Write the failing tests** in `tests/test_sync_dates.py` (plain functions, no database):
  - `merge_date(date(2026, 11, 1), date(2026, 10, 30)) == (date(2026, 10, 30), True)`.
  - TVmaze later: `merge_date(date(2026, 10, 30), date(2026, 11, 1)) == (date(2026, 10, 30), False)`.
  - Equal dates: `(tmdb, False)`.
  - Gap of exactly 14 days earlier takes TVmaze; 15 days earlier keeps TMDB (`False`).
  - TMDB missing: `merge_date(None, d) == (d, True)`; TVmaze missing: `merge_date(d, None) == (d, False)`; both missing: `(None, False)`.
  - `keep_earlier(date(2026, 11, 1), date(2026, 10, 30)) == (date(2026, 10, 30), True)`; stored later, stored `None`, or stored more than 14 days earlier give `(tmdb, False)`; `keep_earlier(None, d) == (d, True)`.

- [ ] **Step 2: Run to see it fail**

Run: `.venv/bin/python -m pytest tests/test_sync_dates.py -q -p no:cacheprovider`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement** both functions in `sources/catalog/sync/dates.py` with docstrings that state the rule and why the window exists (a larger gap points to a different season layout, not to a streaming release).

- [ ] **Step 4: Run to see it pass**

Run: `.venv/bin/python -m pytest tests/test_sync_dates.py -q -p no:cacheprovider`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add sources/catalog/sync/dates.py tests/test_sync_dates.py
git commit -m "feat: add the rule that picks between TMDB and TVmaze dates (#59)" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

### Task 3: Sync integration, season source and docs

**Files:**
- Modify: `sources/catalog/models.py` (`Season`), `sources/catalog/sync/tv.py`, `README.md`
- Create: `sources/catalog/migrations/0005_season_date_source.py` (generated), `tests/test_sync_tv_dates.py`

**Interfaces:**
- Consumes: `Clients.tvmaze` and `TvmazeClient.episode_dates` (Task 1), `merge_date` and `keep_earlier` (Task 2), `tests/fakes.py: FakeTvmaze, FakeTmdb, tmdb_show, tmdb_season`.
- Produces: `Season.DateSource` (`TMDB = 'tmdb'`, `TVMAZE = 'tvmaze'`) and `Season.date_source = CharField(max_length=8, choices=DateSource, default=DateSource.TMDB)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_sync_tv_dates.py` (`pytestmark = pytest.mark.django_db`, same `tv_title`, `NOW` and `Clients(tmdb=..., anilist=FakeAniList(), tvmaze=...)` style as `tests/test_sync_tmdb.py`; the show has `imdb_id='tt1'`):
  - `test_streaming_dates_replace_the_later_linear_ones`: season 2 of three weekly TMDB episodes starting Sunday 2026-11-01; TVmaze gives the Fridays two days earlier. Stored dates are the Fridays, `Season.date_source == 'tvmaze'`, `start_date` is the first Friday; a season 1 absent from TVmaze stays `'tmdb'`.
  - `test_a_tvmaze_outage_on_the_first_sync_keeps_the_tmdb_dates`: `FakeTvmaze(error=ProviderError('down'))`; the sync completes, dates are TMDB's, `date_source == 'tmdb'`.
  - `test_a_tvmaze_outage_on_a_resync_does_not_bring_back_the_linear_dates`: healthy sync first, then the same show with `error`; dates are still the Fridays and `date_source` is still `'tvmaze'`.
  - `test_a_show_without_an_imdb_id_never_asks_tvmaze`: `imdb_id=''`; `FakeTvmaze.calls == []`.
  - `test_a_show_tvmaze_does_not_know_keeps_the_tmdb_dates`: `dates={}` (lookup gives `None`).
  - `test_a_gap_beyond_the_window_keeps_the_tmdb_dates`: TVmaze 30 days earlier; TMDB dates stay and `date_source == 'tmdb'`.
  - `test_a_healthy_resync_is_idempotent`: two syncs give the same dates, the same episode count, `date_source == 'tvmaze'`.

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/python -m pytest tests/test_sync_tv_dates.py -q -p no:cacheprovider`
Expected: FAIL (no `date_source`, TVmaze not used).

- [ ] **Step 3: Add `Season.DateSource` and `date_source`** to `Season` (extend its docstring: where the dates came from, separate from `episode_source`), then generate the migration: `.venv/bin/python sources/manage.py makemigrations catalog -n season_date_source`.

- [ ] **Step 4: Change `sync_tv` in `sources/catalog/sync/tv.py`.** Before the transaction, when `clients.tvmaze` is set and `show.imdb_id` is non-empty, call `episode_dates(show.imdb_id)` inside `try`; on `ProviderError` log a warning naming the title and remember `failed = True`. Per season, for each TMDB episode compute the stored date: with TVmaze data use `merge_date(episode.air_date, dates.get((episode.season_number, episode.number)))`; when `failed` and the existing season row has `date_source == 'tvmaze'`, use `keep_earlier(episode.air_date, stored.get(episode.number))` with `stored` read from the season's current episodes; otherwise the TMDB date. The season's `start_date` is the minimum of the resulting dates, `date_source` is `tvmaze` when any episode took its date from TVmaze or kept a TVmaze one, else `tmdb`. `EpisodeRow.air_date` gets the resulting date. Do not change `write_episodes`.

- [ ] **Step 5: Document.** In `README.md`, extend the provider paragraph (near "Titles come from TMDB ...") to say that TV episode dates are cross-checked with TVmaze, which supplies the earlier streaming date when it differs by up to two weeks, that no key is needed, and credit TVmaze (`https://www.tvmaze.com`, data under CC BY-SA). Mention the `providers.tvmaze_min_interval` setting next to the other intervals if the README lists them; otherwise leave it to `config.example.yaml`.

- [ ] **Step 6: Run the new tests, then the whole suite, then pre-commit**

Run: `.venv/bin/python -m pytest tests/test_sync_tv_dates.py -q -p no:cacheprovider`, then `.venv/bin/python -m pytest -q -p no:cacheprovider`, then `.venv/bin/pre-commit run --all-files`
Expected: PASS; full suite green; pre-commit clean.

- [ ] **Step 7: Commit**

```bash
git add sources/catalog/models.py sources/catalog/migrations/0005_season_date_source.py sources/catalog/sync/tv.py README.md tests/test_sync_tv_dates.py
git commit -m "feat: prefer the streaming date from TVmaze when syncing TV seasons (#59)" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```
