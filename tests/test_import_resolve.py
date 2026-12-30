import pytest
from catalog.models import ExternalId, Title
from fakes import FakeAniList
from imports.entries import EntryPlan, Key
from imports.resolve import Resolution, resolve
from providers.models import AnimeMapping
from providers.search import SearchResults
from providers.types import SearchHit
from tracking.models import LibraryEntry

pytestmark = pytest.mark.django_db


def plan(provider: str, external_id: str, kind: str = 'movie') -> EntryPlan:
    return EntryPlan(
        key=Key(provider, external_id),
        kind=kind,
        name='Name',
        status='completed',
        score=0,
        note='',
    )


def hit(provider: str, external_id: str, title: str, original: str = '') -> SearchHit:
    return SearchHit(
        provider=provider,
        external_id=external_id,
        kind={'tmdb_movie': 'movie', 'tmdb_tv': 'tv', 'anilist': 'anime'}[provider],
        title=title,
        original_title=original,
        year=None,
        poster_url='',
        overview='',
    )


def found(*hits: SearchHit, failed: tuple[str, ...] = ()):
    """Return a stand-in for ``search`` that finds ``hits`` and records its calls."""
    calls = []

    def fake(query, language, **clients):
        calls.append((query, language))
        return SearchResults(hits=list(hits), failed=list(failed))

    fake.calls = calls
    return fake


def test_movie_by_tmdb_id(fake_clients):
    result = resolve(plan('tmdb_movie', '603'), fake_clients, 'en')

    title = Title.objects.get(pk=result.title_id)
    assert (result.reason, result.created) == ('', True)
    assert title.kind == 'movie'
    assert title.synced_at is not None
    assert ExternalId.objects.filter(
        title=title, provider='tmdb_movie', external_id='603'
    ).exists()

    calls_before = len(fake_clients.tmdb.calls)
    again = resolve(plan('tmdb_movie', '603'), fake_clients, 'en')
    assert again == Resolution(title.pk, '', False)
    assert len(fake_clients.tmdb.calls) == calls_before


def test_show_by_tmdb_id(fake_clients):
    result = resolve(plan('tmdb_tv', '1396', 'tv'), fake_clients, 'en')

    title = Title.objects.get(pk=result.title_id)
    assert (result.reason, result.created) == ('', True)
    assert title.kind == 'tv'
    assert title.seasons.count() == 2


def test_anime_through_the_mal_bridge(fake_clients):
    AnimeMapping.objects.create(anilist_id=70, mal_id=1070)
    AnimeMapping.objects.create(anilist_id=71, mal_id=1071)

    first = resolve(plan('mal', '1071', 'anime'), fake_clients, 'en')
    second = resolve(plan('mal', '1070', 'anime'), fake_clients, 'en')

    assert first.reason == ''
    assert first.created is True
    assert second == Resolution(first.title_id, '', False)
    title = Title.objects.get(pk=first.title_id)
    assert title.kind == 'anime'
    assert set(
        title.external_ids.filter(provider='anilist').values_list(
            'external_id', flat=True
        )
    ) == {'70', '71'}
    assert Title.objects.count() == 1


def test_mal_id_not_in_the_bridge_is_unmatched(fake_clients):
    result = resolve(plan('mal', '1071', 'anime'), fake_clients, 'en')

    assert result == Resolution(None, 'unmatched')
    assert not Title.objects.exists()


def test_unknown_tmdb_id_is_unmatched_and_leaves_no_placeholder(fake_clients):
    # The provider answered "no such id": that is not the provider failing.
    movie = resolve(plan('tmdb_movie', '999'), fake_clients, 'en')
    show = resolve(plan('tmdb_tv', '999', 'tv'), fake_clients, 'en')

    assert movie == Resolution(None, 'unmatched')
    assert show == Resolution(None, 'unmatched')
    assert Title.objects.count() == 0


def test_unknown_anilist_entry_is_unmatched_and_leaves_no_placeholder(fake_clients):
    AnimeMapping.objects.create(anilist_id=999, mal_id=1999)

    result = resolve(plan('mal', '1999', 'anime'), fake_clients, 'en')

    assert result == Resolution(None, 'unmatched')
    assert Title.objects.count() == 0


def test_provider_down_is_a_provider_reason_and_leaves_no_placeholder(
    failing_clients,
):
    assert resolve(plan('tmdb_tv', '1396', 'tv'), failing_clients, 'en') == Resolution(
        None, 'provider'
    )
    AnimeMapping.objects.create(anilist_id=70, mal_id=1070)
    assert resolve(plan('mal', '1070', 'anime'), failing_clients, 'en') == Resolution(
        None, 'provider'
    )
    assert Title.objects.count() == 0


def test_a_failed_sync_keeps_a_title_that_exists_already(alice, failing_clients):
    title = Title.objects.create(kind='movie', original_title='kept')
    ExternalId.objects.create(title=title, provider='tmdb_movie', external_id='7')
    LibraryEntry.objects.create(user=alice, title=title)

    result = resolve(plan('tmdb_movie', '7'), failing_clients, 'en')

    assert result == Resolution(None, 'provider')
    assert Title.objects.filter(pk=title.pk).exists()


def test_an_id_no_provider_can_have_is_unmatched(fake_clients):
    assert resolve(plan('mal', '9' * 40, 'anime'), fake_clients, 'en') == Resolution(
        None, 'unmatched'
    )
    assert resolve(plan('mal', '4294967296', 'anime'), fake_clients, 'en') == (
        Resolution(None, 'unmatched')
    )
    assert resolve(plan('tmdb_movie', '9' * 40), fake_clients, 'en') == Resolution(
        None, 'unmatched'
    )
    assert not fake_clients.tmdb.calls


def test_a_zero_padded_id_is_the_same_title(fake_clients):
    first = resolve(plan('tmdb_movie', '603'), fake_clients, 'en')

    assert resolve(plan('tmdb_movie', '0603'), fake_clients, 'en') == Resolution(
        first.title_id, '', False
    )


def test_resolve_writes_no_library_entry(fake_clients):
    resolve(plan('tmdb_movie', '603'), fake_clients, 'en')

    assert not LibraryEntry.objects.exists()


def test_title_fallback_unique_hit(fake_clients, monkeypatch):
    search = found(
        hit('tmdb_movie', '603', 'The Matrix'),
        hit('tmdb_movie', '604', 'The Matrix Reloaded'),
    )
    monkeypatch.setattr('imports.resolve.search', search)
    entry = plan('', 'the matrix')

    result = resolve(entry, fake_clients, 'ru')

    assert search.calls == [('the matrix', 'ru')]
    assert result.reason == ''
    assert result.created is True
    title = Title.objects.get(pk=result.title_id)
    assert title.external_ids.filter(provider='tmdb_movie', external_id='603').exists()


def test_title_fallback_matches_the_original_title(fake_clients, monkeypatch):
    monkeypatch.setattr(
        'imports.resolve.search',
        found(hit('tmdb_movie', '603', 'Матрица', 'The Matrix')),
    )

    result = resolve(plan('', 'THE MATRIX'), fake_clients, 'ru')

    assert result.reason == ''
    assert result.title_id is not None


def test_title_fallback_ambiguous(fake_clients, monkeypatch):
    monkeypatch.setattr(
        'imports.resolve.search',
        found(
            hit('tmdb_movie', '603', 'The Matrix'),
            hit('tmdb_movie', '604', 'The Matrix'),
        ),
    )

    assert resolve(plan('', 'The Matrix'), fake_clients, 'en') == Resolution(
        None, 'ambiguous'
    )
    assert not Title.objects.exists()


def test_title_fallback_ignores_hits_of_another_kind(fake_clients, monkeypatch):
    monkeypatch.setattr(
        'imports.resolve.search', found(hit('tmdb_tv', '1396', 'The Matrix'))
    )

    assert resolve(plan('', 'The Matrix'), fake_clients, 'en') == Resolution(
        None, 'unmatched'
    )
    assert not Title.objects.exists()


def test_title_fallback_kind_picks_between_same_named_hits(fake_clients, monkeypatch):
    monkeypatch.setattr(
        'imports.resolve.search',
        found(
            hit('tmdb_tv', '1396', 'The Matrix'),
            hit('tmdb_movie', '603', 'The Matrix'),
        ),
    )

    result = resolve(plan('', 'The Matrix'), fake_clients, 'en')

    assert result.reason == ''
    assert Title.objects.get(pk=result.title_id).kind == 'movie'


def test_title_fallback_unmatched(fake_clients, monkeypatch):
    monkeypatch.setattr(
        'imports.resolve.search', found(hit('tmdb_movie', '604', 'Other'))
    )

    assert resolve(plan('', 'The Matrix'), fake_clients, 'en') == Resolution(
        None, 'unmatched'
    )


def test_title_fallback_with_a_failed_provider_and_no_match_is_provider(
    fake_clients, monkeypatch
):
    monkeypatch.setattr('imports.resolve.search', found(failed=('tmdb',)))

    assert resolve(plan('', 'The Matrix'), fake_clients, 'en') == Resolution(
        None, 'provider'
    )


def test_title_fallback_with_a_failed_provider_still_uses_a_unique_match(
    fake_clients, monkeypatch
):
    monkeypatch.setattr(
        'imports.resolve.search',
        found(hit('tmdb_movie', '603', 'The Matrix'), failed=('anilist',)),
    )

    assert resolve(plan('', 'The Matrix'), fake_clients, 'en').reason == ''


def test_title_fallback_anime_hit_resolves_through_anilist(fake_clients, monkeypatch):
    monkeypatch.setattr(
        'imports.resolve.search', found(hit('anilist', '71', 'Show', 'Show'))
    )
    assert isinstance(fake_clients.anilist, FakeAniList)

    result = resolve(plan('', 'Show', 'anime'), fake_clients, 'en')

    assert result.reason == ''
    assert Title.objects.get(pk=result.title_id).kind == 'anime'
