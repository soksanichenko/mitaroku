# mitaroku

Builds the mitaroku Docker image on the target host and runs it as three containers: `web` (gunicorn, 2 workers with 4 threads each), a single `worker` (Huey, which also runs the Telegram poll) and a dedicated Redis. It also wires the site into the shared nginx behind the Discord SSO portal and registers it with the portal.

## What it does

1. Checks that `mitaroku_domain` is set, then creates the data directory `{{ mitaroku_data_dir }}`.
2. Deploys `mitaroku-redis`: a mounted `redis.conf` (password, `maxmemory 512mb`, `maxmemory-policy volatile-lru`, AOF on; the provider cache, whose keys all have a TTL, shares this Redis with the Huey queue and the Telegram poll offset, which have none, so only the cache is ever evicted), data in `{{ mitaroku_data_dir }}/redis` owned by uid 999, run as that uid (`user: 999:999`) with `cap_drop: ALL`, `no-new-privileges` and a read-only root filesystem (Redis writes only to the `/data` mount, so no tmpfs is needed), a healthcheck, on the shared `active` network only. A label with the checksum of `redis.conf` recreates the container when an earlier run failed before restarting it.
3. Looks up the edge network `{{ mitaroku_edge_network }}` and **fails with a clear message when it does not exist** — the infra repository creates it. Its IPv4 subnet becomes `auth.trusted_proxies`.
4. Syncs `sources/` to `{{ mitaroku_data_dir }}/src/` and builds `{{ mitaroku_image }}` (forced on every run: tying the build to the rsync result would skip a build that failed on the previous run and deploy the old image; the layer cache keeps an unchanged build cheap).
5. Templates `config.yaml` (mode 0600, owned by uid `{{ mitaroku_container_uid }}`; every secret is JSON-quoted).
6. Runs the one-off migration container (always recreated, so a stopped container left by an interrupted run cannot skip the migration). The module fails the task on a non-zero exit, so a failed migration stops the play and the old `web` and `worker` stay up.
7. Deploys `web` (networks `active` and the edge network with the alias `{{ mitaroku_web_edge_alias }}`, a healthcheck on `/healthz/`) and `worker` (`active` only; `stop_timeout` `{{ mitaroku_worker_stop_timeout }}` s, and the entrypoint makes SIGTERM Huey's graceful signal, so a deploy lets a running import chunk finish). Both are read-only, run as a non-root uid with `cap_drop: ALL` and `no-new-privileges`, log to journald and carry `monitoring.critical`. They restart when `config.yaml` changes, and each carries a label with its checksum, so a run that failed before the restart recreates them on the next run.
8. Runs `refresh-mapping` on every deploy. It always downloads and upserts the dataset, even when the table is filled. It is non-fatal: a failure prints a warning and the deploy goes on.
9. Writes two files for the shared nginx and reloads it (see [nginx and the portal](#nginx-and-the-portal)), then registers the service with the portal.

## nginx and the portal

The domain (`{{ mitaroku_domain }}`) must already be in infra's `host_domains` and in the portal's `gated_domains`: infra's nginx role creates the server block, the `{{ mitaroku_domain }}-custom-locations/` directory and `custom-upstream/`. This role only writes into them.

| File on the host | Template | Content |
|---|---|---|
| `custom-upstream/mitaroku-http.conf` (http level) | `nginx-http.conf.j2` | `limit_req_zone ... zone=mitaroku_email:1m rate=30r/m` |
| `{{ mitaroku_domain }}-custom-locations/mitaroku.conf` (server level) | `nginx-location.conf.j2` | the locations below |

| Location | Gate | Notes |
|---|---|---|
| `/` | portal | Everything, including `/healthz/` (it names the failing dependency, so it is not open) |
| `= /settings/import/start/` | portal | The only app path with `client_max_body_size 20m` (the rest of the server block is `1m`, set in the file, whatever infra's http-level value is) |
| `/email/` | open | One-click unsubscribe and confirmation (signed token); `limit_req` 30 r/min per client, burst 10, status 429 |
| `/static/` | open | Assets |
| `= /internal/zw-auth`, `= /internal/bridge`, `@zw_login` | | The portal's auth subrequest, ticket bridge and login redirect (as in the neighbouring services) |

- `= /internal/zw-auth` also has `client_max_body_size 20m`: nginx applies the limit to the auth subrequest, which carries the original `Content-Length`, so without it the import upload fails with a 500 once the server-level limit is lower than the upload.
- On gated locations `X-Discord-User-Id`, `-Email`, `-Avatar-Url`, `-Display-Name` (percent-encoded UTF-8) and `-Access-Level` come from the portal's reply (`auth_request_set`). On the open locations all five are set to an empty string, which makes nginx drop them, so a client cannot supply them.
- nginx reaches `web` through `resolver 127.0.0.11` and the alias `{{ mitaroku_web_edge_alias }}` on the edge network, never through the container name: that name also resolves on the shared network, and the connection would not come from `auth.trusted_proxies`.
- `proxy_request_buffering` stays on, so a slow upload is absorbed by nginx and not by a gunicorn thread. nginx still cuts a request at 60 s (its default `proxy_read_timeout`), whatever gunicorn allows.
- The `Reload nginx` handler runs `nginx -s reload` in `{{ nginx_docker_container_name }}`.
- The registration task POSTs `slug`, `name` and `url` to `https://meow-elite.club/api/services/register` with the token from Infisical (`meow-elite-club-portal-service-registration-token`, read in the inventory). It runs with `no_log`.

### Checking the nginx snippet

`nginx -t` needs the shared includes (`$client_real_ip` and so on), so check the rendered files inside a throwaway config instead. `proxy_pass` with a variable defers DNS to request time, so this works offline. Run from the repository root with the virtualenv active:

```bash
check=$(mktemp -d)
python - "$check" <<'PY'
import sys
from pathlib import Path
import jinja2
env = jinja2.Environment(loader=jinja2.FileSystemLoader('ansible/roles/mitaroku/templates'),
                         undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
sample = dict(mitaroku_web_edge_alias='mitaroku-web-edge', mitaroku_http_port=8870,
              mitaroku_service_slug='mitaroku',
              meow_elite_club_portal_container_name='meow-elite-club-portal',
              meow_elite_club_portal_http_port=8867)
for template, name in (('nginx-http.conf.j2', 'mitaroku-http.conf'),
                       ('nginx-location.conf.j2', 'mitaroku.conf')):
    (Path(sys.argv[1]) / name).write_text(env.get_template(template).render(sample))
PY
cat > "$check/nginx.conf" <<'CONF'
events {}
http {
    map $remote_addr $client_real_ip { default $remote_addr; }
    include /check/mitaroku-http.conf;
    server {
        listen 8080;
        include /check/mitaroku.conf;
    }
}
CONF
docker run --rm -v "$check:/check:ro" --entrypoint nginx nginx:stable -t -c /check/nginx.conf
```

Expect `the configuration file /check/nginx.conf syntax is ok`.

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
| `meow-elite-club-portal-service-registration-token` | `meow_elite_club_portal_service_registration_token` | Bearer token for the portal's service registration (generated by the portal's role) |

## Variables

| Variable | Default | Description |
|---|---|---|
| `mitaroku_domain` | *(inventory)* `mitaroku.zelgray.work` | Public host name: `allowed_hosts`, `csrf_trusted_origins`, `public_url` |
| `mitaroku_service_slug` | `mitaroku` | Slug the service is registered under in the portal (also `X-Service-Slug` in the auth subrequest) |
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
| `mitaroku_redis_maxmemory` | `512mb` | Redis memory cap (the policy is always `volatile-lru`: only keys with a TTL, the provider cache, are evicted) |
| `mitaroku_worker_stop_timeout` | `120` | Seconds Docker waits after SIGTERM before killing the worker |
| `mitaroku_edge_network` | `mitaroku-edge` | Network shared by nginx and `web`; created by infra |
| `mitaroku_web_edge_alias` | `mitaroku-web-edge` | Name nginx uses to reach `web` on the edge network |
| `mitaroku_nginx_custom_locations_path` | `{{ nginx_confd_path }}/{{ mitaroku_domain }}-custom-locations` | Where `mitaroku.conf` is written (created by infra) |
| `meow_elite_club_portal_container_name` / `_http_port` | `meow-elite-club-portal` / `8867` | The portal on the shared network |
| `nginx_docker_container_name`, `nginx_confd_path`, `nginx_custom_upstream_path` | *(inventory)* | The shared nginx container and its config directories |
| `mitaroku_container_uid` | `10001` | uid of the app user in the image; owns `config.yaml` |
| `mitaroku_tmpfs` | `['/tmp:rw,noexec,nosuid,size=64m']` | Must hold the 20 MB import upload |
| `mitaroku_db_host` / `_name` / `_user` | `postgresql` / `mitaroku` / `mitaroku` | PostgreSQL connection |
| `mitaroku_smtp_host` / `_port` / `_username` / `_from` | `mail.zelgray.work` / `587` / `noreply@zelgray.work` / `noreply@zelgray.work` | Outgoing mail, STARTTLS |
| `mitaroku_telegram_bot_username` | `''` | Empty keeps Telegram off |

## Tags

| Tag | Effect |
|---|---|
| `mitaroku` | Run all tasks |
| `mitaroku-nginx` | Only the nginx files, the reload and the portal registration |

## Usage

```bash
cd ansible
ansible-galaxy install -r ../requirements.yml
ansible-playbook -i inventories/zelgray.work playbooks/deploy.yml
```

Force the containers to be recreated: `-e docker_force_recreate=true`.

## First run

1. Create the Infisical entries above and deploy infra (database, `mitaroku-edge` network) first: `playbooks/nginx-certbot.yml` (its `docker` role runs before `nginx`, so the network exists when nginx is recreated with it) and `playbooks/postgresql.yml`. A standalone `playbooks/nginx.yml` before the network exists fails with "network not found".
2. Run the playbook. The migration runs before `web` and `worker` are touched, and the service is registered with the portal.
3. In the portal's admin (`https://meow-elite.club/admin/services`) grant yourself and the intended members access to `mitaroku`. Registration only creates the service; `/auth` answers 403 until a `ServiceAccess` grant exists for the user or guild.
4. Check the health of the containers: `docker inspect --format '{{.State.Health.Status}}' mitaroku-web mitaroku-redis` (the web check calls `/healthz/` with `Host: mitaroku.zelgray.work`; a request with any other host is refused with 400 by `ALLOWED_HOSTS`).
5. If the `refresh-mapping` warning appeared, run the playbook again once the network is up; only anime imports depend on the mapping.
