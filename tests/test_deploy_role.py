"""Checks on the Ansible deploy role that need neither Ansible nor Docker.

The role is plain YAML and Jinja2, so the order of its tasks, the hardening of
the containers and the rendered ``config.yaml`` can be asserted from here.
"""

import ipaddress
import json
import os
import re
from pathlib import Path

import jinja2
import pytest
import yaml
from mitaroku.config import Settings

ANSIBLE_DIR = Path(__file__).resolve().parent.parent / 'ansible'
ROLE_DIR = ANSIBLE_DIR / 'roles' / 'mitaroku'
EDGE_SUBNET = '172.30.5.0/24'
# Characters that break an unquoted or naively quoted YAML scalar.
AWKWARD_PASSWORD = 'p: #"\'\\x{y}'
SAMPLE_VARS = {
    'playbook_dir': '/repo/ansible/playbooks',
    'docker_volumes_directory': '/opt/docker',
    'postgresql_container_name': 'postgresql',
    'nginx_confd_path': '/opt/docker/nginx/conf.d',
    'mitaroku_domain': 'mitaroku.zelgray.work',
    'mitaroku_db_password': 'db-pass',
    'mitaroku_secret_key': 'sample-secret-key',
    'mitaroku_redis_password': 'redis-pass',
    'mitaroku_tmdb_token': 'tmdb-token',
    'mitaroku_smtp_password': 'smtp-pass',
    'mitaroku_edge_subnet': EDGE_SUBNET,
}


def _load_yaml(path: Path) -> object:
    return yaml.safe_load(path.read_text())


def _flatten(tasks: list[dict]) -> list[dict]:
    """Return the tasks with the content of any ``block`` spliced in place."""
    flat: list[dict] = []
    for task in tasks:
        if 'block' in task:
            flat.extend(_flatten(task['block']))
        else:
            flat.append(task)
    return flat


def _tasks() -> list[dict]:
    return _flatten(_load_yaml(ROLE_DIR / 'tasks' / 'main.yml'))


def _container_args(task: dict) -> dict:
    return task.get('community.docker.docker_container', {})


def _container_tasks() -> list[tuple[int, dict]]:
    return [(i, t) for i, t in enumerate(_tasks()) if _container_args(t)]


def _task_named(container_name_var: str) -> tuple[int, dict]:
    """Find the one task whose container ``name`` is the given role variable."""
    wanted = '{{ ' + container_name_var + ' }}'
    found = [
        (i, t) for i, t in _container_tasks() if _container_args(t)['name'] == wanted
    ]
    assert len(found) == 1, f'expected one task for {container_name_var}'
    return found[0]


def _migrate_task() -> tuple[int, dict]:
    found = [
        (i, t)
        for i, t in _container_tasks()
        if _container_args(t)['command'] == 'migrate'
    ]
    assert len(found) == 1
    return found[0]


def _defaults() -> dict:
    """Return the role defaults with their own Jinja references resolved."""
    values = {**_load_yaml(ROLE_DIR / 'defaults' / 'main.yml'), **SAMPLE_VARS}
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    for _ in range(5):
        values = {
            key: env.from_string(value).render(values)
            if isinstance(value, str) and '{{' in value
            else value
            for key, value in values.items()
        }
    return values


def _render_config(**overrides: object) -> str:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(ROLE_DIR / 'templates'),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
    )
    return env.get_template('config.yaml.j2').render({**_defaults(), **overrides})


def _load_settings(tmp_path: Path, monkeypatch, text: str) -> Settings:
    """Load ``Settings`` from rendered text the way ``load_settings`` does."""
    config_file = tmp_path / 'config.yaml'
    config_file.write_text(text)
    for name in [n for n in os.environ if n.startswith('MITAROKU_')]:
        monkeypatch.delenv(name)
    monkeypatch.setenv('MITAROKU_CONFIG', str(config_file))
    return Settings()


def test_migration_runs_before_web_and_worker():
    migrate_index, migrate = _migrate_task()
    web_index, _ = _task_named('mitaroku_web_container_name')
    worker_index, _ = _task_named('mitaroku_worker_container_name')
    assert migrate_index < web_index
    assert migrate_index < worker_index
    # The module itself fails the play on a non-zero exit when it does not detach.
    assert _container_args(migrate)['detach'] is False
    assert 'ignore_errors' not in migrate
    assert 'failed_when' not in migrate


def test_single_worker_task():
    # No other task may start the worker under a different container name.
    assert [
        t for _, t in _container_tasks() if _container_args(t)['command'] == 'worker'
    ] == [_task_named('mitaroku_worker_container_name')[1]]
    _, worker = _task_named('mitaroku_worker_container_name')
    for key in ('loop', 'with_items', 'with_sequence', 'scale'):
        assert key not in worker
        assert key not in _container_args(worker)
    assert _container_args(worker)['command'] == 'worker'


def test_tmpfs_holds_the_import_limit():
    (entry,) = _defaults()['mitaroku_tmpfs']
    match = re.search(r'size=(\d+)m', entry)
    assert match, 'the tmpfs must set a size in megabytes'
    assert int(match.group(1)) >= 32


@pytest.mark.parametrize('name', ['web', 'worker'])
def test_app_containers_are_hardened(name):
    _, task = _task_named(f'mitaroku_{name}_container_name')
    args = _container_args(task)
    assert args['read_only'] is True
    assert args['cap_drop'] == '{{ mitaroku_cap_drop }}'
    assert args['security_opts'] == '{{ mitaroku_security_opts }}'
    assert args['tmpfs'] == '{{ mitaroku_tmpfs }}'
    assert args['log_driver'] == 'journald'
    assert _defaults()['mitaroku_cap_drop'] == ['ALL']
    assert 'no-new-privileges:true' in _defaults()['mitaroku_security_opts']


def test_web_is_the_only_container_on_the_edge_network():
    _, web = _task_named('mitaroku_web_container_name')
    _, worker = _task_named('mitaroku_worker_container_name')
    web_networks = [n['name'] for n in _container_args(web)['networks']]
    worker_networks = [n['name'] for n in _container_args(worker)['networks']]
    assert '{{ mitaroku_edge_network }}' in web_networks
    assert '{{ mitaroku_edge_network }}' not in worker_networks


def test_every_yaml_file_has_markers():
    files = sorted(ANSIBLE_DIR.rglob('*.yml'))
    assert files, 'no YAML files under ansible/'
    for path in files:
        text = path.read_text()
        assert text.startswith('---\n'), f'{path} must start with ---'
        assert text.endswith('\n...\n'), f'{path} must end with ... and a newline'


def test_config_template_renders(tmp_path, monkeypatch):
    rendered = _render_config()
    assert isinstance(yaml.safe_load(rendered), dict)
    settings = _load_settings(tmp_path, monkeypatch, rendered)
    assert settings.auth.mode == 'portal'
    assert settings.auth.trusted_proxies == [EDGE_SUBNET]
    assert ipaddress.ip_network(settings.auth.trusted_proxies[0])
    assert settings.allowed_hosts == ['mitaroku.zelgray.work']
    assert settings.csrf_trusted_origins == ['https://mitaroku.zelgray.work']
    assert settings.public_url == 'https://mitaroku.zelgray.work'
    assert settings.debug is False
    assert settings.huey_immediate is False
    assert settings.database.host == 'postgresql'
    assert settings.database.name == 'mitaroku'
    assert settings.database.user == 'mitaroku'
    assert settings.redis.host == 'mitaroku-redis'
    assert settings.email.host == 'mail.zelgray.work'
    assert settings.email.port == 587
    assert settings.email.starttls is True
    assert settings.email.from_address == 'noreply@zelgray.work'


def test_secrets_with_awkward_characters_round_trip(tmp_path, monkeypatch):
    rendered = _render_config(
        mitaroku_db_password=AWKWARD_PASSWORD,
        mitaroku_secret_key=AWKWARD_PASSWORD,
        mitaroku_redis_password=AWKWARD_PASSWORD,
        mitaroku_tmdb_token=AWKWARD_PASSWORD,
        mitaroku_smtp_password=AWKWARD_PASSWORD,
    )
    settings = _load_settings(tmp_path, monkeypatch, rendered)
    assert settings.database.password.get_secret_value() == AWKWARD_PASSWORD
    assert settings.secret_key.get_secret_value() == AWKWARD_PASSWORD
    assert settings.redis.password.get_secret_value() == AWKWARD_PASSWORD
    assert settings.providers.tmdb_token.get_secret_value() == AWKWARD_PASSWORD
    assert settings.email.password.get_secret_value() == AWKWARD_PASSWORD


def test_telegram_is_off_without_a_bot_username(tmp_path, monkeypatch):
    # StrictUndefined: touching the (absent) token variable would raise.
    rendered = _render_config(mitaroku_telegram_bot_username='')
    assert 'telegram' not in yaml.safe_load(rendered)
    settings = _load_settings(tmp_path, monkeypatch, rendered)
    assert not settings.telegram.bot_username
    assert settings.telegram.bot_token is None


def test_telegram_is_on_with_a_bot_username(tmp_path, monkeypatch):
    rendered = _render_config(
        mitaroku_telegram_bot_username='mitaroku_bot',
        mitaroku_telegram_bot_token='123456:AA-bb_CC',
    )
    settings = _load_settings(tmp_path, monkeypatch, rendered)
    assert settings.telegram.bot_username == 'mitaroku_bot'
    assert settings.telegram.bot_token.get_secret_value() == '123456:AA-bb_CC'


def test_image_build_is_forced_on_every_run():
    # Tying the build to the rsync result would skip a build that failed on the run
    # before: the next rsync reports no change and the old image is deployed.
    (build,) = [t for t in _tasks() if 'community.docker.docker_image' in t]
    assert build['community.docker.docker_image']['force_source'] is True


@pytest.mark.parametrize(
    ('container_name_var', 'registered'),
    [
        ('mitaroku_web_container_name', '_mitaroku_config'),
        ('mitaroku_worker_container_name', '_mitaroku_config'),
        ('mitaroku_redis_container_name', '_mitaroku_redis_conf'),
    ],
)
def test_container_carries_a_checksum_label_of_its_config(
    container_name_var, registered
):
    # A label the container does not carry yet forces a recreate, so a config change
    # is not lost when a failure stopped the play between the render and the restart.
    _, task = _task_named(container_name_var)
    labels = _container_args(task)['labels']
    checksum_labels = [v for k, v in labels.items() if k.startswith('mitaroku.')]
    assert checksum_labels == ['{{ ' + registered + '.checksum }}']
    # The existing restart-on-change stays as well.
    assert registered in str(_container_args(task)['restart'])


# --- nginx -------------------------------------------------------------------------

DISCORD_HEADERS = (
    'X-Discord-User-Id',
    'X-Discord-Email',
    'X-Discord-Avatar-Url',
    'X-Discord-Display-Name',
    'X-Discord-Access-Level',
)
GATE = 'auth_request /internal/zw-auth;'
FORWARDED_HEADERS = ('Host', 'X-Real-IP', 'X-Forwarded-For', 'X-Forwarded-Proto')
GATED_LOCATIONS = {'/', '= /settings/import/start/'}


def _render_template(name: str, **overrides: object) -> str:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(ROLE_DIR / 'templates'),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
    )
    # Ansible's own filter, which plain Jinja2 lacks.
    env.filters['to_json'] = lambda value, **kwargs: json.dumps(value, **kwargs)
    return env.get_template(name).render({**_defaults(), **overrides})


def _location_blocks(rendered: str) -> dict[str, str]:
    """Split a rendered nginx snippet into its top-level ``location`` blocks.

    Returns each block's body keyed by the text between ``location`` and ``{``.
    Braces are counted, so nested blocks stay inside their parent; comment lines
    are dropped first because they may mention braces.
    """
    text = '\n'.join(
        line for line in rendered.splitlines() if not line.lstrip().startswith('#')
    )
    blocks: dict[str, str] = {}
    pos = 0
    while match := re.compile(r'^\s*location\s+([^{]+?)\s*\{', re.M).search(text, pos):
        depth, end = 1, match.end()
        while depth:
            depth += {'{': 1, '}': -1}.get(text[end], 0)
            end += 1
        assert match.group(1) not in blocks, f'duplicate location {match.group(1)}'
        blocks[match.group(1)] = text[match.end() : end - 1]
        pos = end
    return blocks


def _location_conf() -> dict[str, str]:
    return _location_blocks(_render_template('nginx-location.conf.j2'))


# The two locations that proxy to the portal; every other proxy_pass goes to the app.
PORTAL_LOCATIONS = {'= /internal/zw-auth', '= /internal/bridge'}
APP_UPSTREAM = 'http://$mitaroku_web_host:8870'


def _proxy_blocks(blocks: dict[str, str]) -> dict[str, str]:
    """Blocks that proxy anywhere but to the portal, however they name the target."""
    return {
        k: b
        for k, b in blocks.items()
        if 'proxy_pass' in b and k not in PORTAL_LOCATIONS
    }


def _assert_open_blocks_clear_headers(blocks: dict[str, str]) -> None:
    for key, body in _proxy_blocks(blocks).items():
        if GATE not in body:
            for header in DISCORD_HEADERS:
                assert f'proxy_set_header {header} "";' in body, (key, header)


def _assert_only_the_edge_alias_upstream(rendered: str) -> None:
    for key, body in _proxy_blocks(_location_blocks(rendered)).items():
        targets = re.findall(r'proxy_pass\s+(\S+);', body)
        assert targets == [APP_UPSTREAM], (key, targets)


def test_location_splitter_handles_nesting_and_comments():
    blocks = _location_blocks(
        '# location /ignored { }\n'
        'location /a/ {\n    location ~ x { return 204; }\n}\n'
        'location @b {\n    return 302 /;\n}\n'
    )
    assert list(blocks) == ['/a/', '@b']
    assert 'location ~ x' in blocks['/a/']


def test_nginx_template_clears_headers_outside_the_gate():
    blocks = _location_conf()
    open_blocks = {k for k, b in _proxy_blocks(blocks).items() if GATE not in b}
    assert open_blocks == {'/email/', '/static/'}
    _assert_open_blocks_clear_headers(blocks)


def test_gated_locations_set_all_discord_headers():
    gated = {k: b for k, b in _proxy_blocks(_location_conf()).items() if GATE in b}
    assert set(gated) == GATED_LOCATIONS
    for key, body in gated.items():
        assert 'error_page 401 = @zw_login;' in body
        for header in DISCORD_HEADERS:
            variable = '$discord_' + header.removeprefix('X-Discord-').lower().replace(
                '-', '_'
            )
            upstream = '$upstream_http_' + header.lower().replace('-', '_')
            assert f'auth_request_set {variable} {upstream};' in body, (key, header)
            assert f'proxy_set_header {header} {variable};' in body, (key, header)


def test_every_proxied_location_forwards_the_scheme_and_host():
    proxied = _proxy_blocks(_location_conf())
    assert len(proxied) == 4
    for key, body in proxied.items():
        for header in FORWARDED_HEADERS:
            assert f'proxy_set_header {header} ' in body, (key, header)
        assert 'proxy_set_header X-Real-IP $client_real_ip;' in body
        assert 'proxy_set_header Host $host;' in body


def test_app_upstream_uses_the_edge_alias_only():
    rendered = _render_template('nginx-location.conf.j2')
    _assert_only_the_edge_alias_upstream(rendered)
    assert re.findall(r'set \$mitaroku_web_host "([^"]*)";', rendered) == [
        'mitaroku-web-edge'
    ] * len(_proxy_blocks(_location_blocks(rendered)))
    assert 'mitaroku-web"' not in rendered
    assert 'resolver 127.0.0.11 valid=10s ipv6=off;' in rendered


def test_body_limits_are_small_except_for_the_import_and_its_auth_subrequest():
    rendered = _render_template('nginx-location.conf.j2')
    blocks = _location_conf()
    assert 'client_max_body_size 20m;' in blocks['= /settings/import/start/']
    # nginx applies the limit to the auth subrequest too, which carries the original
    # Content-Length: without this the import upload is refused there with a 413.
    assert 'client_max_body_size 20m;' in blocks['= /internal/zw-auth']
    others = [
        k
        for k, b in blocks.items()
        if 'client_max_body_size' in b
        and k not in {'= /settings/import/start/', '= /internal/zw-auth'}
    ]
    assert others == []
    # Every other path gets a small limit whatever infra's http-level value is.
    assert re.findall(r'^client_max_body_size (\S+);$', rendered, re.M) == ['1m']
    # nginx buffers the upload (the default) so a gunicorn thread is not tied up
    # by a slow client.
    assert all('proxy_request_buffering' not in b for b in blocks.values())


def test_email_is_rate_limited_and_zone_is_http_level():
    blocks = _location_conf()
    assert 'limit_req zone=mitaroku_email burst=10 nodelay;' in blocks['/email/']
    assert 'limit_req_status 429;' in blocks['/email/']
    http_conf = _render_template('nginx-http.conf.j2')
    assert 'limit_req_zone $client_real_ip zone=mitaroku_email:1m rate=30r/m;' in (
        http_conf
    )
    assert 'limit_req_zone' not in _render_template('nginx-location.conf.j2')
    assert not any('limit_req ' in b for k, b in blocks.items() if k != '/email/'), (
        'only /email/ is rate limited'
    )


def test_healthz_has_no_open_location():
    path = '/healthz/'
    for key, body in _location_conf().items():
        assert not key.startswith(('~', '^~')), 'regex locations are not used'
        pattern = key.removeprefix('= ')
        matches = (
            key == f'= {path}' if key.startswith('= ') else path.startswith(pattern)
        )
        if matches and key != '/' and 'proxy_pass' in body:
            assert GATE in body, f'{path} is served without the gate by {key}'
    assert GATE in _location_conf()['/']
    assert not any('healthz' in key for key in _location_conf())


def test_portal_locations_exist():
    blocks = _location_conf()
    zw_auth = blocks['= /internal/zw-auth']
    assert 'internal;' in zw_auth
    assert 'X-Service-Slug "mitaroku"' in zw_auth
    assert '/bridge/consume$is_args$args' in blocks['= /internal/bridge']
    assert 'return 302 https://meow-elite.club/login' in blocks['@zw_login']


def test_nginx_tasks_reload_nginx_and_register_with_the_portal():
    tasks = _flatten(_load_yaml(ROLE_DIR / 'tasks' / 'nginx.yml'))
    templates = [
        t['ansible.builtin.template'] for t in tasks if 'ansible.builtin.template' in t
    ]
    assert {t['src'] for t in templates} == {
        'nginx-location.conf.j2',
        'nginx-http.conf.j2',
    }
    for task in tasks:
        if 'ansible.builtin.template' in task:
            assert task['notify'] == 'Reload nginx'
            assert task['become'] is True
    (register,) = [t for t in tasks if 'ansible.builtin.uri' in t]
    assert register['no_log'] is True
    assert (
        register['ansible.builtin.uri']['body']['slug'] == '{{ mitaroku_service_slug }}'
    )
    handlers = _load_yaml(ROLE_DIR / 'handlers' / 'main.yml')
    assert [h['name'] for h in handlers] == ['Reload nginx']
    # A failed registration must not leave nginx on the old config: the next run sees
    # unchanged templates and would never notify the handler.
    flush = [i for i, t in enumerate(tasks) if 'ansible.builtin.meta' in t]
    assert [tasks[i]['ansible.builtin.meta'] for i in flush] == ['flush_handlers']
    assert flush[0] < tasks.index(register)
    assert flush[0] > max(
        i for i, t in enumerate(tasks) if 'ansible.builtin.template' in t
    )
    main_tasks = _load_yaml(ROLE_DIR / 'tasks' / 'main.yml')
    last = main_tasks[-1]
    assert last['ansible.builtin.import_tasks'] == 'nginx.yml'
    assert last['tags'] == ['mitaroku', 'mitaroku-nginx']


# --- Redis, entrypoint and guard rails ---------------------------------------------

ENTRYPOINT = ROLE_DIR.parent.parent.parent / 'sources' / 'entrypoint.sh'


def test_redis_evicts_only_keys_with_a_ttl():
    # The provider cache (every key has a TTL) shares this Redis with the Huey queue
    # and the Telegram poll offset (no TTL): only the cache may be evicted.
    conf = _render_template('redis.conf.j2')
    assert re.search(r'^maxmemory-policy volatile-lru$', conf, re.M)
    assert 'noeviction' not in conf
    assert re.search(r'^maxmemory 512mb$', conf, re.M)
    assert _defaults()['mitaroku_redis_maxmemory'] == '512mb'
    assert re.search(r'^appendonly yes$', conf, re.M)
    assert re.search(r'^requirepass ', conf, re.M)
    _, redis = _task_named('mitaroku_redis_container_name')
    args = _container_args(redis)
    assert 'published_ports' not in args
    assert 'ports' not in args


def test_worker_gets_time_to_finish_a_running_import_chunk():
    # Docker stops the worker with SIGTERM and kills it after the stop timeout.
    assert _defaults()['mitaroku_worker_stop_timeout'] == 120
    _, worker = _task_named('mitaroku_worker_container_name')
    assert (
        _container_args(worker)['stop_timeout'] == '{{ mitaroku_worker_stop_timeout }}'
    )


def test_entrypoint_worker_treats_sigterm_as_a_graceful_stop():
    # In Huey SIGTERM interrupts a running task unless it is the graceful signal.
    text = ENTRYPOINT.read_text()
    (worker_line,) = re.findall(r'^\s*exec python manage\.py run_huey.*$', text, re.M)
    assert '--workers 2' in worker_line
    assert '--graceful-signal TERM' in worker_line


def test_entrypoint_web_uses_threaded_workers():
    # Search and Browse call providers inside the request (up to 30 s per attempt):
    # sync workers would be killed by gunicorn's 30 s timeout.
    text = ENTRYPOINT.read_text()
    assert '--worker-class gthread --threads 4' in text.replace('\\\n', ' ')
    assert '--workers 2' in text


def test_migrate_container_is_always_recreated():
    # An interrupted earlier run can leave a stopped container of the same name, which
    # would make the task skip the migration.
    _, migrate = _migrate_task()
    assert _container_args(migrate)['recreate'] is True
    assert _container_args(migrate)['detach'] is False
    assert _container_args(migrate)['cleanup'] is True


def test_domain_is_required_before_anything_else():
    first = _load_yaml(ROLE_DIR / 'tasks' / 'main.yml')[0]
    assert 'ansible.builtin.assert' in first
    assert_args = first['ansible.builtin.assert']
    assert assert_args['that'] == 'mitaroku_domain | length > 0'
    assert 'mitaroku_domain' in assert_args['fail_msg']
    assert first['tags'] == ['mitaroku']


def test_production_inventory_enables_telegram_with_a_valid_bot_name(
    tmp_path, monkeypatch
):
    # The app refuses to start on a username Telegram would not have issued.
    inventory = yaml.safe_load(
        (ANSIBLE_DIR / 'inventories/zelgray.work/group_vars/all.yml').read_text()
    )
    username = inventory['mitaroku_telegram_bot_username']
    assert username == 'MitarokuNotificationsBot'
    rendered = _render_config(
        mitaroku_telegram_bot_username=username,
        mitaroku_telegram_bot_token='123456:AA-bb_CC',
    )
    settings = _load_settings(tmp_path, monkeypatch, rendered)
    assert settings.telegram.bot_username == username
