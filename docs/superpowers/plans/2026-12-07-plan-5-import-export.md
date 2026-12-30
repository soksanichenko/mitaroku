# Import and export Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A user uploads a Yamtrack CSV and a background job turns it into library entries, scores, notes and watch events with a readable report; the same user can download a JSON backup and a Yamtrack CSV.

**Architecture:** A new app `imports` holds the pipeline: a parser turns the file into rows, rows become one `EntryPlan` per source id, a resolver maps each entry to a catalog `Title` (existing `get_or_create_title` + `sync_title`), and a writer merges the entries of one title and writes it in one transaction. A Huey task runs the pipeline in chunks that re-queue themselves, with its state in an `ImportJob` row. A new app `exports` writes the two download formats. The web layer adds a "Data" section to Settings with an Import page and an Export page.

**Tech Stack:** Django 6.1, PostgreSQL, Huey, HTMX, pytest. Standard-library `csv` and `json`.

**Spec:** `docs/superpowers/specs/2026-12-07-plan-5-import-export-design.md` (design), `docs/superpowers/specs/2026-10-09-mitaroku-requirements-design.md` section 8.

## Global Constraints

- Python style: single quotes, Google-style docstrings on public functions and classes, type annotations, `logging` with %-formatting, ruff clean (CI runs `pre-commit run --all-files`). Code, comments, commits and PR text are in English.
- Run everything from the repo root after `source .venv/bin/activate`; tests need the dev containers (`docker compose -f docker-compose.dev.yml up -d --wait`; Postgres 55432, Redis 56379). Never touch the dev database `mitaroku`.
- Every read or write of `LibraryEntry`, `WatchEvent`, `AddRequest`, `Notification`, `Delivery` and the new `ImportJob` goes through `for_user` (only `create`, `get_or_create`, `bulk_create` may skip it). `tests/test_tracking_scoping.py` must scan the new apps too.
- The shared catalog is written only by the existing `catalog.sync` functions; a title never comes from the file.
- Tests never reach the network; providers are the fakes in `tests/fakes.py` (`fake_clients` fixture holds TMDB movie 603, TMDB show 1396 with two seasons of three episodes, and anime franchise 70 -> 71). The user's real `yamtrack.csv` (repo root, untracked, personal) is never read by a test, never committed and never printed; tests build files with `tests/import_helpers.py`.
- New user-facing strings in English and Russian: add to the `.po` files by hand (additions only; existing `(msgid, msgstr)` pairs, obsolete `#~` included, stay intact).
- Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Yamtrack status words: `Completed`, `In progress`, `Planning`, `Dropped`, `Paused` map to `completed`, `watching`, `planned`, `dropped`, `watching`. Score `8.0` rounds to 8; empty is 0. A date without a time is 12:00 in the importing user's zone (`notifications.moments.user_zone`).

## Review Focus

- A file that is not a Yamtrack export (HTML, binary, wrong encoding, missing columns, a million rows) is refused at upload with a message and no job exists afterwards. Pinned in Tasks 2 and 7.
- Another user's job, report or export is not reachable by guessing the URL (404), and the uploaded bytes are gone from the database when the job ends, whatever the outcome. Pinned in Tasks 6 and 7.
- A worker that dies mid-job leaves a job that the cleanup closes as failed and clears; running the same file again adds no duplicate viewing. Pinned in Task 6.
- A note that starts with `=` leaves the export escaped and an export read back through the parser gives the same library. Pinned in Task 8.
- A title the provider cannot find, an unaired episode and a viewing in the future are reported and skipped, and the rest of the file still imports. Pinned in Tasks 4 and 5.

---

### Task 1: `ImportJob` model, limits and the scoping guard

**Files:**
- Create: `sources/imports/__init__.py`, `sources/imports/apps.py`, `sources/imports/models.py`, `sources/imports/limits.py`, `sources/imports/migrations/__init__.py` (+ generated `0001_initial.py`)
- Modify: `sources/mitaroku/settings.py` (add `'imports'` to `INSTALLED_APPS`), `tests/test_tracking_scoping.py`
- Test: `tests/test_import_models.py`

**Interfaces:**
- Produces:
  - `imports.limits`: `MAX_UPLOAD_BYTES = 20 * 1024 * 1024`, `MAX_ROWS = 50_000`, `MAX_JOBS_PER_DAY = 5`, `RETENTION = timedelta(days=7)`, `STALE_AFTER = timedelta(hours=2)`, `CHUNK_TITLES = 25`, `CHUNK_SECONDS = 60`, `MAX_CONSECUTIVE_FAILURES = 5`, `REPORT_LIST_CAP = 200`.
  - `imports.models.ImportJob` with fields: `user` (FK, `related_name='import_jobs'`), `format` (CharField 16, `Format.YAMTRACK`), `overwrite` (bool), `state` (`State` choices `queued`, `running`, `done`, `stopped`, `failed`, default `queued`), `phase` (`Phase` choices `resolve`, `write`, default `resolve`), `cursor` (PositiveInteger, 0), `total` (PositiveInteger, 0: number of entry plans), `resolved` (JSONField dict: `"provider:id"` -> title id or a reason string), `payload` (BinaryField, null: the uploaded bytes, cleared when the job ends), `counts` (JSONField dict), `report` (JSONField dict), `stop_reason` (CharField 24, blank), `created_at`, `started_at`, `finished_at` (null). `objects = UserScopedManager()` imported from `tracking.models`. `ImportJob.is_finished` property.

- [ ] **Step 1: Write the failing tests** in `tests/test_import_models.py`: `test_defaults` (a job created for `alice` is `queued`, phase `resolve`, cursor 0, payload kept, `is_finished` False), `test_for_user_scopes` (`ImportJob.objects.for_user(bob)` does not return alice's job), `test_finished_states` (`done`, `stopped`, `failed` are finished).
- [ ] **Step 2: Extend the scoping guard.** In `tests/test_tracking_scoping.py` add `ImportJob` to the `MANAGER` alternatives and `import_jobs` to `RELATED`, and make `scanned_files()` also glob `imports/**/*.py` and `exports/**/*.py`. Add a parametrized case that `ImportJob.objects.filter(x)` is flagged and `ImportJob.objects.create(...)` is not. Run `pytest tests/test_tracking_scoping.py -q`; expected: the new cases pass and the scan of the (still empty) new apps is clean.
- [ ] **Step 3: Run the new tests, see them fail** (`pytest tests/test_import_models.py -q` -> ImportError).
- [ ] **Step 4: Implement** the app, the constants and the model; `python sources/manage.py makemigrations imports`; add the app to `INSTALLED_APPS`.
- [ ] **Step 5: Run** `pytest tests/test_import_models.py tests/test_tracking_scoping.py -q`; expected: all pass. Then `pytest -q`; expected: the whole suite is green.
- [ ] **Step 6: Commit** `feat: add the ImportJob model for background imports`.

---

### Task 2: Rows and the Yamtrack parser

**Files:**
- Create: `sources/imports/records.py`, `sources/imports/yamtrack.py`, `tests/import_helpers.py`
- Test: `tests/test_import_yamtrack.py`

**Interfaces:**
- Produces (`imports.records`):
  - `Moment = date | datetime` (a `date` is a day without a time; a `datetime` is aware).
  - `@dataclass(frozen=True) class Row`: `line: int`, `media_type: str`, `source: str`, `media_id: str`, `title: str`, `season: int | None`, `episode: int | None`, `score: int`, `status: str` (a `LibraryEntry.Status` value or `''`), `note: str`, `progress: int`, `end: Moment | None`, `imported_at: datetime | None`, `bad_date: bool`.
  - `@dataclass(frozen=True) class Skipped`: `media_type: str`, `title: str`, `reason: str`.
  - `@dataclass class ParsedFile`: `rows: list[Row]`, `skipped: list[Skipped]`.
- Produces (`imports.yamtrack`): `class FormatError(ValueError)` with a short English message; `parse(data: bytes) -> ParsedFile`. Tracked kinds are `movie`, `tv`, `season`, `episode` and `anime`; any other `media_type` becomes a `Skipped` (reason `type`). Required columns: `media_id, source, media_type, title, season_number, episode_number, score, progress, status, end_date, notes, progressed_at`; others (`image`, `start_date`, `created_at`, anything extra) are ignored.
- Produces (`tests/import_helpers.py`): `COLUMNS` (the real export's column order: `media_id, source, media_type, title, image, season_number, episode_number, score, progress, status, start_date, end_date, notes, created_at, progressed_at`), `row(**overrides) -> dict` (all columns empty except `source='tmdb'`, overridden by keywords), `csv_bytes(*rows, columns=COLUMNS, bom=False) -> bytes` (every cell quoted, UTF-8).

- [ ] **Step 1: Write the failing tests** in `tests/test_import_yamtrack.py`:
  - `test_reads_columns_by_name`: columns in a different order (`status` before `progress`, an extra `foo` column) parse to the same rows as the real order.
  - `test_bom_and_quotes`: a file with a UTF-8 BOM and fully quoted cells parses; non-ASCII titles survive.
  - `test_scores_round_to_whole_numbers`: `'8.0'` -> 8, `'7.5'` -> 8, `''` -> 0, `'10.0'` -> 10.
  - `test_status_mapping`: the five Yamtrack words map as in Global Constraints; an empty status (episode rows) is `''`; an unknown word is `''`.
  - `test_dates`: `'2024-02-09'` -> `date(2024, 2, 9)`; `'2024-02-09T12:00:00Z'` and `'2026-06-29 09:20:00+00:00'` -> aware UTC datetimes; `'garbage'` -> `end is None` and `bad_date is True`.
  - `test_untracked_kinds_are_skipped`: `game`, `manga`, `comic`, `book`, `boardgame` and `animeseries` rows land in `skipped` with their titles and none in `rows`.
  - `test_missing_required_column_is_refused`: a file without `media_type` raises `FormatError`.
  - `test_not_a_csv`: `b'<html>'`-like bytes, binary bytes and invalid UTF-8 raise `FormatError`; an empty file raises `FormatError`.
  - `test_row_cap`: `MAX_ROWS + 1` data rows raise `FormatError` (patch `imports.limits.MAX_ROWS` to 3).
- [ ] **Step 2: Run, see them fail** (`pytest tests/test_import_yamtrack.py -q` -> ImportError).
- [ ] **Step 3: Implement `parse`** with `csv.DictReader` over the decoded text (`utf-8-sig`); validate the header before reading rows; `line` is the file line of the row (header is line 1). Date parsing: a 10-character `YYYY-MM-DD` is a `date`, anything else goes through `datetime.fromisoformat` (accepting a trailing `Z`) and must be aware, otherwise `bad_date`.
- [ ] **Step 4: Run** `pytest tests/test_import_yamtrack.py -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: parse Yamtrack CSV exports`.

---

### Task 3: Entry plans (what each source id contributes)

**Files:**
- Create: `sources/imports/entries.py`
- Test: `tests/test_import_entries.py`

**Interfaces:**
- Consumes: `Row`, `Moment`, `ParsedFile` from Task 2.
- Produces (`imports.entries`):
  - `class Key(NamedTuple)`: `provider: str` (`tmdb_movie`, `tmdb_tv`, `mal`, or `''` for a row with no usable id), `external_id: str`; `str(key)` is `'provider:id'`.
  - `@dataclass class EpisodeViewing`: `season: int`, `episode: int`, `when: Moment`.
  - `@dataclass class AnimePart`: `mal_id: str`, `progress: int`, `when: Moment | None` (one MAL entry: how many episodes were watched and when).
  - `@dataclass class SeasonMark`: `season: int`, `when: Moment` (a Completed season whose episodes have no rows in the file).
  - `@dataclass class EntryPlan`: `key: Key`, `kind: str` (`movie`, `tv`, `anime`), `name: str`, `status: str`, `score: int`, `note: str`, `movie_viewings: list[Moment]`, `episode_viewings: list[EpisodeViewing]`, `season_marks: list[SeasonMark]`, `anime_parts: list[AnimePart]`, `flags: set[str]` (subset of `import_dated`, `bad_date`, `note_cut`, `bad_episode_row`).
  - `build_entries(rows: list[Row]) -> list[EntryPlan]`: one plan per source id, in order of first appearance. `NOTE_LIMIT = tracking.services.MAX_NOTE_LENGTH`.

Rules (from the design, "Which rows are viewings" and "Reading a Yamtrack file"):
- `movie`: `source == 'tmdb'` -> key `tmdb_movie`. Every row with an `end` is a viewing at that moment. Status, score and note come from the rows of the group: status of the first row with a non-empty status (prefer a row without `end`, the entry row), the largest score, notes of the rows joined by a blank line without repeats. A Completed movie with no dated row gets one viewing at the first row's `imported_at` and the flag `import_dated`; no `imported_at` either -> no viewing, flag `bad_date`.
- `tv`: the `tv` row is the title-level record (status, score, note). `episode` rows (`season`, `episode` numbers required, else flag `bad_episode_row`) become `EpisodeViewing` at their `end`; an episode row without an `end` is ignored and flagged `bad_date`. A `season` row with status Completed and a `season` number, whose season has no episode rows, becomes a `SeasonMark` at its `end` (no `end` -> flag `bad_date`). A show with only `season` or `episode` rows and no `tv` row gets status `watching`.
- `anime` (source `mal`): key `mal`; one `AnimePart(media_id, progress, end or imported_at)` per row; status, score and note from the row.
- A row whose `source` is neither `tmdb` nor (for `anime`) `mal`, or whose `media_id` is empty or not digits, gets key `Key('', '')`-like with the title as `external_id`: `Key('', title)`; these are for the title fallback in Task 4.
- A note longer than `NOTE_LIMIT` is cut to the limit and flagged `note_cut`.

- [ ] **Step 1: Write the failing tests** in `tests/test_import_entries.py`, building rows with `import_helpers.row` through `yamtrack.parse(csv_bytes(...))`:
  - `test_movie_with_dated_row_and_entry_row`: an undated Completed `progress=1` row with score `9.0` and note `'great'`, plus a dated row (`end_date='2023-04-06T20:00:00Z'`, `progress=0`): one entry, one viewing at that moment, status `completed`, score 9, note `'great'`.
  - `test_movie_rewatch`: three dated rows make three viewings; two dated rows with the same moment make one.
  - `test_movie_without_any_date_uses_import_time`: one undated Completed row with `progressed_at` -> one viewing at `progressed_at` and flag `import_dated`.
  - `test_planned_movie_has_no_viewing`: status Planning, no `end`: no viewings, no flag.
  - `test_tv_episode_rows_and_title_record`: a `tv` row (`In progress`, score 8, note) with two `episode` rows: status `watching`, two `EpisodeViewing`s with the numbers and moments; season rows add nothing when episode rows exist for that season.
  - `test_completed_season_without_episode_rows_is_a_mark`: a Completed `season` row (season 2, `end_date` set) with no episode rows of season 2 -> one `SeasonMark(2, when)`.
  - `test_episode_row_without_numbers_is_flagged`: flag `bad_episode_row`, no viewing.
  - `test_anime_progress_and_date`: `anime_parts == [AnimePart('107', 13, <moment>)]`; `end_date` empty falls back to `progressed_at`.
  - `test_unusable_ids_get_a_title_key`: a row with an empty `media_id` and a row with `source='manual'` give `Key('', 'The Title')`.
  - `test_long_note_is_cut`: a 6,000-character note is cut to 5,000 and flagged.
  - `test_order_of_first_appearance`: entries come out in file order.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement `build_entries`** with the rules above.
- [ ] **Step 4: Run** `pytest tests/test_import_entries.py -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: turn Yamtrack rows into entry plans`.

---

### Task 4: The resolver (entry -> catalog title)

**Files:**
- Create: `sources/imports/resolve.py`
- Test: `tests/test_import_resolve.py`

**Interfaces:**
- Consumes: `EntryPlan`, `Key` from Task 3; from the project: `tracking.adding.placeholder_hit(provider, external_id)`, `catalog.sync.get_or_create_title`, `catalog.sync.sync_title`, `catalog.sync.common.Clients`, `providers.models.AnimeMapping`, `providers.http.ProviderError`, `providers.search.search`, `catalog.models.ExternalId`.
- Produces (`imports.resolve`):
  - `@dataclass(frozen=True) class Resolution`: `title_id: int | None`, `reason: str` (`''` when resolved; `unmatched`, `ambiguous`, `provider` otherwise), `created: bool = False` (this call created the catalog title).
  - `resolve(entry: EntryPlan, clients: Clients, language: str) -> Resolution`.
  - `class ProviderDown(Exception)` is not used here; a `ProviderError` from a provider call is caught and returned as reason `provider`, the runner counts consecutive ones (Task 6).

Behaviour:
- `tmdb_movie` / `tmdb_tv`: the provider id is used as is. Look up `ExternalId` first; a title that is already synced is returned without a network call. Otherwise `placeholder_hit(provider, id)` -> `get_or_create_title(hit, clients)` -> `sync_title(title, clients)`. A `ProviderError` on a title this call created removes the placeholder with `tracking.adding.discard_placeholder` and returns reason `provider`.
- `mal`: find `AnimeMapping.objects.filter(mal_id=id).order_by('anilist_id').first()`; none -> `unmatched`. Then the same path with provider `anilist` and the mapping's `anilist_id` (an `ExternalId` lookup, then `placeholder_hit('anilist', ...)`, `get_or_create_title`, `sync_title`).
- `Key('', name)` (no usable id): `search(name, language, tmdb=clients.tmdb, anilist=clients.anilist)`; keep hits whose `title` or `original_title` equals `name` ignoring case; exactly one -> resolve that hit as above; more than one -> `ambiguous`; none -> `unmatched`; a search that reports a failed provider and found nothing -> `provider`.
- Nothing here writes a library entry.

- [ ] **Step 1: Write the failing tests** (`fake_clients` fixture; `AnimeMapping` rows created in the test; time with `django_assert_num_queries` is not needed):
  - `test_movie_by_tmdb_id`: entry key `tmdb_movie:603` -> a synced movie title with `ExternalId` and `created` True; a second call for the same key makes no provider call (count the fake's calls).
  - `test_show_by_tmdb_id`: key `tmdb_tv:1396` -> a TV title with its seasons synced.
  - `test_anime_through_the_mal_bridge`: `AnimeMapping(anilist_id=71, mal_id=1071)`; key `mal:1071` -> the franchise title that also holds 70; resolving `mal:1070` (mapping for 70) returns the same `title_id`.
  - `test_mal_id_not_in_the_bridge_is_unmatched`.
  - `test_unknown_tmdb_id_is_a_provider_reason_and_leaves_no_placeholder`: an id the fake does not hold (the fake raises `ProviderError`) -> `Resolution(None, 'provider')` and `Title.objects.count()` unchanged.
  - `test_title_fallback_unique_hit`, `test_title_fallback_ambiguous`, `test_title_fallback_unmatched` using `monkeypatch` on `imports.resolve.search` returning `SearchResults` with one, two or no hits.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement `resolve`.**
- [ ] **Step 4: Run** `pytest tests/test_import_resolve.py -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: resolve import entries to catalog titles`.

---

### Task 5: Merge and write one title

**Files:**
- Create: `sources/imports/write.py`
- Test: `tests/test_import_write.py`

**Interfaces:**
- Consumes: `EntryPlan`, `EpisodeViewing`, `SeasonMark`, `Moment` (Tasks 2 and 3); `LibraryEntry`, `WatchEvent` (`tracking.models`); `tracking.queries.aired_episodes`, `main_episodes`; `notifications.moments.user_zone`; `Episode`, `Season`, `Title`; `AnimeMapping`.
- Produces (`imports.write`):
  - `merge(entries: list[EntryPlan]) -> EntryPlan`: the merged plan for entries that resolved to one title (a list of one returns that entry). Status: the common status when all entries agree; otherwise `watching` (this covers any `watching` among them). Score: the rounded mean (half up) of the non-zero scores, 0 when none. Note: non-empty notes joined by a blank line without repeats, cut at `NOTE_LIMIT` (flag `note_cut`). Viewings, marks, `anime_parts` and flags are concatenated.
  - `@dataclass class WriteResult`: `entry: str` (`added`, `kept`, `overwritten`), `viewings_added: int`, `viewings_existing: int`, `flags: dict[str, int]` of per-title facts for the report: `not_aired`, `future`, `episode_not_found`, `anime_season_not_found`, `incomplete` (Completed in the file with fewer viewings than aired main episodes).
  - `write_title(user: User, title: Title, plan: EntryPlan, *, overwrite: bool, now: datetime, today: date) -> WriteResult`: one `transaction.atomic()`.

Rules:
- Library entry: none yet -> create with the plan's status (empty status -> `watching`), score and note, result `added`. Exists and `overwrite` False -> unchanged, `kept`. Exists and `overwrite` True -> status replaced by a non-empty plan status, score replaced when the plan score is above 0, note replaced when non-empty; `overwritten`. Never goes through `tracking.services.set_status` or `_after_watching`.
- Movie viewings: each `Moment` converted to an aware UTC `datetime` (a `date` -> 12:00 in `user_zone(user.profile.timezone)`); a moment after `now` is skipped (`future`). One `WatchEvent(user, title, episode=None, watched_at)` each, skipping those that already exist, counted in `viewings_existing`.
- TV viewings: an `EpisodeViewing` finds its `Episode` of this title by `tmdb_season_number`/`tmdb_episode_number`, falling back to `season__number`/`number`; not found -> `episode_not_found`; not aired by `aired_episodes(..., today)` -> `not_aired`; future moment -> `future`. A `SeasonMark(season, when)` creates a viewing at `when` for every aired main episode of that TMDB season that has no viewing yet.
- Anime viewings: for each `AnimePart` the season is the one of this title with `anilist_id` equal to the `AnimeMapping.anilist_id` of that MAL id; none -> `anime_season_not_found`. Its aired episodes ordered by `number`, the first `progress` of them, each at `when`; a part with no `when` writes nothing and counts `bad_date`.
- `incomplete`: the merged status is `completed`, the title has main episodes, and the user's watched main episodes (after this write) are fewer than the aired ones.
- Existing viewings are never deleted or moved; the key of a viewing is `(episode_id or None, watched_at)` and the check reads the user's events of this title once (`WatchEvent.objects.for_user(user).filter(title=title)`), then `bulk_create(..., ignore_conflicts=True)`.

- [ ] **Step 1: Write the failing tests** (`alice`, `fake_clients`, the `synced_movie` and `synced_show` fixtures, `tracking_helpers.make_show`; build `EntryPlan`s by hand):
  - `test_merge_status_score_notes`: Completed + Planning -> `watching`; scores 8 and 9 -> 9 (8.5 rounds half up); two notes joined with a blank line; equal notes once; a 5,001-character join is cut and flagged.
  - `test_merge_all_same_status_keeps_it`: two Completed -> `completed`.
  - `test_new_entry_is_created_as_in_the_file`: status, score, note stored; no status automation (a Planned show with episode viewings stays `planned`).
  - `test_existing_entry_wins_without_overwrite`: an existing `dropped` entry with score 3 keeps both; the viewings are still added.
  - `test_overwrite_replaces_but_never_erases`: overwrite with plan score 0 and empty note leaves the existing score and note; with a score and a note replaces them; status is replaced.
  - `test_movie_viewings_date_only_uses_the_users_zone`: a profile in `Europe/Moscow`, `date(2024, 2, 9)` -> `2024-02-09 09:00 UTC`.
  - `test_second_write_adds_nothing`: writing the same plan twice gives `viewings_added == 0` and `viewings_existing == n` the second time and the same row counts.
  - `test_future_and_unaired_are_skipped`: a viewing next year and an episode with a future air date are not written and are counted.
  - `test_episode_lookup_by_tmdb_numbers`: an episode of the synced show found by `tmdb_season_number`/`tmdb_episode_number`; an unknown number counts `episode_not_found`.
  - `test_season_mark_marks_aired_episodes`: a mark on season 1 of `make_show()` creates viewings for its aired episodes only.
  - `test_anime_progress_marks_the_first_n_episodes`: progress 2 on a season of the franchise (episodes created by the test) marks episodes 1 and 2 at the given moment; a MAL id with no matching season counts `anime_season_not_found`.
  - `test_incomplete_flag`: Completed with one of three aired episodes watched counts `incomplete`.
  - `test_failure_rolls_back_the_title`: with `bulk_create` patched to raise, no entry remains for the title.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** `merge`, the moment conversion helper `to_moment(value, zone) -> datetime`, and `write_title`.
- [ ] **Step 4: Run** `pytest tests/test_import_write.py tests/test_import_entries.py -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: merge and write the entries of one title`.

---

### Task 6: The runner, the Huey tasks and the report

**Files:**
- Create: `sources/imports/runner.py`, `sources/imports/tasks.py`, `sources/imports/report.py`
- Modify: `sources/mitaroku/settings.py` only if Huey needs the module registered (follow how `tracking.adding` tasks are discovered; `imports/tasks.py` is auto-discovered by `huey.contrib.djhuey` if the app has a `tasks.py`)
- Test: `tests/test_import_runner.py`

**Interfaces:**
- Consumes: Tasks 1 to 5; `tracking.adding` for the pattern (`db_task`, owner lookup through the user, `transaction.on_commit`).
- Produces:
  - `imports.report`: `Report` helpers over `ImportJob.report`/`counts`: `add(job_report: dict, bucket: str, name: str, reason: str) -> None` (appends to `report['lists'][bucket]` capped at `REPORT_LIST_CAP`, counting the overflow in `report['more'][bucket]`), `bump(counts: dict, key: str, by: int = 1) -> None`. Buckets: `skipped_type`, `unmatched`, `ambiguous`, `failed`, `import_dated`, `anime_approximated`, `notes_cut`, `incomplete`, `unreadable_dates`, `unaired`. Counts keys: `rows`, `entries`, `titles_created`, `entries_added`, `entries_kept`, `entries_overwritten`, `viewings_added`, `viewings_existing`.
  - `imports.runner.start_import(user: User, data: bytes, *, overwrite: bool, fmt: str = 'yamtrack') -> ImportJob`: validates through `yamtrack.parse` (raising `yamtrack.FormatError`), checks `len(data) <= MAX_UPLOAD_BYTES` (`UploadTooLarge`), no job of the user is `queued` or `running` (`ImportBusy`), fewer than `MAX_JOBS_PER_DAY` jobs created in the last 24 hours (`ImportLimit`); creates the job with `payload`, `total` and the skipped rows already in the report; queues `run_import_task(job.pk)` in `transaction.on_commit`.
  - `imports.runner.run_chunk(job: ImportJob, now: datetime) -> None`: does one chunk of work (below).
  - `imports.tasks.run_import_task(job_id: int) -> str` (`@db_task()`): finds the job through its owner, runs `run_chunk`, re-queues itself while the job is `running`, returns `done`, `stopped`, `failed`, `more` or `skipped`. `imports.tasks.cleanup_imports()` (`@db_periodic_task(crontab(hour='4', minute='20'))`): closes `queued`/`running` jobs older than `STALE_AFTER` as `failed` (`stop_reason='stale'`) and clears their payload, deletes finished jobs older than `RETENTION`.
  - Errors: `UploadTooLarge`, `ImportBusy`, `ImportLimit` (all `Exception` subclasses in `imports.runner`).

Chunk behaviour:
- First chunk sets `state=running`, `started_at`. The entries are rebuilt from `payload` every chunk (`parse` then `build_entries`); the order is stable.
- Phase `resolve`: for entries `cursor ...` up to `CHUNK_TITLES` entries or `CHUNK_SECONDS` of wall time (`time.monotonic`), call `resolve` and store `job.resolved[str(entry.key)] = title_id` or the reason string; `unmatched`/`ambiguous`/`provider` reasons are added to the report. `MAX_CONSECUTIVE_FAILURES` consecutive `provider` results (the counter resets on any success) end the job as `stopped` with `stop_reason='provider'`, the work so far kept. Moving past the last entry switches to phase `write` with `cursor=0`.
- Phase `write`: group entries by resolved title id (entries whose key resolved to a reason are skipped); the group list is ordered by the first entry's position; for groups from `cursor` on, load the `Title`, `merge`, `write_title(...)`, add the counts and flags to the report; an exception in one title is logged with `logger.exception` (no personal data beyond the title id), added to `failed` and the loop goes on. Past the last group: `state=done`, `finished_at`, payload cleared.
- After every chunk the job is saved (`cursor`, `resolved`, `counts`, `report`); counts of `titles_created` come from `Resolution.created`.
- A crash in `run_chunk` marks the job `failed`, clears the payload and re-raises (like `add_title_task`).
- The payload is cleared whenever the job reaches `done`, `stopped` or `failed`.

- [ ] **Step 1: Write the failing tests** (`fake_clients`, `alice`, the Huey queue runs immediately in tests or the test calls `run_import_task.call_local(job.pk)`; check `config.huey_immediate` in `tests`' settings and use whichever the existing `tracking` tests use):
  - `test_import_runs_end_to_end`: a file with a movie (603, two dated rows plus an entry row), a show (1396 with a `tv` row and two episode rows), an anime (MAL 1071 mapped to AniList 71), a game and an `animeseries` row: after `start_import` and running the task the job is `done`, `payload` is `None`, the library has three entries with the file's statuses and scores, the viewing counts match, the report lists the two skipped rows by title, and `counts` match.
  - `test_second_run_changes_nothing`: running the same bytes again (a second job) leaves `LibraryEntry` and `WatchEvent` counts equal and reports `viewings_added == 0`.
  - `test_chunks_resume`: with `CHUNK_TITLES` patched to 1 the job takes several `run_chunk` calls, ends `done`, and the result equals the single-chunk run.
  - `test_provider_outage_stops_the_job`: with `failing_clients` and `MAX_CONSECUTIVE_FAILURES` 2, the job ends `stopped`, `stop_reason == 'provider'`, payload cleared, the entries already written stay.
  - `test_one_bad_title_does_not_stop_the_rest`: `write_title` patched to raise for one title: that title is in `failed`, the others are written.
  - `test_limits`: `ImportBusy` while a job is `queued`/`running`; `ImportLimit` after `MAX_JOBS_PER_DAY` jobs in 24 hours; `UploadTooLarge` for oversized bytes (patch the constant to 10); `FormatError` for a bad file creates no `ImportJob`.
  - `test_cleanup_closes_stale_jobs_and_expires_old_ones`: a `running` job older than `STALE_AFTER` becomes `failed` with a cleared payload; a `done` job older than `RETENTION` is deleted; a recent one stays.
  - `test_crash_marks_failed_and_clears_payload`.
  - `test_jobs_of_other_users_are_untouched`: bob's library is unchanged after alice's import.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** `report.py`, `runner.py` and `tasks.py`.
- [ ] **Step 4: Run** `pytest tests/test_import_runner.py tests/test_import_resolve.py -q`, then `pytest -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: run imports as chunked background jobs with a report`.

---

### Task 7: The Import page and the Settings "Data" section

**Files:**
- Create: `sources/web/views/data.py`, `sources/web/templates/web/import.html`, `sources/web/templates/web/_import_job.html`
- Modify: `sources/web/urls.py`, `sources/web/templates/web/settings.html` (replace the "data section comes with a later plan" note with a "Data" section linking to Import and Export), the locale `.po` files
- Test: `tests/test_web_import.py`

**Interfaces:**
- Consumes: `imports.runner.start_import` and its errors, `ImportJob`, `imports.yamtrack.FormatError`.
- Produces: URLs `settings/import/` (`import_page`, GET: the form and the user's jobs of the last 7 days, newest first, the newest job rendered with its report), `settings/import/start/` (`import_start`, POST multipart: field `file`, checkbox `overwrite`), `settings/import/<int:pk>/` (`import_job`, GET: the job fragment `_import_job.html`; HTMX polls it every 3 seconds while the job is `queued` or `running` and the fragment of a finished job carries no poll trigger). All login-protected; a job of another user is a 404 (`ImportJob.objects.for_user(request.user)`).
- `import_start` refuses without creating a job: no file or a name that does not end in `.csv` (message), `UploadTooLarge`, `ImportBusy`, `ImportLimit`, `FormatError` (the message of the exception, it is short English text; not translated, it names columns), each rendered back into the page with a 400 status. On success it redirects (post/redirect/get) to `import_page`.
- The job fragment shows: the state, progress as `cursor` of `total` for the phase, the counts, and for a finished job the report lists (titles escaped by the template engine), with a short sentence when a list was capped (`report['more']`).

- [ ] **Step 1: Write the failing tests** in `tests/test_web_import.py` (use the portal headers the other web tests use; patch `imports.runner.run_import_task` or the queue like the Telegram tests):
  - `test_requires_login`: anonymous GET and POST redirect to login or 403 as the other settings pages do.
  - `test_page_renders_form_and_history`.
  - `test_start_accepts_a_good_file`: POST a small valid CSV -> 302 to the page, one job in `queued`, the task queued once.
  - `test_start_rejects`: not `.csv`; empty; a non-Yamtrack CSV (missing column) -> 400 with a message and no `ImportJob`; a second start while one is queued -> 400; a file over the (patched) size cap -> 400.
  - `test_job_fragment_polls_only_while_running`: a `running` job's fragment has `hx-trigger="every 3s"`; a `done` job's does not and shows the report titles escaped (a title `<b>x</b>` appears escaped).
  - `test_other_users_job_is_404`.
  - `test_settings_page_links_to_import_and_export`.
  - `test_start_is_csrf_protected` using Django's test client with `enforce_csrf_checks=True`.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** the views, templates (reuse `settings.html` section classes `mt-set-section`, `mt-set-title`; HTMX polling pattern from `_telegram_block.html`), URLs, Russian and English strings.
- [ ] **Step 4: Run** `pytest tests/test_web_import.py tests/test_web_settings.py -q`, then `pytest -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: add the Import page to Settings`.

---

### Task 8: Export (JSON backup, Yamtrack CSV) and the Export page

**Files:**
- Create: `sources/exports/__init__.py`, `sources/exports/apps.py`, `sources/exports/csv_safe.py`, `sources/exports/backup.py`, `sources/exports/yamtrack.py`, `sources/web/templates/web/export.html`
- Modify: `sources/mitaroku/settings.py` (`'exports'` in `INSTALLED_APPS`), `sources/web/views/data.py`, `sources/web/urls.py`, the locale `.po` files
- Test: `tests/test_export.py`, `tests/test_web_export.py`

**Interfaces:**
- Consumes: the library read side (`LibraryEntry.objects.for_user`, `WatchEvent.objects.for_user`), `Title`, `ExternalId`, `Season`, `Episode`, `AnimeMapping`; `imports.yamtrack.parse` and `imports.entries.build_entries` in the round-trip test only.
- Produces:
  - `exports.csv_safe.escape(cell: str) -> str`: a cell whose first character is `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'`.
  - `exports.backup.build(user: User, now: datetime) -> dict` and `exports.backup.dumps(user, now) -> str` (JSON, UTF-8, `ensure_ascii=False`, indented): `{'format': 'mitaroku-backup', 'version': 1, 'exported_at': iso, 'entries': [...]}`; an entry is `{'kind', 'title', 'external_ids': {provider: id}, 'status', 'score', 'note', 'added_at', 'viewings': [{'at': iso, 'season': int|None, 'episode': int|None, 'anilist_id': int|None}]}` where `season`/`episode` are the TMDB numbers when known (else the catalog numbers) and `anilist_id` is the season's AniList id for anime.
  - `exports.yamtrack.COLUMNS` (the real order, same as `tests/import_helpers.COLUMNS`), `exports.yamtrack.rows(user: User) -> Iterator[list[str]]` (header first) and `exports.yamtrack.dumps(user) -> str`. Every cell passes `escape`; the writer quotes every cell (`csv.QUOTE_ALL`). Row pattern, in this order: anime, tv, season, episode, movie (the spec says anime, tv, season, episode; movies follow): movie -> an entry row (`source=tmdb`, TMDB id, `progress=1`, status, score as `'8.0'` or `''`, notes, `created_at`) and one dated row per viewing (`progress=0`, `end_date` ISO UTC, no status); tv -> a `tv` row (status, score, notes, `progress` = watched main episodes), a `season` row per TMDB season with viewings (`Completed` when every aired episode of it is watched, else `In progress`; `end_date` the last viewing) and an `episode` row per viewing (`season_number`, `episode_number`, `end_date`); anime -> one `anime` row per season with viewings that has a MAL id through `AnimeMapping` (`source=mal`, `media_id` the MAL id, `progress` = number of watched episodes of that season, `end_date` the last viewing, the entry's status, score, notes). Reverse status map: `completed`->`Completed`, `watching`->`In progress`, `planned`->`Planning`, `dropped`->`Dropped`.
  - `exports.LOSSES`: a dict `{'json': [...], 'yamtrack': [...]}` of the English sentences (translatable) the Export page shows per format: JSON loses nothing of the library but is not read by other trackers and holds no catalog data; Yamtrack CSV loses the franchise grouping of anime, per-episode dates of anime (only counts), seasons without a MAL id, and viewings of unaired or unlinked episodes.
- URLs: `settings/export/` (`export_page`, GET: two formats, each with its losses list and a download button), `settings/export/download/` (`export_download`, GET with `format=json|yamtrack`): `Content-Disposition: attachment; filename="mitaroku-backup-YYYY-MM-DD.json"` or `mitaroku-yamtrack-YYYY-MM-DD.csv`, `Cache-Control: no-store`, content type `application/json` or `text/csv; charset=utf-8`; the CSV streams with `StreamingHttpResponse`; an unknown format is a 400; login required.

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_export.py::test_escape_formula_cells`: `'=1+1'`, `'+1'`, `'-1'`, `'@x'` get a leading `'`; `'plain'` and `'a=b'` do not.
  - `test_backup_structure`: alice with a movie (two viewings), a show (episode viewings), an anime season (viewings) gives the documented keys and values; bob's library is absent.
  - `test_yamtrack_columns_and_quoting`: the header equals the real order; every cell is quoted; a note `'=cmd'` is exported as `"'=cmd"`.
  - `test_yamtrack_row_pattern`: a movie with two viewings gives one entry row (`progress=1`) and two dated rows (`progress=0`); a show gives `tv`, `season` and `episode` rows in that order; an anime season gives one `anime` row with `source=mal` and the progress count; an anime season with no MAL id is not exported.
  - `test_round_trip`: build a small library (movie with a rewatch, a show with a partly watched season and a note, an anime season), export the Yamtrack CSV, `parse` + `build_entries` it, and compare per entry: kind, status, score, note (the escaped apostrophe is the only allowed difference, assert on a note without a leading formula character) and the set of viewing moments / episode numbers / anime progress.
  - `tests/test_web_export.py`: `test_requires_login`; `test_page_lists_losses_for_both_formats`; `test_download_json_headers_and_body` (valid JSON, attachment filename, `no-store`); `test_download_yamtrack_streams_csv`; `test_unknown_format_is_400`; `test_download_only_contains_own_data` (bob's titles absent from alice's file).
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** the modules, views, template, URLs and strings. Queries must not grow with the number of viewings (prefetch seasons and episodes once; read the user's events in one query).
- [ ] **Step 4: Run** `pytest tests/test_export.py tests/test_web_export.py tests/test_tracking_scoping.py -q`, then `pytest -q`; expected: all pass.
- [ ] **Step 5: Commit** `feat: export the library as a JSON backup and a Yamtrack CSV`.

---

### Task 9: Documentation, spec amendments and the Russian strings

**Files:**
- Modify: `README.md`, `docs/superpowers/specs/2026-10-09-mitaroku-requirements-design.md` (sections 3, 8, 13), the locale `.po` files (a final pass for any string still untranslated)
- Test: `tests/test_language.py` or the existing locale checks if the project has a test that every new msgid has a Russian msgstr (follow what exists; add one assertion for the new import and export strings if there is such a test)

- [ ] **Step 1: README.** Add "Import and export": where the pages are (Settings > Data), the supported import format (Yamtrack CSV: movies, TV and anime; other kinds are skipped and listed), that the job needs the Huey worker (`run_huey`) and the provider keys, how long a report is kept (7 days), the limits (20 MB, 5 imports a day, one at a time), the dating rules in one paragraph (movie viewings use `end_date`, not `progressed_at`; anime episodes are approximated from `progress`), and the two export formats with what they lose.
- [ ] **Step 2: Spec.** Section 8: replace the Yamtrack column list by the verified one and add the findings (column order and quoting, `created_at`, `animeseries`, movie rows, dates); mark IMDb and Letterboxd as not built; section 13: close "Verify the exact export format of each supported service" for Yamtrack and keep it open for IMDb and Letterboxd; section 3: add `ImportJob`.
- [ ] **Step 3: Strings.** Check that every new `gettext` string has a Russian translation in the `.po` file and that `compilemessages` runs clean; run `pytest -q`.
- [ ] **Step 4: Commit** `docs: document import and export`.

---

## After the tasks

The controller (not a subagent) runs the live pass of design section 8 on a scratch database with the real TMDB and AniList: import the user's real `yamtrack.csv`, compare the counts with the design, run the same file again, spot-check a rewatched movie and an anime, then export both formats and read the Yamtrack CSV back. The TMDB token is read inside the process from `~/.tmdb-credentials.json` and is never printed or given to a subagent; the user's file is never printed. Only aggregate counts go into the ledger and the report to the user.
