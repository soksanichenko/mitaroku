"""The JSON backup: the whole library of a user in one file."""

import json
from datetime import datetime

from accounts.models import User

from .library import Item, load


def _viewing(item: Item, event) -> dict:
    """Return one viewing of ``item`` as it is written to the backup.

    Both numberings are written and named, so a reader never has to guess: the
    catalog's (``season``, ``episode``) and TMDB's (``tmdb_season``,
    ``tmdb_episode``, null when TMDB has none for the episode). A movie has none.
    """
    episode = event.episode
    if episode is None:
        return {
            'at': event.watched_at.isoformat(),
            'season': None,
            'episode': None,
            'tmdb_season': None,
            'tmdb_episode': None,
            'anilist_id': None,
        }
    return {
        'at': event.watched_at.isoformat(),
        'season': episode.season.number,
        'episode': episode.number,
        'tmdb_season': episode.tmdb_season_number,
        'tmdb_episode': episode.tmdb_episode_number,
        'anilist_id': (
            episode.season.anilist_id if item.entry.title.kind == 'anime' else None
        ),
    }


def build(user: User, now: datetime) -> dict:
    """Return the backup of the library of ``user`` as plain data.

    Args:
        user: The owner of the library.
        now: The moment of the export, an aware datetime.

    Returns:
        ``{'format', 'version', 'exported_at', 'entries'}``. Each entry has the
        kind, the title, its external ids (the first of each provider), the
        status, score, note, the time it was added and its viewings. A viewing
        has ``at`` and, for an episode, the catalog numbers (``season``, and
        ``episode`` within that season or entry), the TMDB numbers
        (``tmdb_season``, ``tmdb_episode``; null when TMDB has none) and, for an
        anime, the season's ``anilist_id``; for a movie they are all null.
    """
    return {
        'format': 'mitaroku-backup',
        'version': 1,
        'exported_at': now.isoformat(),
        'entries': [
            {
                'kind': item.entry.title.kind,
                'title': item.entry.title.original_title,
                'external_ids': item.external_ids,
                'status': item.entry.status,
                'score': item.entry.score,
                'note': item.entry.note,
                'added_at': item.entry.added_at.isoformat(),
                'viewings': [_viewing(item, event) for event in item.viewings],
            }
            for item in load(user)
        ],
    }


def dumps(user: User, now: datetime) -> str:
    """Return the backup of ``user`` as indented UTF-8 JSON text.

    Args:
        user: The owner of the library.
        now: The moment of the export.
    """
    return json.dumps(build(user, now), ensure_ascii=False, indent=2)
