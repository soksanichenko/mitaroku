# mitaroku

Builds the mitaroku Docker image on the target host and runs it as three containers: `web` (gunicorn), a single `worker` (Huey, which also runs the Telegram poll) and a dedicated Redis. nginx and the SSO portal registration are added by a later change and are not part of this role yet.

## What it does

1. Creates the data directory `{{ mitaroku_data_dir }}`.
2. Deploys `mitaroku-redis`: a mounted `redis.conf` (password, `maxmemory 128mb`, `noeviction`, AOF on), data in `{{ mitaroku_data_dir }}/redis` owned by uid 999, a healthcheck, on the shared `active` network only.
3. Looks up the edge network `{{ mitaroku_edge_network }}` and **fails with a clear message when it does not exist** — the infra repository creates it. Its IPv4 subnet becomes `auth.trusted_proxies`.
4. Syncs `sources/` to `{{ mitaroku_data_dir }}/src/` and builds `{{ mitaroku_image }}` (forced only when the sources changed).
5. Templates `config.yaml` (mode 0600, owned by uid `{{ mitaroku_container_uid }}`; every secret is JSON-quoted).
6. Runs the one-off migration container. The module fails the task on a non-zero exit, so a failed migration stops the play and the old `web` and `worker` stay up.
7. Deploys `web` (networks `active` and the edge network with the alias `{{ mitaroku_web_edge_alias }}`, a healthcheck on `/healthz/`) and `worker` (`active` only). Both are read-only, run as a non-root uid with `cap_drop: ALL` and `no-new-privileges`, log to journald and carry `monitoring.critical`. They restart when `config.yaml` changes.
8. Runs `refresh-mapping` once. It is non-fatal: a failure prints a warning and the deploy goes on.

## Secrets (Infisical, `/hosts/zelgray-work`)

Read in the inventory `group_vars/all.yml`, never in the role:

| Infisical name | Variable | Notes |
|---|---|---|
| `mitaroku-db-password` | `mitaroku_db_password` | Password of the `mitaroku` PostgreSQL user (infra creates user and database) |
| `mitaroku-secret-key` | `mitaroku_secret_key` | Django secret key |
| `mitaroku-redis-password` | `mitaroku_redis_password` | `requirepass` of `mitaroku-redis` |
| `mitaroku-tmdb-token` | `mitaroku_tmdb_token` | TMDB read access token |
| `mailcow-mailbox-password-noreply` | `mitaroku_smtp_password` | Shared `noreply@zelgray.work` mailbox |
| `mitaroku-telegram-bot-token` | `mitaroku_telegram_bot_token` | Read only when `mitaroku_telegram_bot_username` is set |

## Variables

| Variable | Default | Description |
|---|---|---|
| `mitaroku_domain` | *(inventory)* `mitaroku.zelgray.work` | Public host name: `allowed_hosts`, `csrf_trusted_origins`, `public_url` |
| `mitaroku_service_slug` | `mitaroku` | Slug the service is registered under in the portal (used by the nginx part) |
| `mitaroku_http_port` | `8870` | Port gunicorn listens on inside the container |
| `mitaroku_data_dir` | `{{ docker_volumes_directory }}/mitaroku` | Data, config and build directory |
| `mitaroku_web_container_name` | `mitaroku-web` | |
| `mitaroku_worker_container_name` | `mitaroku-worker` | There is exactly one worker; never scale it |
| `mitaroku_migrate_container_name` | `mitaroku-migrate` | One-off migration container |
| `mitaroku_mapping_container_name` | `mitaroku-refresh-mapping` | One-off mapping container |
| `mitaroku_image` | `mitaroku:local` | Image built on the host |
| `mitaroku_local_source_dir` | `{{ playbook_dir }}/../..` | Project root on the controller |
| `mitaroku_redis_container_name` | `mitaroku-redis` | |
| `mitaroku_redis_image` | `redis:8.12.2-alpine` | Pinned; Renovate keeps it current |
| `mitaroku_redis_maxmemory` | `128mb` | Redis memory cap (the policy is always `noeviction`) |
| `mitaroku_edge_network` | `mitaroku-edge` | Network shared by nginx and `web`; created by infra |
| `mitaroku_web_edge_alias` | `mitaroku-web-edge` | Name nginx uses to reach `web` on the edge network |
| `mitaroku_container_uid` | `10001` | uid of the app user in the image; owns `config.yaml` |
| `mitaroku_tmpfs` | `['/tmp:rw,noexec,nosuid,size=64m']` | Must hold the 20 MB import upload |
| `mitaroku_db_host` / `_name` / `_user` | `postgresql` / `mitaroku` / `mitaroku` | PostgreSQL connection |
| `mitaroku_smtp_host` / `_port` / `_username` / `_from` | `mail.zelgray.work` / `587` / `noreply@zelgray.work` / `noreply@zelgray.work` | Outgoing mail, STARTTLS |
| `mitaroku_telegram_bot_username` | `''` | Empty keeps Telegram off |

## Tags

| Tag | Effect |
|---|---|
| `mitaroku` | Run all tasks |

## Usage

```bash
cd ansible
ansible-galaxy install -r ../requirements.yml
ansible-playbook -i inventories/zelgray.work playbooks/deploy.yml
```

Force the containers to be recreated: `-e docker_force_recreate=true`.

## First run

1. Create the Infisical entries above and deploy infra (database, `mitaroku-edge` network) first.
2. Run the playbook. The migration runs before `web` and `worker` are touched.
3. Check the health of the containers: `docker inspect --format '{{.State.Health.Status}}' mitaroku-web mitaroku-redis` (the web check calls `/healthz/` with `Host: mitaroku.zelgray.work`; a request with any other host is refused with 400 by `ALLOWED_HOSTS`).
4. If the `refresh-mapping` warning appeared, run the playbook again once the network is up; only anime imports depend on the mapping.
