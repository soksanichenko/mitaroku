"""Sync a TMDB TV show with its seasons and episodes."""

import logging
from datetime import date, datetime

from catalog.models import Episode, Season, Title
from catalog.sync.common import (
    Clients,
    EpisodeRow,
    link_external_id,
    renumber_absolute,
    require_tmdb,
    save_title_translation,
    schedule_next_sync,
    similar_dicts,
    to_rating,
    trailer_dicts,
    write_details,
    write_episodes,
)
from catalog.sync.dates import keep_earlier, merge_date
from catalog.vocab import genres_from_tmdb
from django.db import transaction
from providers.http import NotFound, ProviderError
from providers.tmdb import TmdbEpisode

logger = logging.getLogger(__name__)

STATUS_BY_TMDB = {
    'Returning Series': Title.Status.AIRING,
    'Planned': Title.Status.UPCOMING,
    'In Production': Title.Status.UPCOMING,
    'Pilot': Title.Status.UPCOMING,
    'Ended': Title.Status.ENDED,
    'Canceled': Title.Status.CANCELED,
}


def sync_tv(title: Title, clients: Clients, now: datetime) -> None:
    """Refresh a TV title and all its seasons from TMDB.

    Season 0 (specials) is kept as an extra season. Seasons and episodes that
    TMDB no longer lists are left in place.

    Args:
        title: A title of kind ``tv`` with a ``tmdb_tv`` external id.
        clients: The provider clients.
        now: Current time, stored as ``synced_at``.

    Raises:
        ProviderError: The id is missing, unknown to TMDB, or TMDB is down.
    """
    link = title.external_ids.filter(provider='tmdb_tv').first()
    if link is None:
        raise ProviderError(f'Title {title.pk} has no TMDB TV id')
    tmdb = require_tmdb(clients)
    show = tmdb.tv(int(link.external_id))
    if show is None:
        raise NotFound(f'TMDB does not know show {link.external_id}')
    seasons = tmdb.seasons(show)
    tvmaze_dates, tvmaze_failed = _tvmaze_dates(title, show.imdb_id, clients)
    with transaction.atomic():
        title.original_title = show.original_name or show.name or title.original_title
        title.original_language = show.original_language
        title.release_date = show.first_air_date
        title.status = STATUS_BY_TMDB.get(show.status, Title.Status.UNKNOWN)
        title.poster_url = show.poster_url
        title.backdrop_url = show.backdrop_url
        title.rating = to_rating(show.rating)
        title.rating_votes = show.votes or None
        title.rating_source = 'tmdb' if show.rating is not None else ''
        schedule_next_sync(title, now)
        title.save()
        if show.imdb_id:
            link_external_id(title, 'imdb', show.imdb_id)
        save_title_translation(title, 'en', show.name, show.overview)
        write_details(
            title,
            genres=genres_from_tmdb(show.genre_ids),
            countries=list(show.countries),
            cast=[
                {'name': c.name, 'role': c.character, 'photo_url': c.photo_url}
                for c in show.cast
            ],
            trailers=trailer_dicts(show.videos),
            similar=similar_dicts(show.recommendations),
        )
        for summary in show.seasons:
            tmdb_season = seasons.get(summary.number)
            if tmdb_season is None:
                continue
            stored = (
                _stored_streaming_dates(title, summary.number) if tvmaze_failed else {}
            )
            air_dates, from_tvmaze = _resolve_dates(
                summary.number, tmdb_season.episodes, tvmaze_dates, stored
            )
            dated = [d for d in air_dates.values() if d]
            season, _ = Season.objects.update_or_create(
                title=title,
                number=summary.number,
                defaults={
                    'kind': Season.Kind.SPECIAL
                    if summary.number == 0
                    else Season.Kind.TV,
                    'name': summary.name,
                    'is_extra': summary.number == 0,
                    'tmdb_tv_id': show.tmdb_id,
                    'start_date': min(dated) if dated else None,
                    'episode_count': summary.episode_count,
                    'episode_source': Season.EpisodeSource.TMDB,
                    'date_source': Season.DateSource.TVMAZE
                    if from_tvmaze
                    else Season.DateSource.TMDB,
                },
            )
            write_episodes(
                season,
                [
                    EpisodeRow(
                        number=episode.number,
                        air_date=air_dates[episode.number],
                        tmdb_season_number=episode.season_number,
                        tmdb_episode_number=episode.number,
                        name=episode.name,
                        overview=episode.overview,
                    )
                    for episode in tmdb_season.episodes
                ],
            )
        renumber_absolute(title)


def _tvmaze_dates(
    title: Title, imdb_id: str, clients: Clients
) -> tuple[dict[tuple[int, int], date] | None, bool]:
    """Ask TVmaze for the episode dates of a show; a failure never fails the sync.

    Args:
        title: The title being synced, for the log line.
        imdb_id: The show's IMDb id; without it TVmaze is not asked.
        clients: The provider clients.

    Returns:
        The dates (None when TVmaze is not asked or does not know the show) and
        whether the request failed.
    """
    if clients.tvmaze is None or not imdb_id:
        return None, False
    try:
        return clients.tvmaze.episode_dates(imdb_id), False
    except ProviderError as error:
        logger.warning(
            'TVmaze failed for title %s, keeping its dates: %s', title.pk, error
        )
        return None, True


def _stored_streaming_dates(title: Title, season_number: int) -> dict[int, date | None]:
    """Return the stored dates of a season whose dates came from TVmaze."""
    return dict(
        Episode.objects.filter(
            season__title=title,
            season__number=season_number,
            season__date_source=Season.DateSource.TVMAZE,
        ).values_list('number', 'air_date')
    )


def _resolve_dates(
    season_number: int,
    episodes: list[TmdbEpisode],
    tvmaze: dict[tuple[int, int], date] | None,
    stored: dict[int, date | None],
) -> tuple[dict[int, date | None], bool]:
    """Pick the date to store for each episode of a season.

    TVmaze is trusted for a season only when it numbers exactly the same
    episodes as TMDB. A window on the date gap cannot notice an offset such as a
    double premiere counted as two episodes on one side: every later episode
    would silently take the date of its neighbour a week earlier. A season that
    does not line up keeps its TMDB dates, which is what the catalog did before.

    Args:
        season_number: The season's number.
        episodes: The season's episodes from TMDB.
        tvmaze: TVmaze dates by ``(season, number)``, or None when not available.
        stored: Streaming dates stored earlier, used only when TVmaze failed.

    Returns:
        The date by episode number and whether any of them came from TVmaze.
    """
    theirs = {n for s, n in tvmaze or {} if s == season_number}
    trusted = theirs == {episode.number for episode in episodes}
    dates: dict[int, date | None] = {}
    from_tvmaze = False
    for episode in episodes:
        if stored:
            picked, used = keep_earlier(episode.air_date, stored.get(episode.number))
        else:
            picked, used = merge_date(
                episode.air_date,
                tvmaze.get((season_number, episode.number))
                if tvmaze and trusted
                else None,
            )
        dates[episode.number] = picked
        from_tvmaze = from_tvmaze or used
    return dates, from_tvmaze
