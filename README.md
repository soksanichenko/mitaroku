# mitaroku (見た録)

A self-hosted tracker for movies, TV series and anime. Tracking follows the
MyShows and Yamtrack model; notifications about new episodes and release dates,
and import/export from other trackers, are on top.

- Requirements and design: `docs/superpowers/specs/2026-10-09-mitaroku-requirements-design.md`
- UI mockup (open `docs/design/export/Mitaroku.html`): `docs/design/`
- Implementation plans: `docs/superpowers/plans/`

## Development

You need Python 3.12, Docker with Compose, and `gettext` (for the translations).
Run every command from the repository root: `config.yaml` is resolved relative to
the working directory.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
docker compose -f docker-compose.dev.yml up -d --wait   # PostgreSQL :55432, Redis :56379
cp config.example.yaml config.yaml                      # local mode, git-ignored
.venv/bin/python sources/manage.py migrate
.venv/bin/python sources/manage.py compilemessages
.venv/bin/python sources/manage.py createsuperuser
.venv/bin/python sources/manage.py runserver            # http://127.0.0.1:8000
.venv/bin/python sources/manage.py run_huey             # background worker, second terminal
```

Run the tests with `.venv/bin/python -m pytest`. They need the same PostgreSQL and
Redis containers.

## Configuration

Settings come from `config.yaml` (override the path with `MITAROKU_CONFIG`) and from
environment variables prefixed `MITAROKU_`, with `__` between nested keys, for example
`MITAROKU_DATABASE__PASSWORD`. The environment wins over the file. See
`config.example.yaml` for every key.

- `secret_key` and `database.password` have no defaults: set `MITAROKU_SECRET_KEY` and
  `MITAROKU_DATABASE__PASSWORD` (or the YAML keys).
- List-valued environment variables must be JSON, for example
  `MITAROKU_ALLOWED_HOSTS='["mitaroku.example.com"]'`.
- Behind a TLS proxy, `csrf_trusted_origins` must list the https origin (for example
  `['https://mitaroku.example.com']`), or every POST gets 403.
- Email (optional) uses `email.host`, `email.port` (587), `email.user`, `email.password`,
  `email.starttls` (true), `email.ssl` (false) and `email.from_address`, or
  `MITAROKU_EMAIL__HOST`, `MITAROKU_EMAIL__PORT`, `MITAROKU_EMAIL__USER`,
  `MITAROKU_EMAIL__PASSWORD`, `MITAROKU_EMAIL__STARTTLS`, `MITAROKU_EMAIL__SSL` and
  `MITAROKU_EMAIL__FROM_ADDRESS`. For a provider that offers only implicit TLS
  (port 465) set `ssl: true` and `port: 465`; `starttls` is then ignored, and setting
  both to true explicitly is rejected. `public_url`
  (`MITAROKU_PUBLIC_URL`, for example `https://mitaroku.example.com`) is the address
  used in the links inside the mail. Email is off unless both `email.host` and
  `public_url` are set, and a host needs `from_address`. The worker (`run_huey`) must be
  running for mail to go out. In portal mode nginx must let `/email/` through without
  the SSO check: the one-click unsubscribe is posted by the recipient's mail provider.
- Telegram (optional) uses `telegram.bot_token` and `telegram.bot_username` (without the
  `@`), or `MITAROKU_TELEGRAM__BOT_TOKEN` and `MITAROKU_TELEGRAM__BOT_USERNAME`. Set both
  or neither: one without the other is a startup error, and so is a token that is not
  `<digits>:<characters>` or a username that is not 5 to 32 letters, digits or
  underscores starting with a letter. The channel also needs `public_url`, for the links
  in the messages. Without all three the Telegram block is absent from Settings and
  nothing is polled or sent. The bot must be dedicated to this service (see the Telegram
  section). The worker (`run_huey`) and Redis must be running: the worker polls the bot
  and sends the messages. The poll is outbound HTTPS to `api.telegram.org` only, so no
  nginx change and no public endpoint are needed. The token is only in the request URL,
  and the log filter keeps the `httpx` request line out of the logs.
- `python sources/manage.py collectstatic` writes to `staticfiles/` (git-ignored).
  In production WhiteNoise serves `/static/` from `STATIC_ROOT`; the Docker image runs
  `collectstatic` at build time (see Deployment).

## Authentication

- `auth.mode: portal` (production): nginx authenticates through the SSO portal and
  passes `X-Discord-User-Id`, `X-Discord-Email`, `X-Discord-Avatar-Url`,
  `X-Discord-Display-Name` (percent-encoded UTF-8) and `X-Discord-Access-Level`. The
  name is stored as the user's first name and shown in the account menu together with
  the avatar. They are trusted only from addresses in
  `auth.trusted_proxies`, which defaults to loopback only (`127.0.0.1/32`, `::1/128`).
  List the exact address of nginx; a Docker-based nginx needs its container address or
  the bridge gateway listed.
- `auth.mode: local` (development, or when the portal is down): Django accounts and
  the `/login/` page.

An `admin` access level makes the user staff and a member of the `app-admins` group;
it never grants superuser rights. An admin is `is_staff` plus `app-admins`, with view
access to users and view/change access to profiles in `/admin/` (no permission to
change users, so nobody can promote themselves). Password login and `createsuperuser`
work only in local mode; in portal mode the portal header is the only login.

## Catalog and providers

Titles come from TMDB (movies, TV series, anime episodes), AniList (anime franchises,
schedule) and the Fribb/anime-lists id mapping. Set a TMDB read access token in
`providers.tmdb_token` (or `MITAROKU_PROVIDERS__TMDB_TOKEN`); AniList and Fribb need no
key. Without a token, movies and TV series cannot be synced and anime fall back to
episode counts and dates from AniList.

TMDB holds the linear broadcast date of a TV episode, which for a show that streams first
can be days later than the release online. For TV series the date is therefore checked
against [TVmaze](https://www.tvmaze.com) (matched by IMDb id; no key needed, data under
CC BY-SA): when TVmaze has an earlier date, at most two weeks before TMDB's, that date is
stored and the season is marked `date_source = tvmaze`. TVmaze is used for a season only
when it numbers exactly the same episodes as TMDB; a larger gap or a different numbering
(a double premiere counted twice, say) is treated as a different season layout and the
season keeps the TMDB dates. TVmaze answers at most 20 calls per 10 seconds, so
its client keeps `providers.tvmaze_min_interval` (0.8 s) between requests. If TVmaze is
down, the sync keeps the TMDB dates and the streaming dates it stored earlier.

The interface credits its sources: a "Data sources" page (`/sources/`, linked from
Settings and from the footer of every page) holds the TMDB logo and the notice TMDB's
terms require, and names AniList, TVmaze (CC BY-SA) and the Fribb anime-lists mapping.

```bash
.venv/bin/python sources/manage.py refresh_mapping          # load the Fribb dataset once
.venv/bin/python sources/manage.py sync_title anilist 154587   # add and sync an anime
.venv/bin/python sources/manage.py sync_title tmdb_tv 1396     # a TV series
.venv/bin/python sources/manage.py sync_title tmdb_movie 603   # a movie
```

The Huey worker (`run_huey`) refreshes the Fribb dataset every Monday at 03:30 UTC and
re-syncs every title when it is due (airing titles every 6 hours, announced ones daily,
finished ones every 14 days). An anime title is a whole franchise; its seasons are the
AniList entries. Episode titles are shown only when TMDB's episodes for an entry pass a
check against AniList's start date and episode count; other entries show counts and, when
AniList has them, dates. A sync never deletes episodes.

## Tracking and screens

Signed-in users have a library, a watch history and four screens: Library (continue
watching, type tabs, a multi-select status filter, sort, grid and list; the filters
live in the query string, with `status` repeated for several; a status change in the
list swaps only that card or row and the counts, with no reload), Upcoming (a month calendar of what the titles you are
watching release, or the list of each one's next release, at `?view=list`), Search and add, and the title pages (status, score, private note, episodes
you can check off). Settings has the interface and metadata languages; the EN/RU
switch in the header sets both at once, and Settings can split them again.

- Adding a title is a background job: the search page shows "Adding..." and polls it, so
  `run_huey` must be running. A franchise that is not in the catalog yet is loaded from
  AniList, which takes tens of seconds for a long one. A failed add leaves nothing behind.
- Episodes count towards progress only in the main seasons; OVAs, movies and specials of
  an anime can be checked off but do not change progress, the next episode or the
  automatic "completed" status.
- "Completed" is automatic for a series and anime: there is no such choice in the status
  menu (a movie keeps it). A watching title becomes Completed when it has main episodes
  and every one is watched, whatever the provider says about the show, so a series
  between seasons with nothing announced counts as finished. It goes back to Watching as
  soon as the catalog lists a main episode you have not watched, even one without a date,
  or you uncheck an episode, so new episodes notify you again. The rule runs when you
  change your viewings and after each catalog sync of the title. Planned and Dropped
  are your own choice and are never changed by it. An import applies the same rule.
  Checking an episode moves a Planned title to Watching, while a Dropped one stays
  Dropped (so you can record what you watched before dropping it); bring it back from
  the status menu.
- The worker syncs titles that are in someone's library (watching and planned first) and
  titles never synced; a title nobody tracks is refreshed when someone opens its page.
  Translations are fetched lazily in the user's metadata language and cleaned up weekly.
  Switching the metadata language, adding a title and finishing an import queue the
  fetch for the user's library in the background, a batch at a time, so the lists show
  the new language without opening every title.
- Posters are loaded from the provider's CDN by the browser.

## Notifications

The bell in the header and the Notifications screen (`/notifications/`) tell you when
something you follow changes. Email and Telegram can carry the same news. There are
five kinds: a new episode of a title you are watching, the premiere of a planned
series, the release of a movie you plan or watch, and a release date announced or
changed for a planned title. Completed and dropped titles are silent, and so are
episodes you have already checked off.

- A release is due at 09:00 in your time zone on its date, for anime too. Choose the
  time zone in Settings (default UTC). Changing it does not move any earlier cut-off: a
  release that is already due in the new zone shows up at the next scan, once.
- `run_huey` scans every 15 minutes, looking back 48 hours, so a stopped worker catches
  up without repeating anything. Releases from before you added the title are ignored.
- There is one notification per title, kind and day; a later event the same day updates
  it and marks it unread. A first sync of a title and removed dates notify nobody, and a
  date that moves and comes back the same day leaves nothing. A release date announced
  or changed counts only when it is later than today, judged against the UTC date at
  sync time (the other kinds are judged in your zone).
- Read notifications are deleted after 90 days and all of them after 180 days.
- Email and Telegram are optional second channels, described below.

### Email

Email is a second channel next to the site, available once the operator has configured
outgoing mail (see Configuration). The Email block in Settings appears only then.

- It is off until you switch it on in Settings. Only notifications created after that
  moment are mailed, so switching on never sends a backlog.
- The address is your account address (from the portal, or your local account). To use
  another one, enter it in Settings: it is held as pending and a confirmation link is
  mailed to it (valid for 3 days); the previous address stays in use until you confirm.
  "Use the portal address" goes back.
- The worker sends one digest per user every 15 minutes (minutes 2, 17, 32 and 47), in
  your interface language, with at most 50 items.
- A failed send is retried after 15 minutes, 1 hour, 6 hours and 6 hours; the fifth
  failure marks the delivery `failed`. A notification older than 48 hours is no longer
  mailed (`expired`), and one you have already read on the site is skipped.
- Every mail has a one-click unsubscribe (`List-Unsubscribe` and `List-Unsubscribe-Post`)
  and a link at the bottom. Unsubscribing switches email off and stops what is queued.
- A notification that is updated after it was mailed is not mailed again.
- If the mail server cannot be reached (connection refused, timeout, DNS, SMTP
  disconnect), the pass ends there: the other users wait for the next pass instead of
  failing one by one. A refused login or a refused address still fails only that mail.

### Telegram

Telegram is a third channel, available once the operator has configured a bot (see
Configuration). The Telegram block in Settings appears only then.

Setting up the bot (operator):

1. In Telegram, talk to @BotFather, send `/newbot` and follow the questions. Copy the
   token and the bot's username.
2. Put them in `telegram.bot_token` and `telegram.bot_username` (or the two
   `MITAROKU_TELEGRAM__` variables) next to `public_url`, and restart the web and
   worker processes.
3. Use a bot made for this service alone. No webhook may be set on it (while one is
   set, `getUpdates` answers 409), no other program may read its updates, and only one
   instance of the service may poll it. The log then says "another consumer or a
   webhook is set on this bot".

Connecting (user):

- Settings > Telegram > "Connect Telegram" opens the bot in a new tab by itself, through
  the link `t.me/<bot>?start=<token>`; the page stays on Settings and waits. The link is
  also shown as "Open in Telegram", for a browser that blocks the popup or has no
  script. It works once and for 30 minutes. It is shown only in the response to the
  button: leave the page and the link is gone, press "Get a new link" for another one.
- Press Start in the private chat with the bot. The worker polls the bot once a
  minute, and while the Settings page waits it asks for an extra poll every few
  seconds, so the chat is connected and the bot replies within seconds (a page that was
  closed is served by the minute poll, within about a minute). The Settings page then
  moves on by itself. The channel is then on and only notifications created from that
  moment are sent: nothing older, so there is no backlog.
- One chat belongs to one account; a chat that is connected to another account is
  refused. To move to another chat, press "Disconnect" and connect again.
- The switch in the block pauses and resumes the channel; "Disconnect" forgets the chat.
- The bot has no commands except `/start` with a link. A bare `/start` and any other
  message get a short reply that points to Settings and change nothing. Groups and
  channels are ignored. To stop, use the switch in Settings or block the bot.

What is sent:

- One message per user per 15-minute pass (minutes 2, 17, 32 and 47), in your
  interface language, with the titles in your metadata language, at most 50 items,
  newest first. A message is cut to Telegram's 4096 characters: what does not fit
  becomes an "and N more" line, and the last line links to the Notifications screen.
- The retries, the 48-hour expiry and the skip of what you have already read are the
  same as for email. A "too many requests" answer from Telegram is honoured: the next
  attempt waits for the time Telegram asks.
- If the bot is blocked or the chat is gone, the channel is switched off, the chat is
  forgotten and what is queued is marked `skipped`. It is noticed at the next message.
  The Settings block then says so, and "Connect Telegram" resumes it.
- If Telegram cannot be reached (connection refused, timeout, DNS), the pass ends for
  Telegram and the other users wait for the next pass. The same rule now holds for the
  mail server.

## Browse and title facts

Browse (`/browse/`) lists movies, TV series and anime by type, genre, country and year.
It is not a bottom-bar tab: it opens from "See also", from the genre and country tags
on a title page and from the link under the idle Search page. The filters live in the
query string, so a filtered list can be bookmarked:

- `type`: `movie`, `tv` or `anime`; `genre`: a genre slug; `country`: one of 30
  curated two-letter origin country codes; `year`: 1950 to next year; `sort`:
  `popularity` (default), `date`, `title` or `rating`; `page`: 1 to 200 (a larger
  number is clamped to 200). A value that is not valid is ignored.
- Movies and TV series come from TMDB, anime from AniList, interleaved. Browse needs a
  TMDB token; without one the movies and series are missing and the page says so, and
  anime still work. AniList can only filter anime by JP, KR, CN and TW and by its own
  genres, so a country or genre outside those leaves the anime out; likewise a genre
  without a TMDB equivalent (Sports, Mecha, ...) leaves the movies and series out.
  Japanese animation found by TMDB is dropped, because anime come from AniList.
- The providers' totals are estimates (AniList caps at 5000, TMDB at 500 pages), so
  Browse shows a count of titles only for a list that has ended and "Showing N" while
  there is more to load.
- Pages and collections are cached by the provider layer: a Browse page for 3 hours, a
  TMDB movie collection for 7 days and the AniList details of a title for 24 hours.
  When a provider is down the last copy is served.
- The title page shows the genres, countries, cast, trailers, the movie collection it
  belongs to (`/collections/<tmdb id>/`) and similar titles. These facts arrive with
  the normal sync, so they cost no extra TMDB request and one AniList request per anime.
- A card of a title nobody has added yet links to `/open/<provider>/<id>/`. It queues
  a background job that creates the title in the catalog (no library entry) and syncs
  it, so `run_huey` must be running. The page polls every 2 seconds and replaces itself
  with the title page once the title is synced (a visitor without JavaScript gets a
  page that reloads every 2 seconds). The job holds a claim on the id for 10 minutes,
  and when the claim is gone without a title the page shows "Try again".

## Import and export

Both live in Settings > Data (`/settings/import/`, `/settings/export/`).

### Import

The only format is a Yamtrack CSV export, for movies, TV series and anime. Rows of
other kinds (games, manga, comics, books, board games and `animeseries`) are skipped
and listed in the report. IMDb and Letterboxd imports are not built.

- An import is a background job: `run_huey` must be running. A TMDB token is required
  (`providers.tmdb_token`); an import is refused up front without it. AniList needs no
  key. In production nginx accepts request bodies up to 20 MB on
  `settings/import/start/` only (see Deployment). A new instance needs the
  anime id mapping loaded first (`manage.py refresh_mapping`, which the worker then repeats
  every Monday at 03:30 UTC); without it every anime row is reported as not found.
- Limits: 20 MB, 50,000 rows, 5 imports per 24 hours, one at a time. A job that has
  shown no activity for 2 hours is closed as lost, by the hourly cleanup (minute 20) or
  at the next upload. The uploaded file is deleted from the database as soon as the job
  ends. Reports are kept for 7 days, then deleted.
- Dating: a movie viewing is the row's `end_date`, not `progressed_at` (which Yamtrack
  sets to the import date); that is the fallback only for a Completed movie with no
  dated row, and only when you have no viewing of that movie yet: the report lists it.
  A date without a time becomes 12:00 in your time zone; a viewing of the same movie or
  episode less than 12 hours from that moment counts as already there, so importing
  again after you change your time zone adds nothing. Episode viewings use the episode row's `end_date`. Yamtrack keeps only an
  episode count for anime, so the first N aired episodes of the matching season are
  marked at the row's date, skipping episodes that already have a viewing: an updated
  export never adds false rewatches, and a rewatch of an anime cannot be imported.
  Future dates and episodes that have not aired are skipped and reported. The file's
  status is written as is (Paused becomes watching). An existing library entry is kept
  unless "overwrite" is ticked, and overwrite never erases a score or a note. Importing
  the same file again adds nothing.
- A title the provider does not know is reported as not found. If the providers stop
  answering, the job stops before anything is written to your library; the titles found
  so far are remembered in the catalog, so a rerun is faster. A title that fails
  unexpectedly is listed as failed and the import goes on.

### Export

The Export page offers two files, and says on the page what each one loses:

- JSON backup (`format: mitaroku-backup`, `version: 1`): the library with its viewings,
  except viewings of titles that you removed from your library. Other trackers cannot
  read it and it holds no catalog data (posters, descriptions, episode lists). Each
  viewing is `{at, season, episode, tmdb_season, tmdb_episode, anilist_id}`: `season` and
  `episode` are the catalog's numbers (the episode within its season, or within its
  AniList entry for an anime), `tmdb_season` and `tmdb_episode` are TMDB's numbers, or
  null when TMDB has none for the episode, and `anilist_id` is the AniList id of an
  anime's season. A movie's viewing has only `at`; the other keys are null.
- Yamtrack CSV, readable by Yamtrack and by this import. Anime franchises are not
  grouped (every season is a separate title), anime keep the number of watched episodes
  and one date per season (the latest viewing), not per-episode dates, seasons with no MAL
  id are not exported, movies and shows that have no TMDB id are not exported, and
  viewings of episodes that have not aired yet are left out. Cells that start with `=`, `+`, `-` or
  `@` get a leading `'` so a spreadsheet cannot run them as formulas.

## Deployment

Production runs at `https://mitaroku.zelgray.work` on the VDS. One image is built from
`sources/` on the VDS by the Ansible role in `ansible/roles/mitaroku` (its README lists
every variable and task) and runs as three long-lived containers: `mitaroku-web`
(gunicorn, 2 workers with 4 threads each, port 8870), `mitaroku-worker` (`run_huey`,
exactly one, because it also polls Telegram) and `mitaroku-redis` (a Redis of its own
with AOF and a 512 MB cap; its policy is `volatile-lru`, so a full Redis evicts only
keys with a TTL, the provider cache, and never the Huey queue or the Telegram poll
offset). A one-off migrate container
runs before web and worker are touched, so a failed migration stops the deploy with the
old containers still up; a one-off `refresh-mapping` run follows them and only warns on
failure. WhiteNoise serves the static files that `collectstatic` collected during the
image build. Web and worker join the shared `active` network (for PostgreSQL and
Redis); web also joins the dedicated `mitaroku-edge` network, shared only with nginx,
and nginx reaches it through the alias `mitaroku-web-edge`. The subnet of that network
becomes `auth.trusted_proxies`, so only nginx can send the `X-Discord-*` headers; the
app answers 403 to them from any other peer. nginx puts the whole site behind the SSO
portal, except `/email/` (open, rate limited), `/static/` (open) and the portal bridge.
`/healthz/` is gated like everything else, because it names the failing dependency; the
container healthcheck calls it directly on port 8870. Request bodies are limited to
1 MB, except 20 MB on `settings/import/start/` (and on the auth subrequest that guards
it).

### One-time steps

1. Create the secrets in Infisical (project of the neighbouring services, path
   `/hosts/zelgray-work`): `mitaroku-db-password`, `mitaroku-secret-key`,
   `mitaroku-redis-password` and `mitaroku-tmdb-token`. The deploy also reads
   `mailcow-mailbox-password-noreply` (the shared `noreply@zelgray.work` mailbox) and
   `meow-elite-club-portal-service-registration-token`, which already exist.
   `mitaroku-telegram-bot-token` is optional: it is read only when
   `mitaroku_telegram_bot_username` is set (Telegram is off by default).
2. Merge and apply the `infra` change: `mitaroku.zelgray.work` in `host_domains`, the
   `mitaroku-edge` network created by the `docker` role and added to the VDS
   `nginx_networks`, and the `mitaroku` PostgreSQL user and database. Run, from infra's
   `ansible/`, `playbooks/nginx-certbot.yml` (its `docker` role runs before `nginx`, so
   the network exists when nginx is recreated with it) and `playbooks/postgresql.yml`.
   A standalone `playbooks/nginx.yml` before the network exists fails with "network not
   found". The mitaroku deploy fails with a clear message while the network does not
   exist.
3. Merge and apply the portal change: `mitaroku.zelgray.work` in
   `meow_elite_club_portal_gated_domains`.
4. In Semaphore create the template `mitaroku` with a polling schedule of 5 minutes
   whose `repository_id` is this repository.
5. Run the first deploy (merge to `main`, or the manual command below). It registers
   the service with the portal.
6. In the portal's admin (`https://meow-elite.club/admin/services`) grant yourself and
   the intended members access to `mitaroku`: registration only creates the service,
   and `/auth` answers 403 until a `ServiceAccess` grant exists for the user or guild.
7. Check that:
   - the containers are healthy: `docker inspect --format '{{.State.Health.Status}}'
     mitaroku-web mitaroku-redis`;
   - the site asks for the portal login, and a page loads with its CSS after signing in;
   - `/healthz/` through nginx is gated (it asks for the login too); from inside the
     container it answers 200;
   - a forged `X-Discord-User-Id` header on `/static/` and on `/email/` logs nobody in;
   - a small import runs to completion;
   - `refresh_mapping` filled the table (the deploy printed no mapping warning).
8. Import the real Yamtrack file from Settings > Data.

### Manual deploy

```bash
cd ansible
ansible-galaxy install -r ../requirements.yml
ansible-playbook -i inventories/zelgray.work playbooks/deploy.yml
```

The playbook reads the Infisical machine identity from the environment:
`INFISICAL_API_URL`, `INFISICAL_CLIENT_ID` and `INFISICAL_CLIENT_SECRET`. Add
`-e docker_force_recreate=true` to recreate the containers.

### Updating

A merge to `main` deploys through Semaphore. Every run rebuilds the image (the layer
cache keeps an unchanged build cheap), and a changed image or `config.yaml` recreates or
restarts the containers. `refresh_mapping` also runs on every deploy: it always downloads
and loads the dataset, so a failure only prints a warning. A deploy restarts the worker
and Docker gives it up to 2 minutes to finish a running import chunk, so avoid merging
to `main` during a long import.

## License

[MIT](https://opensource.org/licenses/MIT)
