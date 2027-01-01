import pytest
from accounts.models import Profile
from catalog import tasks as catalog_tasks
from catalog.models import Title, TitleTranslation
from redis.exceptions import ConnectionError as RedisDown
from tracking import adding
from tracking.models import LibraryEntry
from tracking_helpers import make_movie

pytestmark = pytest.mark.django_db


def library(user, count: int, language: str = 'ru') -> list[Title]:
    """Put ``count`` titles into the library of ``user`` and set their language."""
    user.profile.metadata_language = language
    user.profile.save()
    titles = [make_movie(f'Film {index}') for index in range(count)]
    for title in titles:
        LibraryEntry.objects.create(user=user, title=title, status='planned')
    return titles


@pytest.fixture
def fill_jobs(monkeypatch, redis_client) -> list[tuple[int, str, int]]:
    """Record the fill jobs that are queued, and free the claims around a test."""
    calls: list[tuple[int, str, int]] = []

    def clear() -> None:
        for key in redis_client.scan_iter('mitaroku:claims:*'):
            redis_client.delete(key)

    clear()
    monkeypatch.setattr(
        'catalog.tasks.fill_language_task',
        lambda user_id, language, after_id=0: calls.append(
            (user_id, language, after_id)
        ),
    )
    yield calls
    clear()


def test_the_fill_job_queues_the_titles_that_lack_the_language(
    alice, queued_language, monkeypatch
):
    titles = library(alice, 5)
    TitleTranslation.objects.create(title=titles[1], language='ru', name='x')
    monkeypatch.setattr('catalog.tasks.LANGUAGE_BATCH', 2)
    catalog_tasks.fill_language_task(alice.pk, 'ru')
    assert [pk for pk, _ in queued_language.language] == [
        titles[0].pk,
        titles[2].pk,
        titles[3].pk,
        titles[4].pk,
    ]
    assert {language for _, language in queued_language.language} == {'ru'}


def test_the_fill_job_touches_nobody_elses_titles(alice, bob, queued_language):
    library(alice, 1)
    foreign = library(bob, 2)
    catalog_tasks.fill_language_task(alice.pk, 'ru')
    assert {pk for pk, _ in queued_language.language}.isdisjoint(
        {title.pk for title in foreign}
    )
    assert len(queued_language.language) == 1


def test_the_fill_job_stops_when_the_language_is_english_or_has_changed(
    alice, queued_language
):
    library(alice, 2)
    catalog_tasks.fill_language_task(alice.pk, 'en')
    catalog_tasks.fill_language_task(alice.pk, 'de')  # the profile says ru
    assert queued_language.language == []


def test_a_title_tmdb_has_no_translation_for_is_not_asked_again_within_the_hour(
    alice, queued_language
):
    library(alice, 1)
    catalog_tasks.fill_language_task(alice.pk, 'ru')
    catalog_tasks.fill_language_task(alice.pk, 'ru')
    assert len(queued_language.language) == 1


def test_the_fill_is_queued_once_per_window(alice, fill_jobs):
    library(alice, 1)
    assert catalog_tasks.enqueue_fill_language(alice) is True
    assert catalog_tasks.enqueue_fill_language(alice) is False
    assert fill_jobs == [(alice.pk, 'ru', 0)]


def test_nothing_is_queued_for_english(alice, fill_jobs):
    library(alice, 1, 'en')
    assert catalog_tasks.enqueue_fill_language(alice) is False
    assert fill_jobs == []


def test_a_redis_outage_does_not_break_queueing_the_fill(alice, fill_jobs, monkeypatch):
    library(alice, 1)

    def down():
        raise RedisDown('down')

    monkeypatch.setattr('catalog.tasks.connect_redis', down)
    assert catalog_tasks.enqueue_fill_language(alice) is False


def test_saving_a_new_metadata_language_queues_the_fill(
    client, portal_headers, alice, fill_jobs
):
    body = {'interface_language': 'en', 'metadata_language': 'ru'}
    assert client.post('/settings/', body, **portal_headers).status_code == 302
    assert fill_jobs == [(alice.pk, 'ru', 0)]
    client.post('/settings/', body, **portal_headers)  # nothing changed
    client.post('/settings/', {**body, 'interface_language': 'ru'}, **portal_headers)
    assert len(fill_jobs) == 1


def test_switching_back_to_english_queues_nothing(
    client, portal_headers, alice, fill_jobs
):
    Profile.objects.filter(user=alice).update(metadata_language='ru')
    body = {'interface_language': 'en', 'metadata_language': 'en'}
    assert client.post('/settings/', body, **portal_headers).status_code == 302
    assert fill_jobs == []


def test_the_settings_save_survives_a_queue_failure(
    client, portal_headers, alice, monkeypatch
):
    def broken(user):
        raise RedisDown('down')

    monkeypatch.setattr('web.views.settings.enqueue_fill_language', broken)
    body = {'interface_language': 'en', 'metadata_language': 'ru'}
    assert client.post('/settings/', body, **portal_headers).status_code == 302
    assert Profile.objects.get(user=alice).metadata_language == 'ru'


def test_adding_a_title_queues_its_translation_in_the_users_language(
    alice, queued_language
):
    alice.profile.metadata_language = 'ru'
    alice.profile.save()
    movie = make_movie('New film')
    adding._add_to_library(alice, movie, 'planned')
    assert queued_language.language == [(movie.pk, 'ru')]
