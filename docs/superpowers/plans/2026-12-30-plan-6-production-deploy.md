# Plan 6: Production Deployment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run mitaroku at `https://mitaroku.zelgray.work` on the VDS: one image, `web` and `worker` containers, a dedicated Redis, behind the SSO portal, deployed by Semaphore after a merge to `main`.

**Architecture:** One Docker image built on the VDS by an Ansible role from `sources/`. The role runs a one-off `migrate` container, then `web` (gunicorn, WhiteNoise for static files) and `worker` (`run_huey`), plus its own `mitaroku-redis`. `web` joins the shared `active` network and a small `mitaroku-edge` network that only nginx also joins; `trusted_proxies` is the edge subnet. nginx gates everything through the portal except a short list of open paths. Two other repositories change in small ways (`infra`, `meow-elite-club-portal`).

**Tech Stack:** Django 6.1, gunicorn, WhiteNoise, Docker, Ansible (`community.docker`, `infisical.vault`), nginx, GitHub Actions, pytest.

**Spec:** `docs/superpowers/specs/2026-12-30-plan-6-production-deploy-design.md` (parent: `2026-10-09-mitaroku-requirements-design.md` sections 12 and 13). Reference implementation to copy conventions from: `~/PycharmProjects/hotline-listing` (`ansible/`, `sources/Dockerfile`, `.github/workflows/`), and `~/PycharmProjects/infra`.

## Global Constraints

- Subdomain `mitaroku.zelgray.work` on the `zelgray.work` inventory (the VDS); Docker network `active`; Docker volumes under `/opt/docker`.
- Latest Django (security); every new dependency pinned in `sources/requirements.txt` to the latest release (`pip index versions`), whitenoise and gunicorn included.
- No secret in the image, repository or container log. The TMDB token, bot token, SMTP password and `secret_key` come from Infisical only. Never print, log or read the token file `~/.tmdb-credentials.json`; never open `yamtrack.csv`.
- Python style of the repository: single quotes, Google-style docstrings, type annotations, `ruff` clean. Ansible: every YAML file starts with `---` and ends with `...` and an empty line; every task has a descriptive `name:`; `become: yes` only where root is needed; use modules, not `shell`.
- `X-Discord-*` headers are trusted only from the `mitaroku-edge` subnet; every non-gated nginx location clears all four (`X-Discord-User-Id`, `-Email`, `-Avatar-Url`, `-Access-Level`).
- Open nginx locations (no SSO): `/email/` (rate limited with `limit_req`), `/static/`, the portal bridge. `/healthz/` is gated through nginx; the container healthcheck calls it directly.
- `client_max_body_size 20m;` only on `settings/import/start/`.
- Every `git push` and PR needs the owner's confirmation. The owner approved the push and PR of plan 6 for the mitaroku repository on 2026-12-30; pushes to `infra` and `meow-elite-club-portal` need a fresh question.
- Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; PR bodies end with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- Never touch the dev database `mitaroku` in tests or smoke runs outside the pytest-managed test database; smoke runs of the image use a scratch database you create and drop.

## Review Focus

1. A request to an open path carrying a forged `X-Discord-User-Id` must not authenticate (Task 5 test renders the nginx template and checks every non-gated location clears the four headers).
2. A failed migration must stop the deploy before `web` and `worker` are touched (Task 4 test on task order and `ignore_errors`).
3. A 15 MB import upload must work with a read-only root filesystem (Task 2 smoke: `--read-only --tmpfs /tmp`).
4. A POST over `https` behind the proxy (`X-Forwarded-Proto: https`, `Origin: https://mitaroku.zelgray.work`) must pass CSRF (Task 1 test).
5. Exactly one `worker` container (two would poll Telegram twice): Task 4 test asserts a single worker task and no `scale`/loop.
6. A template that references a static file missing from the manifest must fail the suite, not production (Task 1 test).

---

## File Structure

mitaroku repository (branch `feat/production-deploy`):

- `sources/requirements.txt` (modify), `sources/mitaroku/settings.py` (modify): WhiteNoise, manifest storage, proxy header.
- `sources/Dockerfile`, `sources/entrypoint.sh`, `sources/.dockerignore`, `.hadolint.yaml` (create).
- `.github/workflows/{hadolint,ansible-lint,yamllint,shellcheck,docker-build}.yml`, `.yamllint`, `.ansible-lint`, `.github/dependabot.yml` (modify).
- `ansible/ansible.cfg`, `ansible/inventories/zelgray.work/{hosts.yml,group_vars/all.yml}`, `ansible/playbooks/deploy.yml`, `ansible/playbooks/pre_tasks/infisical.yml`, `ansible/roles/mitaroku/{defaults,tasks,handlers,templates}/…`, `ansible/roles/mitaroku/README.md` (create).
- `tests/test_production_settings.py`, `tests/test_static_manifest.py`, `tests/test_deploy_role.py` (create).
- `README.md`, parent spec section 12/13 (modify).

Other repositories: `infra` (Task 7), `meow-elite-club-portal` (Task 8).

---

### Task 1: Production settings and dependencies

**Files:**
- Modify: `sources/requirements.txt`, `sources/mitaroku/settings.py`
- Modify: `tests/conftest.py` (static storage for the rest of the suite)
- Create: `tests/test_production_settings.py`, `tests/test_static_manifest.py`

**Interfaces:**
- Produces: `STORAGES['staticfiles']` is `whitenoise.storage.CompressedManifestStaticFilesStorage` unless `DEBUG`; `WhiteNoiseMiddleware` sits right after `SecurityMiddleware` in `middleware_for()` for both modes; `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`; `gunicorn` and `whitenoise` pinned in requirements. `tests/conftest.py` forces the plain `django.contrib.staticfiles.storage.StaticFilesStorage` for every test except those marked `manifest` (the marker is registered in `pyproject.toml`).

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_production_settings.py`: `test_whitenoise_follows_security_middleware` (for `middleware_for('portal')` and `('local')`, the item after `django.middleware.security.SecurityMiddleware` is `whitenoise.middleware.WhiteNoiseMiddleware`); `test_proxy_ssl_header_is_set`; `test_post_behind_proxy_passes_csrf`: with `override_settings(CSRF_TRUSTED_ORIGINS=['https://mitaroku.zelgray.work'], ALLOWED_HOSTS=['mitaroku.zelgray.work'])` and a Django `Client(enforce_csrf_checks=True)`, a POST to `/settings/email/` carrying `HTTP_X_FORWARDED_PROTO='https'`, `HTTP_HOST='mitaroku.zelgray.work'`, `HTTP_ORIGIN='https://mitaroku.zelgray.work'`, the portal headers of `portal_headers` and the CSRF token from a prior GET must not answer 403.
  - `tests/test_static_manifest.py` (marked `manifest`): `test_every_static_reference_is_in_the_manifest` runs `collectstatic --noinput` into `tmp_path` with `override_settings(STATIC_ROOT=tmp_path, STORAGES=<manifest storage>)`, then renders the shell pages (`/`, `/settings/`, the import and export pages) for the signed-in `alice` and asserts status 200 (a missing manifest entry raises `ValueError`).
- [ ] **Step 2: Run them; expect FAIL** (`pytest tests/test_production_settings.py tests/test_static_manifest.py -q`: middleware not found, manifest storage not configured).
- [ ] **Step 3: Implement.** Pin `gunicorn` and `whitenoise` to the latest versions into `sources/requirements.txt` (alphabetical with the others). In `settings.py` add the middleware, `SECURE_PROXY_SSL_HEADER`, and `STORAGES` (the default file storage stays Django's; `staticfiles` switches on `DEBUG`). Update the `STATIC_ROOT` comment (it is no longer deferred). Register the `manifest` marker; add the autouse override in `tests/conftest.py` that skips marked tests.
- [ ] **Step 4: Run the whole suite; expect all green** (`pytest -q`), then `ruff check` and `ruff format --check`.
- [ ] **Step 5: Commit** `feat: serve static files with WhiteNoise and trust the proxy scheme`.

### Task 2: Docker image and entrypoint

**Files:**
- Create: `sources/Dockerfile`, `sources/entrypoint.sh`, `sources/.dockerignore`, `.hadolint.yaml`

**Interfaces:**
- Consumes: Task 1 settings. Build context is `sources/` (the role rsyncs that directory, like `hotline-listing`).
- Produces: image `mitaroku:local`, user uid/gid `10001`, `EXPOSE 8870`. `entrypoint.sh <mode>`: `web` runs `gunicorn mitaroku.wsgi:application --bind 0.0.0.0:8870 --workers 2`; `worker` runs `python manage.py run_huey --workers 2`; `migrate` runs `python manage.py migrate --noinput`; `refresh-mapping` runs `python manage.py refresh_mapping`; any other mode exits 2 with a message. Config is read from `/app/config.yaml` (`MITAROKU_CONFIG` default path set in the image `ENV`). `STATIC_ROOT` resolves outside the code directory in the image and is readable by uid 10001.

- [ ] **Step 1: Write the Dockerfile** on `python:3.12-slim` (like the neighbours): install `gettext` and `tzdata` for the build, `pip install --no-cache-dir -r requirements.txt` (pip left unpinned with the same `hadolint ignore=DL3013` comment as `hotline-listing`), copy the code, run `compilemessages` and `collectstatic --noinput` in one `RUN` with dummy build-only values for `MITAROKU_SECRET_KEY` and `MITAROKU_DATABASE__PASSWORD` set inline for that command only (not `ENV`), then remove `gettext` in the same layer; keep `tzdata`. Create the numeric user, `USER 10001`, `PYTHONUNBUFFERED=1`. Write `entrypoint.sh` (`#!/bin/sh`, `set -e`, `exec` the command) and make it executable. `.dockerignore` excludes `__pycache__`, `*.pyc`, `.venv`, `config.yaml`, `staticfiles`, tests.
- [ ] **Step 2: Lint.** `hadolint sources/Dockerfile` (run through `docker run --rm -i hadolint/hadolint < sources/Dockerfile` if not installed) and `shellcheck sources/entrypoint.sh`; expect no findings. `.hadolint.yaml` ignores only what the Dockerfile comments justify.
- [ ] **Step 3: Build.** `docker build -t mitaroku:local sources/`; expect success. `docker history --no-trunc mitaroku:local | grep -c -i 'tmdb\|bot_token\|SMTP'` expects `0`.
- [ ] **Step 4: Smoke on a scratch database** (never the dev database): create `mitaroku_smoke` in the dev Postgres container (`docker exec mitaroku-postgres-1 psql -U mitaroku -d postgres -c 'CREATE DATABASE mitaroku_smoke'`); write a throwaway `config.yaml` in the scratchpad (portal mode, `trusted_proxies: ['127.0.0.1/32']`, database host `host.docker.internal` or the host network address, Redis on port 56379 db 8); run `entrypoint.sh migrate`, then `web` with `--read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m`; expect: `/healthz/` answers 200 from inside the container; a static file under `/static/` answers 200 with a long `Cache-Control`; a 15 MB multipart POST to `/settings/import/start/` with portal headers and a valid CSRF token is refused with the app's own validation message (not 500, not a disk error) when the file is not a valid export. Drop `mitaroku_smoke` and flush Redis db 8 afterwards. Do not use the real `yamtrack.csv`.
- [ ] **Step 5: Commit** `build: add the production Docker image`.

### Task 3: CI workflows and lint configs

**Files:**
- Create: `.github/workflows/{hadolint,ansible-lint,yamllint,shellcheck,docker-build}.yml`, `.yamllint`, `.ansible-lint`
- Modify: `.github/dependabot.yml`

**Interfaces:**
- Consumes: Task 2 files. Copy the four lint workflows from `hotline-listing/.github/workflows/` (same pinned action SHAs), `.yamllint` and `.ansible-lint` from that repository. `docker-build.yml` runs on pull requests touching `sources/**`, builds `sources/Dockerfile` without pushing, and checks `docker run --rm mitaroku:ci /app/entrypoint.sh nonsense` exits 2.

- [ ] **Step 1:** Create the files. In `.yamllint` add `.venv/` and `.github/workflows/codeql.yml` to `ignore`; keep `ruff` out of scope. In `dependabot.yml` add a `docker` ecosystem entry for `/sources` and, if the `pip` entry does not cover `/sources/requirements.txt`, a `pip` entry for `/sources`, in the existing weekly grouped style.
- [ ] **Step 2: Run the linters locally:** `yamllint -c .yamllint .` and `shellcheck sources/entrypoint.sh` pass (the Ansible lint runs in Task 4/5 when `ansible/` exists).
- [ ] **Step 3: Commit** `ci: lint the Dockerfile, shell and YAML, and build the image on pull requests`.

### Task 4: Ansible skeleton and the deploy role

**Files:**
- Create: `ansible/ansible.cfg`, `ansible/inventories/zelgray.work/{hosts.yml,group_vars/all.yml}`, `ansible/playbooks/deploy.yml`, `ansible/playbooks/pre_tasks/infisical.yml`, `ansible/roles/mitaroku/{defaults/main.yml,tasks/main.yml,handlers/main.yml,templates/config.yaml.j2,README.md}`
- Test: `tests/test_deploy_role.py`

**Interfaces:**
- Consumes: Task 2 image and entrypoint modes; the `hotline-listing` files are the template (same `ansible.cfg`, `hosts.yml` host `zelgray.work`, `pre_tasks/infisical.yml` without the Cloudflare lookups, which this role does not need). Infisical secrets read: `mitaroku-db-password`, `mitaroku-secret-key`, `mitaroku-redis-password`, `mitaroku-tmdb-token`, `mailcow-mailbox-password-noreply` (SMTP), and optionally `mitaroku-telegram-bot-token` (used only when `mitaroku_telegram_bot_username` is set).
- Produces: role variables with the `mitaroku_` prefix: `mitaroku_domain: mitaroku.zelgray.work`, `mitaroku_http_port: 8870`, `mitaroku_edge_network: mitaroku-edge`, `mitaroku_web_edge_alias: mitaroku-web-edge`, `mitaroku_data_dir: "{{ docker_volumes_directory }}/mitaroku"`, `mitaroku_redis_container_name: mitaroku-redis`, `mitaroku_container_uid: 10001`, `mitaroku_tmpfs: ['/tmp:rw,noexec,nosuid,size=64m']`, `mitaroku_service_slug: mitaroku`. The rendered config has `auth.mode: portal`, `auth.trusted_proxies: [<edge subnet>]`, `allowed_hosts: [mitaroku_domain]`, `csrf_trusted_origins: ['https://mitaroku.zelgray.work']`, `public_url`, database (host `postgresql`, name and user `mitaroku`), redis (host `mitaroku-redis`), providers, email (host `mail.zelgray.work`, port 587, STARTTLS, from `noreply@zelgray.work`), telegram only when a bot username is set.

- [ ] **Step 1: Write `tests/test_deploy_role.py`** (pure `yaml` + `jinja2`, no Ansible run): `test_migration_runs_before_web_and_worker` (in `tasks/main.yml` the migrate task's index is lower than the web and worker tasks'; it has no `ignore_errors` and no `failed_when`); `test_single_worker_task` (exactly one task deploys a container named from `mitaroku_worker_container_name`; no `loop`, `with_items` or `scale` on it); `test_tmpfs_holds_the_import_limit` (size in `mitaroku_tmpfs` at least 32m); `test_every_yaml_file_has_markers` (each `ansible/**/*.yml` starts with `---` and ends with `...` and a newline); `test_config_template_renders` (render `config.yaml.j2` with sample values, parse it as YAML, and pass it through `mitaroku.config.Settings`-validation by loading with `MITAROKU_CONFIG` pointed at the rendered file: no `ValidationError`, `auth.mode == 'portal'`).
- [ ] **Step 2: Run; expect FAIL** (files missing).
- [ ] **Step 3: Implement the role** in this order: load Infisical secrets (pre-task); create the data directory; deploy `mitaroku-redis` (image `redis:<latest alpine>` pinned with a `# renovate` comment like `yamtrack`; `--requirepass`, `maxmemory 512mb`, `maxmemory-policy volatile-lru` (the provider cache shares this Redis, see the design doc), AOF on, data volume, network `active` only, a healthcheck); look up the edge network with `docker_network_info` and fail with a clear message if it is missing (infra creates it, Task 7), then take its subnet; rsync `sources/` and build the image (`force_source: true` on every run: tying it to the rsync result would skip a build that failed on the previous run and deploy the old image; the layer cache keeps an unchanged build cheap); render `config.yaml` (0600, owned by uid 10001, `no_log: true`); run the one-off migrate container (`detach: false`, `cleanup: true`, same mounts and networks as web, `auto_remove`), which fails the play on a non-zero exit; deploy `web` (networks `active` and the edge network with the alias, read-only root, the tmpfs, `cap_drop: ALL`, `no-new-privileges`, restart policy, journald log driver, `monitoring.critical` label, a healthcheck running `python -c` against `http://127.0.0.1:8870/healthz/`); deploy `worker` (same image, mode `worker`, `active` only, same hardening); then a non-fatal `refresh-mapping` run (one-off container, `failed_when: false`, followed by a `debug` warning when it failed). Restart `web` and `worker` when the config file changed (single-file bind mount, as in `hotline-listing`). README of the role documents variables and the first-run steps.
- [ ] **Step 4: Run the tests; expect PASS.** `cd ansible && ansible-lint .` (after `ansible-galaxy install -r ../requirements.yml`) and `yamllint -c ../.yamllint .` clean; `ansible-playbook playbooks/deploy.yml --syntax-check -i inventories/zelgray.work` passes.
- [ ] **Step 5: Commit** `feat(deploy): Ansible role that builds and runs web, worker and Redis`.

### Task 5: nginx, the portal gate and registration

**Files:**
- Create: `ansible/roles/mitaroku/tasks/nginx.yml`, `ansible/roles/mitaroku/templates/{nginx-location.conf.j2,nginx-http.conf.j2}`
- Modify: `ansible/roles/mitaroku/{defaults/main.yml,tasks/main.yml,handlers/main.yml}`, `tests/test_deploy_role.py`

**Interfaces:**
- Consumes: Task 4 variables and the `hotline-listing` templates (`nginx-location.conf.j2`: the resolver and variable pattern, `/internal/zw-auth`, `/internal/bridge`, `@zw_login`, the registration task, the `Reload nginx` handler). The portal container name and port, `meow_elite_club_portal_*`, and `meow_elite_club_portal_service_registration_token` come from inventory `group_vars` copied from `hotline-listing`.
- Produces: `custom-locations/mitaroku.conf` for the domain with, in order: gated `location /` (auth_request, the four `auth_request_set` lines, the four `proxy_set_header X-Discord-*` from them, `proxy_pass` to `http://<mitaroku_web_edge_alias>:8870` via the variable pattern); `location = /settings/import/start/` with `client_max_body_size 20m` and the same gate; open `location /email/` (rate limited with `limit_req zone=mitaroku_email burst=10 nodelay; limit_req_status 429;`) and `location /static/`, both clearing the four headers; the `/internal/*` and `@zw_login` locations; `Host`, `X-Real-IP` (`$client_real_ip`), `X-Forwarded-For`, `X-Forwarded-Proto` on every proxied location. `nginx-http.conf.j2` (written to `custom-upstream/mitaroku-http.conf`, http context) holds `limit_req_zone $client_real_ip zone=mitaroku_email:1m rate=30r/m;`. The service is registered with the portal (`slug: mitaroku`, `url: https://mitaroku.zelgray.work/`).

- [ ] **Step 1: Write the failing tests** in `tests/test_deploy_role.py`: `test_nginx_template_clears_headers_outside_the_gate` renders `nginx-location.conf.j2` with sample variables, splits it into `location` blocks, and asserts every block without `auth_request /internal/zw-auth;` that has a `proxy_pass` contains all four `proxy_set_header X-Discord-… "";` lines; `test_import_start_has_the_upload_limit` (the block for `/settings/import/start/` holds `client_max_body_size 20m;` and no other block does); `test_email_is_rate_limited_and_zone_is_http_level` (the `/email/` block has `limit_req`; the `limit_req_zone` line is only in `nginx-http.conf.j2`); `test_healthz_has_no_open_location` (no block matches `/healthz/` without the gate).
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** the two templates, `nginx.yml` (deploy both files, notify `Reload nginx`, register with the portal behind `no_log`), and import `nginx.yml` from `main.yml` with the tags `mitaroku` and `mitaroku-nginx`. Validate the rendered config syntax: `docker run --rm -v <rendered>:/etc/nginx/conf.d/x.conf:ro nginx:stable nginx -t` is not possible without the shared includes, so instead run `nginx -t` on a throwaway config that defines `$client_real_ip`, the resolver and stub upstream names around the rendered snippet; record the command in the role README.
- [ ] **Step 4: Run the tests and lint; expect PASS** (`pytest tests/test_deploy_role.py`, `ansible-lint`, `yamllint`).
- [ ] **Step 5: Commit** `feat(deploy): nginx gate, open paths with cleared headers, rate-limited unsubscribe`.

### Task 6: Documentation

**Files:**
- Modify: `README.md`, `docs/superpowers/specs/2026-10-09-mitaroku-requirements-design.md` (sections 12 and 13), `docs/superpowers/specs/2026-12-30-plan-6-production-deploy-design.md`
- Create: none

- [ ] **Step 1:** Add a "Deployment" section to the README: the architecture in a paragraph, the one-time steps of the design's section 8 (secrets list with names, infra and portal changes, the Semaphore template `mitaroku` with a 5-minute polling schedule whose `repository_id` is this repository, the first deploy, the import), the manual deploy command `ansible-playbook -i inventories/zelgray.work playbooks/deploy.yml`, and a note that `/healthz/` is internal only. Remove the "serving `/static/` is deferred to plan 6" sentence.
- [ ] **Step 2:** In the parent spec, section 12: state the final shape (subdomain, WhiteNoise, own Redis in the role, `mitaroku-edge` network); in section 13 replace "Subdomain or subpath." with "Decided: subdomain."
- [ ] **Step 3:** In the design document, record the one deviation: the dedicated Redis is a container deployed by the mitaroku role (as `yamtrack` does), not a second run of infra's `redis` role, because that role's variables are inventory-global.
- [ ] **Step 4:** `pytest -q` (docs do not break tests) and `pre-commit run --all-files` pass.
- [ ] **Step 5: Commit** `docs: describe the production deployment`.

### Task 7: infra changes (separate repository, own branch and PR)

Work in `~/PycharmProjects/infra` on a new branch `feat/mitaroku-deploy`; read its `CLAUDE.md` first and follow its conventions. Do not push; the controller asks the owner.

**Files:**
- Modify: `ansible/inventories/zelgray.work/group_vars/all.yml`, `ansible/roles/docker/tasks/main.yml` (or the docker role defaults), `PROJECTS_DEPLOY.md`

**Interfaces:**
- Produces: `host_domains` entry `mitaroku.zelgray.work` (same shape as `hotline-listing.zelgray.work`, `external: true` because the service role supplies the locations); a `mitaroku-edge` Docker network created by the `docker` role on the VDS inventory (a variable list of extra networks, default empty, so no other host changes); `nginx_networks` for the VDS inventory lists `active` and `mitaroku-edge`; `postgresql_users` entry `{name: mitaroku, password: <infisical 'mitaroku-db-password'>, db: mitaroku}`; a row for `mitaroku` in `PROJECTS_DEPLOY.md` in both tables. DNS needs no change (the zone has a wildcard).

- [ ] **Step 1:** Make the changes. Check that the `backup` role covers the new database (read how it selects databases) and, if it lists them, add `mitaroku`.
- [ ] **Step 2:** Verify: `yamllint` and `ansible-lint` as the repository's pre-commit does (`pre-commit run --all-files`); `ansible-playbook --syntax-check` for the `docker`, `nginx` and `postgresql` playbooks with the VDS inventory.
- [ ] **Step 3: Commit** `feat: prepare the VDS for mitaroku (domain, edge network, database)`.

### Task 8: portal allowlist (separate repository, own branch and PR)

Work in `~/PycharmProjects/meow-elite-club-portal` on `feat/gate-mitaroku`. Do not push.

**Files:**
- Modify: `ansible/inventories/zelgray.work/group_vars/all.yml`

- [ ] **Step 1:** Add `mitaroku.zelgray.work` to `meow_elite_club_portal_gated_domains` (same comma-separated style, keep the line's other domains unchanged).
- [ ] **Step 2:** Verify with the repository's pre-commit and its tests if the change touches code paths (it should not).
- [ ] **Step 3: Commit** `feat: gate mitaroku.zelgray.work through the portal`.

### Task 9: First deploy (runbook, done with the owner, not by a subagent)

- [ ] The owner creates the Infisical secrets named in Task 4 (database password, secret key, Redis password, TMDB token; the SMTP secret already exists).
- [ ] The owner approves and merges the `infra` and portal PRs, then runs the `infra` playbooks that apply them (docker network, postgresql, nginx, certbot/domains) and the portal deploy.
- [ ] The owner creates the Semaphore template `mitaroku` and its polling schedule.
- [ ] Merge the mitaroku PR; Semaphore deploys. Check: the containers are healthy (`docker ps`), the site asks for the portal login, a signed-in page loads with CSS, `/healthz/` through nginx is gated, a forged `X-Discord-User-Id` on `/static/` and on `/email/` logs nobody in, a small import runs to completion, `refresh_mapping` filled the table.
- [ ] Then the owner imports the real Yamtrack file from the Import page.
