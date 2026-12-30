"""Checks on the Ansible deploy role that need neither Ansible nor Docker.

The role is plain YAML and Jinja2, so the order of its tasks, the hardening of
the containers and the rendered ``config.yaml`` can be asserted from here.
"""

import ipaddress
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
