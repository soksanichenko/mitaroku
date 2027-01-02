"""TVmaze client: the release date of each episode, for TV shows.

TMDB holds the linear broadcast date of an episode, which for a show that
streams first can be days later than the release online. TVmaze lists web
channel releases under their streaming dates, so it is used as a second opinion
on the date (see ``catalog/sync/dates.py``); for a show that is only broadcast
it holds the broadcast date, which changes nothing. The free tier needs no key
and allows 20 calls per 10 seconds per IP address.
"""

from datetime import date

import httpx
from providers.http import ProviderError, ProviderHttp

BASE = 'https://api.tvmaze.com'


class TvmazeClient:
    """Read-only access to TVmaze, through the shared provider layer."""

    def __init__(self, http: ProviderHttp) -> None:
        """Create the client.

        Args:
            http: The cached, rate-limited HTTP wrapper; its underlying client
                must follow redirects, because the lookup endpoint redirects.
        """
        self._http = http

    def episode_dates(self, imdb_id: str) -> dict[tuple[int, int], date] | None:
        """Return the release date of every scheduled episode of a show.

        The ``airdate`` field is used rather than ``airstamp``: the stamp carries
        a fixed placeholder hour, while the date is the day of the release.

        Args:
            imdb_id: The show's IMDb id, for example ``tt33043892``.

        Returns:
            A map from ``(season, number)`` to the date. Specials (no number) and
            episodes without a valid date are left out. ``None`` when TVmaze does
            not know the show.

        Raises:
            ProviderError: TVmaze failed and no stale copy was available.
        """
        try:
            show = self._http.get_json(f'{BASE}/lookup/shows', params={'imdb': imdb_id})
            if not isinstance(show, dict) or 'id' not in show:
                return None
            episodes = self._http.get_json(f'{BASE}/shows/{show["id"]}/episodes')
        except httpx.RequestError as error:
            # ProviderHttp wraps transport errors, but not for example a redirect
            # loop; a failing optional source must surface as a ProviderError.
            raise ProviderError(f'tvmaze request failed: {error}') from error
        dates: dict[tuple[int, int], date] = {}
        for item in episodes if isinstance(episodes, list) else []:
            if not isinstance(item, dict):
                continue
            season, number = item.get('season'), item.get('number')
            aired = _date(item.get('airdate'))
            if season is None or number is None or aired is None:
                continue
            dates[(season, number)] = aired
        return dates


def _date(value: object) -> date | None:
    """Parse an ISO date, or return None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
