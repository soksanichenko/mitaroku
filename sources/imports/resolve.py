"""Resolve an import entry to a title of the shared catalog.

The catalog is written only by ``catalog.sync``, exactly as when a user adds a
title: a title never comes from the file, only its provider id or its name.
Nothing here writes a library entry.
"""

import logging
from dataclasses import dataclass

from catalog.models import ExternalId
from catalog.sync import get_or_create_title, sync_title
from catalog.sync.common import Clients
from providers.http import NotFound, ProviderError
from providers.models import AnimeMapping
from providers.search import search
from providers.types import SearchHit
from tracking.adding import EXTERNAL_ID, discard_placeholder, placeholder_hit

from .entries import EntryPlan

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Resolution:
    """Outcome of resolving one entry.

    Attributes:
        title_id: Primary key of the catalog title, None when not resolved.
        reason: ``''`` when resolved; otherwise ``unmatched`` (no title for this
            entry), ``ambiguous`` (several candidates by name) or ``provider``
            (a provider failed, so a later run may succeed).
        created: This call created the catalog title.
    """

    title_id: int | None
    reason: str
    created: bool = False


def resolve(entry: EntryPlan, clients: Clients, language: str) -> Resolution:
    """Find, or create and sync, the catalog title of an entry.

    Args:
        entry: The plan of one source id.
        clients: Provider clients, shared by the whole import.
        language: Language of the title search of an entry with no usable id.

    Returns:
        The resolution. A ``ProviderError`` is returned as reason ``provider``;
        the placeholder of a title that this call created is removed then.
    """
    provider, external_id = entry.key
    if not provider:
        return _resolve_by_name(external_id, entry.kind, clients, language)
    if not EXTERNAL_ID.fullmatch(external_id):
        # No provider has an id this long.
        return Resolution(None, 'unmatched')
    # "007" and "7" are the same provider id.
    external_id = str(int(external_id))
    if provider == 'mal':
        mapping = (
            AnimeMapping.objects.filter(mal_id=int(external_id))
            .order_by('anilist_id')
            .first()
        )
        if mapping is None:
            return Resolution(None, 'unmatched')
        return _resolve_hit(
            placeholder_hit('anilist', str(mapping.anilist_id)), clients
        )
    return _resolve_hit(placeholder_hit(provider, external_id), clients)


def _resolve_by_name(
    name: str, kind: str, clients: Clients, language: str
) -> Resolution:
    """Resolve an entry with no id by the one hit of its kind named like it.

    Hits of another kind never match: a movie must not get a show's title.
    """
    results = search(name, language, tmdb=clients.tmdb, anilist=clients.anilist)
    wanted = name.casefold()
    matches = [
        hit
        for hit in results.hits
        if hit.kind == kind
        and wanted in (hit.title.casefold(), hit.original_title.casefold())
    ]
    if len(matches) == 1:
        return _resolve_hit(matches[0], clients)
    if len(matches) > 1:
        return Resolution(None, 'ambiguous')
    # The provider that failed may have held the match.
    return Resolution(None, 'provider' if results.failed else 'unmatched')


def _resolve_hit(hit: SearchHit, clients: Clients) -> Resolution:
    """Return the synced title of a hit, creating and syncing it when needed.

    Mirrors ``tracking.adding.add_title_task``: a title this call created is
    removed again when it could not be synced.
    """
    link = (
        ExternalId.objects.filter(
            provider=hit.provider,
            external_id=hit.external_id,
            title__synced_at__isnull=False,
        )
        .only('title_id')
        .first()
    )
    if link is not None:
        return Resolution(link.title_id, '')
    created = False
    title = None
    try:
        title, created = get_or_create_title(hit, clients)
        sync_title(title, clients)
    except NotFound as error:
        # The provider answered: the id does not exist. A later run gets the same
        # answer, so this is not the provider failing.
        logger.warning('Resolving %s:%s: %s', hit.provider, hit.external_id, error)
        if created:
            discard_placeholder(title, hit.provider, hit.external_id)
        return Resolution(None, 'unmatched')
    except ProviderError as error:
        logger.warning(
            'Resolving %s:%s failed: %s', hit.provider, hit.external_id, error
        )
        if created:
            discard_placeholder(title, hit.provider, hit.external_id)
        return Resolution(None, 'provider')
    except Exception:
        if created:
            discard_placeholder(title, hit.provider, hit.external_id)
        raise
    return Resolution(title.pk, '', created)
