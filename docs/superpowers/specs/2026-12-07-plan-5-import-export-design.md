# Plan 5: import and export (design)

Part of the mitaroku requirements spec, section 8 (Import and export). Plans 0 to 4c built
the catalog, tracking, the screens and the notification channels; this document covers
plan 5: bringing a library in from Yamtrack and taking it out again.

## 1. Intent

The owner of the service is moving their own library from Yamtrack to mitaroku, and
anyone else running an instance will want the same from the same place. A Yamtrack CSV
export is uploaded in Settings > Import; a background job turns it into library entries,
scores, notes and watch events, and a report says what was imported and what was not. The
reverse path (a JSON backup and a Yamtrack CSV) lets a user leave with their data.

Success: the real Yamtrack export of the first user (about 6,200 rows: 1,700 movie rows,
3,700 episode rows, 240 season rows, 90 shows, 40 anime and about 440 rows of kinds mitaroku
does not track) is imported in one run without manual work, every title that the providers
can resolve is in the library with its status, score, note and viewings, the rest is listed
by name with the reason, and running the same file again changes nothing.

## 2. Goals, non-goals, anti-goals

Goals:

- A format-independent import pipeline: upload, Huey job, parser, normalised records,
  match, write, report. A further format is one more parser and nothing else.
- One parser now: Yamtrack CSV.
- Export as a JSON backup and as a Yamtrack CSV, each with a dialog that says what the
  format loses.
- A report the user can read after the job: counts, and lists of titles that were
  ambiguous, unmatched, skipped or failed, each with the reason.
- Safe to repeat: the same file imported twice leaves the library as it was.

Non-goals (later, or never): the IMDb and Letterboxd parsers (the spec lists them for the
first version; they are deferred by agreement with the user and drop into the pipeline
without changing it), restoring a JSON backup through the import screen, imports from MAL,
Trakt, AniList, Simkl and Kitsu (excluded by the spec), tracking games, manga, books, comics
and board games, merging two accounts, scheduled or recurring imports.

Anti-goals: an import that adds to the shared catalog anything a provider did not return
(titles come from the providers only, never from the file); one bad row or one failing
provider call that stops the whole import; a second run that duplicates viewings; the
uploaded file kept after processing; spreadsheet formulas in an exported cell; a user
reading or changing another user's library or report.

## 3. Approaches

How titles get into the catalog during an import is the fragile part. Chosen by the user:
a **separate background import job (B)**.

- A. Send every row through the existing add flow (`AddRequest`). Nothing new to write, but
  the limit of 5 pending requests per user rejects an import of a thousand titles, and
  lifting it opens the same hole to anyone who wants to flood the providers. Rejected.
- B. A separate job: the parser yields normalised records; the job resolves each title once
  through the existing catalog functions (`get_or_create_title`, `sync_title`) under the
  providers' own limiter, and writes library entry, score, note and watch events in one
  transaction per title. A failure on one title is recorded and skipped. Progress and the
  report live in an `ImportJob` row. Chosen.
- C. Write everything as "pending" at once and let a catalog process fill it in later. The
  upload answers instantly, but the library would need an intermediate "title not loaded
  yet" state that the model and the screens do not have. Rejected.

## 4. Behaviour

### Upload and the job

- Settings has an Import section (the spec's "Import" screen). The user picks a format
  (Yamtrack CSV for now), uploads a file and switches "overwrite" on or off (off by
  default), then starts the import. The page shows progress (counts by stage) and, when the
  job ends, the report. Opening the page later shows the last jobs and their reports for
  a few days.
- Limits: one running import per user at a time, a cap on imports per user per day, a file
  size cap that the first user's 1.4 MB export clears by a wide margin (builder picks
  numbers; as a guide 20 MB and 5 a day), a row cap, UTF-8 (with or without a BOM) and a
  `.csv` file only. A file that is not valid for the chosen format is refused at upload
  with a message, without starting a job.
- The file is stored only for the job and is deleted when the job ends, whatever the
  outcome. The report is kept for a few days (the spec's retention; the same 7 days as the
  add requests unless the builder has a reason).
- Everything the job reads and writes for the user goes through the user-scoped
  accessors; the shared catalog is written only by the existing sync functions.

### Reading a Yamtrack file

- Columns are read by name, never by position: the header is quoted, and the real export has
  `progress` before `status` and a `created_at` column that the spec's list lacks. Unknown
  extra columns are ignored; a missing required column refuses the file at upload.
- Rows by `media_type`:
  - `movie` (source `tmdb`): matched by TMDB movie id.
  - `tv`, `season`, `episode` (source `tmdb`): matched by TMDB TV id; seasons and episodes
    are located in the catalog by season and episode number.
  - `anime` (source `mal`): matched through the MAL id; see "Anime".
  - Everything else (`animeseries` with its internal UUID `media_id`, `game`, `manga`,
    `comic`, `book`, `boardgame`) is skipped and counted by type in the report, with
    titles listed.
- Rows whose `source` is not `tmdb` or `mal`, or whose `media_id` is empty, are matched by
  title and year as the spec says (an ambiguous result goes to the ambiguous list, no
  result to the unmatched list). The first user's file has no such rows; the code path is
  for other exports.
- Status: Completed -> completed, In progress -> watching, Planning -> planned, Dropped ->
  dropped, Paused -> watching (the library has no paused state; builder's call to record).
- Score: Yamtrack's 0 to 10 (written as `8.0`) is rounded to the nearest whole number;
  empty is unrated. Notes are copied up to the library's note length and a longer note is
  cut and counted in the report.

### Which rows are viewings (the real file's shape)

Measured on the first user's file, and the reason this section exists:

- `progressed_at` on movies is the moment the data was imported into Yamtrack
  (2026-06-21 for 1,683 of 1,704 rows), not the date the film was watched. The date of a
  viewing is `end_date`.
- Most movies come as two rows: a dated row (`end_date` set, `progress` 0) that is the
  viewing, and an undated row (`progress` 1, no `end_date`) that carries the status, score
  and notes. 767 of 908 movies are like this; 127 have one row; a few have three or four
  (rewatches).
- 76 movies have a single undated row, so there is no watch date anywhere.
- Episodes carry their date in `end_date` and never in `progressed_at`. Seasons and shows
  carry `progressed_at` values that are import dates too.

Rules:

- A **movie viewing** is each row that has an `end_date`. A Completed movie with no dated
  row at all gets one viewing at its `progressed_at` (the import moment), and the report
  counts these as "dated by import time". Undated rows next to dated ones are not
  viewings; they supply status, score and notes.
- An **episode viewing** is each `episode` row at its `end_date`. A `season` row marked
  Completed whose episodes have no rows in the file marks that season's aired episodes
  watched at the season's `end_date` (builder to confirm against the data and record the
  rule).
- A date without a time (`2024-02-09`) means 12:00 in the importing user's zone; a value
  with a zone is converted as it is.
- A viewing in the future, or of an episode that has not aired, is skipped and reported.
- Two viewings of one movie or episode at the same instant are one (the table's own key),
  which is what makes a second run harmless.

### Anime

Yamtrack stores an anime as one row per MAL entry with only `progress` (the number of
watched episodes) and no per-episode rows. mitaroku has one anime `Title` per franchise
whose seasons are the AniList entries.

- The MAL id is resolved to the franchise through the Fribb bridge already in the database
  (`ExternalId` has a MAL provider); several MAL entries of one franchise end up in one
  `Title`.
- For an entry with `progress` N, the first N episodes of the matching season are marked
  watched, each at the row's `end_date` or, when that is empty, `progressed_at`. This is
  an approximation (Yamtrack did not store which episodes), and the report says so.
- An entry that does not resolve (not in the bridge, provider down) goes to the unmatched
  or failed list; the rest of the import goes on.

### Matching and writing

- Order: external id first, then title and year. A title already in the catalog is reused;
  one that is not is created and synced through the existing functions, one provider call
  at a time under the shared limiter. The same title appearing in many rows is resolved
  once per job.
- "Existing data wins": an entry the user already has keeps its status, score and note,
  and an existing viewing is never moved. With "overwrite" on, the file's status, score
  and note replace the existing ones (viewings are still only added, never deleted).
- The write for one title is one transaction; a failure rolls back that title only, is
  recorded with a short reason, and the job continues with the next one.
- A provider outage (connection-level failure) ends the job as "stopped, the provider
  could not be reached" with the work done so far kept, instead of failing every remaining
  title one by one; running the same file later finishes the rest.

### Writing rules (calls made after the builder check)

These settle what a reader of the first draft could not decide alone. They are the
author's calls, not the user's, and are listed to the user for a check.

- **The file's status is written as it is.** The importer does not go through the tracking
  services' automatic rules (Completed marking every aired episode, a viewing turning
  Planned into Watching, a fully watched ended show turning Completed): it writes the
  library entry and the viewings that the rules above produce, and nothing else. The
  screens recompute as usual the next time the user watches something. The report counts
  titles that are Completed in the file with fewer viewings than aired episodes, so the
  user can see them; it does not fill them in.
- **Several rows, one library entry.** The group is formed before anything is written.
  - A TV show: the `tv` row is the title-level record (status, score, note); `season` and
    `episode` rows supply viewings only.
  - An anime franchise with several MAL entries: status is Watching when any entry is In
    progress or when the entries differ (for example Completed and Planning); otherwise it
    is the common status. Score is the rounded mean of the non-zero scores. Notes of the
    entries are joined by a blank line and cut at the limit.
  - "Existing" means the library as it was when the job started. The group is merged first
    and then compared with the existing entry, so a row of the same file never counts as
    existing data and a second run gives the same result as the first.
- **Overwrite never erases.** With "overwrite" on, a score or note that the file has
  replaces the existing one; an empty score or note in the file leaves the existing one
  alone. The overwrite switch cannot remove data the user wrote in mitaroku.
- **Anime tracked as TMDB TV.** A `tv` row is imported as a TV title by its TMDB id, as the
  file says. The first user's file has no show that the Fribb bridge knows (0 of 89), so
  routing TMDB TV rows into AniList franchises through the bridge, with the season and
  episode offset conversion it needs, is not part of this plan; the report counts the
  TMDB shows that the bridge knows, so it is visible if another user's file has them.
  That count is deferred and not built: such shows currently import as plain TV titles.
- **The exported Yamtrack CSV is meant for Yamtrack's own importer.** It uses the real
  export's column set and order (including `created_at`), quotes every cell, and follows
  its row pattern: a row per library entry carrying status, score and notes, and for
  movies a dated row per viewing; one row per watched episode; for anime one row per MAL
  entry with `progress` as the number of watched episodes. A test reads the exported CSV
  back through the import parser and gets the same library.

### The report

- Counts: rows read, titles created in the catalog, entries added, entries that already
  existed (kept or overwritten), viewings added, viewings that already existed.
- Lists, each row with the title and the reason: skipped by type, unmatched, ambiguous,
  failed, dated by import time, anime approximated, notes cut.
- Titles in the report are escaped on output like any other title text.

### Export

- A page in Settings with two formats and, for the chosen one, the list of what it loses
  (the spec's dialog). The file is produced for the signed-in user only and is downloaded,
  not stored.
- **JSON backup**: everything mitaroku holds for the user's library in a stable, versioned
  structure: format version, export time, and per title its provider ids, kind, status,
  score, note, and its viewings (title-level or episode-level with the time). It
  carries no catalog data beyond what is needed to find the title again. Restoring from it
  through the screen is a later item; the file is readable and complete so that it can be.
- **Yamtrack CSV**: the same columns as Yamtrack writes, quoting every cell, rows ordered
  anime, tv, season, episode as the spec says. Movies and series use `source=tmdb` and the
  TMDB id; anime uses `source=mal` and the MAL id of each season. What it loses (franchise
  grouping, anime viewings that Yamtrack cannot hold per episode, mitaroku-only fields) is
  stated in the dialog.
- Every CSV cell that starts with `=`, `+`, `-` or `@` is escaped so a spreadsheet will not
  run it.

## 5. Model and configuration

New `ImportJob` model: owner, format, state (queued, running, done, stopped, failed),
overwrite flag, counts, the report (lists as structured data), timestamps, and a way to
find the stored upload until it is deleted. The upload lives outside the web root. A
weekly cleanup job removes finished jobs older than the retention and any upload a dead job
left behind. No new settings are required; the numeric limits are constants unless the
builder sees a reason for config.

## 6. Constraints

- All reads and writes of a user's data go through `for_user`/the user-scoped manager, and
  the static scoping test still passes. State changes are POST; the report and the export
  download are GET and login-protected; job and report pages are visible to their owner only.
- Titles are added to the shared catalog only through the existing sync from the providers.
- The import job is the only background job that can run for minutes; it must not starve
  the single Huey worker for everything else (the catalog sync, the scanner, the poll):
  the builder decides whether it yields between titles or runs on a separate queue.
- New strings in Russian and English, in the same style as the rest. Local-accounts mode
  behaves the same.
- Work in the existing apps' style: Django, Huey, HTMX, Alpine, pytest. Tests never reach
  the network (the providers are faked) and use a small Yamtrack-shaped fixture file that
  carries the traits above (two-row movies, a movie with no date, episodes dated in
  `end_date`, an anime with only `progress`, a skipped kind, a quoted header with extra
  columns), never the user's real file.
- After implementation the spec is amended: section 8 (as built, the Yamtrack findings),
  section 13 (the open "verify the exact export format" item for Yamtrack is closed; the
  IMDb and Letterboxd formats stay open), and the README gains the Import and Export text.

## 7. Left to the builder

App names and layout (the spec names `imports` and `exports`); the parser interface; the
shape of normalised records; the exact limits; how the stored upload is kept; the format of
the report data; how progress is shown (polling like the Telegram block, or a simple
reload); the queue the job runs on; how anime seasons are matched to the AniList entries
inside a franchise; the JSON backup's field names (versioned).

## 8. Verification

Besides tests: a live pass with the first user's real Yamtrack export against the real
TMDB and AniList, on a scratch database (never the dev database), run from the controller
shell with the token read inside the process and never printed. The pass checks the counts
against the numbers above, a second run that changes nothing, a spot check of a movie with
a rewatch and of an anime, and an export that is read back (the Yamtrack CSV opens in a
CSV reader with the same row counts).
