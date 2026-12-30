# Plan 6: Production deployment design

Parent spec: `2026-10-09-mitaroku-requirements-design.md` (section 12, the deployment
carry-over in section 13). This document decides how mitaroku gets onto the VDS and
what each of the three repositories changes.

## 1. Intent

Run mitaroku at `https://mitaroku.zelgray.work` for its owner (and the few members the
SSO portal lets in), so the owner can migrate the Yamtrack library with the finished
import (plan 5) and use the app daily. A deploy must be repeatable: a merge to `main`
rolls it out, with no hand-run steps except the one-time ones listed in section 8.

Why a design at all: the app has never run outside a developer machine. It has no
image, no production web server, no static file serving, and several settings that
only matter behind a proxy. The sibling services (`hotline-listing`,
`meow-elite-club-portal`, the roles in `infra`) already define how a service is built,
configured, gated and deployed; this plan follows them and departs only where mitaroku
differs (a second process, a queue, long uploads).

## 2. Goals, non-goals, anti-goals

Goals:

- One Docker image, built on the VDS by an Ansible role, run as two containers: `web`
  (gunicorn) and `worker` (`run_huey`).
- Secrets only from Infisical; no secret in the image, the repository or a log.
- The whole site behind the SSO portal (`auth.mode: portal`), except the few paths that
  must stay open (section 5).
- A dedicated Redis, a dedicated PostgreSQL user and database.
- A merge to `main` deploys through Semaphore, like the neighbours.
- Import works end to end in production: 20 MB uploads, the anime mapping loaded, the
  worker running, the TMDB token set.

Non-goals: more than one instance; the home-server target; high availability; a CDN;
new monitoring dashboards (the container carries the same `monitoring.critical` label
as the neighbours, nothing more); IMDb or Letterboxd import; moving the owner's
library (that is a manual step after the deploy).

Anti-goals (a failure even if everything runs):

- Trusting `X-Discord-*` headers from anything but nginx, or a site-wide 403 after an
  nginx redeploy.
- Losing queued Huey tasks or the Telegram poll offset because Redis evicted keys.
- Two processes consuming the Telegram bot's updates.
- A deploy that serves a new image against an unmigrated schema, or migrates twice at
  the same moment.
- The TMDB token, bot token, SMTP password or `secret_key` in an image layer, a
  config committed to git, or the container log.

## 3. Approaches considered

- **A. One image, two containers (`web`, `worker`); static files through WhiteNoise;
  migrations as a one-off container before both start.** Chosen. It repeats the
  neighbours' layout (the app serves its own static files), restarts and monitors the
  two processes separately, and keeps nginx free of any shared directory.
- **B. One container running web and worker under a supervisor.** Fewer containers, but
  a dead worker is invisible, a restart is shared, and the image needs a process
  manager.
- **C. nginx serves `/static/` from a shared volume.** No new dependency, but the role
  and nginx must agree on a host directory, which no neighbour does.

The owner picked A and a dedicated Redis in the conversation of 2026-12-30.

## 4. Decisions

Decided with the owner:

- Own subdomain: `mitaroku.zelgray.work`, on the VDS (`zelgray.work` inventory).
- Approach A. A Redis separate from the shared one (the spec already says so).

My calls (the owner reads these in the document):

- **WhiteNoise** with the manifest storage serves `/static/`; `collectstatic` runs at
  image build, so hashed file names make cache purging unnecessary.
- **gunicorn** with the `gthread` worker class (2 workers, 4 threads each), bound to port 8870 inside the
  container (the port is a role default, free of the neighbours' ports).
- **Redis**: a container of its own (`mitaroku-redis`, `volatile-lru`, AOF on, a password,
  a 512 MB cap), deployed by the mitaroku role (see "Changes during implementation"). The shared Redis is `allkeys-lru`
  with 256 MB, which may drop queue entries and the Telegram offset. The Huey queue
  and the poll offset (no TTL) are the only things stored there that must not vanish;
  the provider cache (every key has a TTL) is a cache and may be lost, and
  `volatile-lru` evicts only keys with a TTL.
- **`trusted_proxies`** (owner's choice, option B of the builder check): a small
  dedicated Docker network, `mitaroku-edge`, joined only by nginx and the `web`
  container. `trusted_proxies` is that network's subnet, read from Docker at deploy
  time (as infra's nginx role already does for its PROXY-protocol range). `web` also
  joins `active` (it needs Postgres and Redis), so nginx must reach it by an alias that
  exists only on `mitaroku-edge`; nginx's connections then always come from the edge
  subnet. A request from any other container reaches `web` from the `active` subnet,
  which is not trusted, so its `X-Discord-*` headers are refused with 403. An nginx recreate
  does not change the subnet, so no redeploy of mitaroku is needed. `worker` does not
  join the edge network.
- **Worker size**: `run_huey` with 2 workers (threads), so a long import chunk does not
  starve the one-minute Telegram poll. The poll is guarded against two consumers (one
  worker container only); the role must never scale it.
- **Migrations**: a one-off container (same image, `migrate --noinput`) runs and must
  succeed before `web` and `worker` are (re)started. A failed migration stops the
  deploy and leaves the old containers running.
- **Mapping bootstrap**: after each successful deploy the role runs
  `manage.py refresh_mapping` (it always downloads and upserts the dataset; see
  "Changes during implementation"). The weekly Huey job keeps it fresh afterwards. A failed refresh (network down) does
  not fail the deploy: the role warns and goes on, since `/healthz/` and the rest of
  the site do not need the mapping; only anime imports do, and the page already says
  so. (Builder-check question, my call.)
- **Time zone and locale**: the image installs `tzdata`; `compilemessages` runs at build
  (needs `gettext`, removed again in the same layer); `TIME_ZONE` stays `UTC` (users
  have their own profile zone).
- **Logging**: both containers log to journald like the neighbours; no file logging.
- **Security hardening** as in `hotline-listing`: non-root numeric uid, `cap_drop: ALL`,
  `no-new-privileges`, read-only root filesystem with a `tmpfs` for `/tmp` (Django
  spools uploads up to the 2.5 MB memory limit; larger ones go to `/tmp`, so size it to
  hold the 20 MB import).

## 5. nginx and the portal

- One `custom-locations` file for `mitaroku.zelgray.work`, as `hotline-listing` does:
  `resolver 127.0.0.11` plus a variable in `proxy_pass` (so a container recreate never
  leaves a stale address), `auth_request /internal/zw-auth` against the portal with
  `X-Service-Slug: mitaroku`, and the bridge location.
- `auth_request_set` copies `X-Discord-User-Id`, `-Email`, `-Avatar-Url`,
  `-Access-Level` from the portal reply. Every location that is not gated must clear
  all four headers (`proxy_set_header X-Discord-User-Id ""` and so on) so a client
  cannot supply them.
- Open locations (no SSO), reachable from the internet by anyone who knows the
  address: `/email/` (the one-click unsubscribe is posted by the recipient's mail
  provider; the pages work only with a signed token, and nginx rate-limits the prefix
  with `limit_req`), `/static/` (assets only), and the portal bridge (a one-time ticket
  from the portal). The rest of the site is gated.
- `/healthz/` is not exposed: it names the failing dependency. Through nginx it is
  gated like everything else. The container healthcheck calls it directly on the web
  container's port, bypassing nginx. (Owner's decision, 2026-12-30.) If an external
  monitor is wanted later, allow only its address in nginx.
- `client_max_body_size 20m;` only on `settings/import/start/` (and on the auth
  subrequest, see "Changes during implementation"); a server-level `1m` covers every
  other path.
- `proxy_read_timeout` 60 s (the import starts a task and returns), `Host`,
  `X-Forwarded-For`, `X-Forwarded-Proto` set, `X-Real-IP` from `$client_real_ip`.
- Django side: `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`,
  `CSRF_TRUSTED_ORIGINS` and `ALLOWED_HOSTS` from config, `public_url` set to the
  subdomain (this switches on the links in e-mails and Telegram messages).
- The role registers the service with the portal (`/api/services/register`,
  slug `mitaroku`) like the neighbours.

## 6. What changes in each repository

**mitaroku** (this repository): `sources/Dockerfile`, `sources/entrypoint` (web and
worker commands), WhiteNoise and gunicorn in `sources/requirements.txt` (pinned),
production settings (static storage, proxy header), `ansible/` (ansible.cfg,
inventory for `zelgray.work`, `playbooks/deploy.yml`, `pre_tasks/infisical.yml`, the
`mitaroku` role with its defaults, tasks, templates for `config.yaml` and nginx,
handlers, README), CI workflows the neighbours have (hadolint, yamllint, ansible-lint,
shellcheck) added next to the existing ones, a Dependabot entry for Docker, README
"Deployment" section, `CLAUDE.md` if it exists for the neighbours.

**infra**: `host_domains` entry for `mitaroku.zelgray.work`; the `mitaroku-edge`
network created by the `docker` role and added to `nginx_networks` for the VDS
inventory (it must exist before nginx is recreated with it); `postgresql_users` entry
(`mitaroku`, database `mitaroku`, password from Infisical); the Postgres backup
coverage checked for the new database; `PROJECTS_DEPLOY.md` row. (No change for Redis:
the mitaroku role deploys its own.)

**meow-elite-club-portal**: `mitaroku.zelgray.work` added to
`meow_elite_club_portal_gated_domains`.

**Semaphore** (UI, not code): a template named `mitaroku` with a 5-minute polling
schedule whose `repository_id` is mitaroku's own. This is a one-time manual step.

## 7. Secrets and configuration

Infisical (`/hosts/zelgray-work`, project of the neighbours), names chosen by the
builder to match the existing style: the database password (`mitaroku-db-password`),
`mitaroku-secret-key`, the Redis password of the new instance, the TMDB read token, the
SMTP password (the shared `noreply` mailbox, as `hotline-listing` does), and the
Telegram bot token only if the owner turns Telegram on. Everything else is role
defaults. The rendered `config.yaml` is mode 0600 and owned by the container uid, as
in `hotline-listing`; the container restarts when it changes.

The owner creates the Infisical entries (the builder never sees or prints their
values). The Telegram bot is dedicated to this service; leaving it off is allowed and
is the default.

## 8. One-time steps after the first deploy

1. Create the secrets in Infisical (before the first run).
2. Merge the `infra` and portal changes and deploy them (domain and certificate, the
   `mitaroku-edge` network, DB user).
   Run infra's `playbooks/nginx-certbot.yml` (its `docker` role runs before `nginx`, so
   the network exists when nginx is recreated with it) and `playbooks/postgresql.yml`;
   a standalone `playbooks/nginx.yml` before the network exists fails with "network not
   found".
3. Create the Semaphore template and schedule.
4. First deploy of mitaroku (it registers the service with the portal).
5. In the portal's admin (`/admin/services`) grant the owner and the intended members
   access to `mitaroku`: registration only creates the service, and `/auth` answers 403
   until a `ServiceAccess` grant exists.
6. Check `/healthz/` from inside the container (through nginx it is gated), then sign
   in through the portal.
7. Run the import of the owner's Yamtrack file from the page (the real migration).

## 9. Testing and verification

- Unit tests: the production-only settings (proxy header, static storage), a
  `collectstatic` run in the test suite so the manifest storage cannot break the build,
  and that no template references a static file the manifest lacks.
- CI builds the image (hadolint plus `docker build`) on pull requests.
- Role checks: `ansible-lint`, `yamllint`, `ansible-playbook --syntax-check`.
- Live check after the first deploy (by the builder only with the owner's go-ahead):
  `/healthz/` answers from inside the container and is refused or gated through nginx; a request carrying forged `X-Discord-User-Id`
  headers to an open path does not log anyone in; an import of a small file runs to
  completion through the worker.

## 10. Left to the builder

File names inside the role; gunicorn tuning beyond two workers with four threads each; the exact Infisical
secret names (match the style in `hotline-listing`); the format of the health check
(`docker_container` healthcheck against `/healthz/`); the order of tasks inside the role.

## 11. Changes during implementation

- The dedicated Redis is a container deployed by the mitaroku role (as `yamtrack` does
  in infra), not a second run of infra's `redis` role: that role's variables are
  inventory-global.
- nginx limits: the snippet sets `client_max_body_size 1m;` for the whole server block
  and `20m` on `= /settings/import/start/` and on `= /internal/zw-auth`, because nginx
  applies the limit to the auth subrequest as well.
- The app answers a portal header from an untrusted peer with 403, it does not ignore it
  (section 4).
- The first-deploy check reads "check `/healthz/` from inside the container; through
  nginx it is gated" (section 8, step 4).
- `refresh_mapping` is not a no-op on a filled table: it always downloads and upserts
  the dataset, so each deploy repeats it and a failure only warns.
- The image build uses `force_source: true`, and the containers carry a label with the
  checksum of their config, so a failed run cannot leave old code or config running.
- The `tmpfs` for `/tmp` stays 64m.
- Redis uses `volatile-lru` with a 512 MB cap, not `noeviction` with 128 MB: the provider
  cache (`providers/http.py` writes every response twice, with TTLs of 6 h and 7 days)
  lives in the same Redis as the Huey queue and the poll offset, so a library import
  would fill a `noeviction` Redis and fail every write, queueing the next chunk
  included. Only keys with a TTL (the cache) are evicted.
- gunicorn uses `gthread` (2 workers x 4 threads), not sync workers: Search and Browse
  call providers inside the request (up to 30 s per attempt), which would hit the sync
  timeout and stall the site. nginx still cuts requests at 60 s.
- The worker runs `run_huey --graceful-signal TERM` and its container has
  `stop_timeout: 120`: Docker's SIGTERM would otherwise interrupt a running import
  chunk (about a minute) and kill the worker after 10 s.
- The `migrate` container task has `recreate: true`, and the role asserts that
  `mitaroku_domain` is set before anything else.
