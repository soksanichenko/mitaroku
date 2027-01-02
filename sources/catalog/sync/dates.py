"""Choose the date to store for a TV episode from TMDB and TVmaze.

TMDB carries the linear broadcast date, which for a show that reaches a
streaming service first can be days later than the release online. TVmaze marks
web channels separately, so its date is the streaming one. The guiding rule is
the earliest date the episode is available online.
"""

from datetime import date, timedelta

# A gap larger than this points to a different season layout between the two
# sources (an episode matched to the wrong one), not to a streaming release, so
# the TVmaze date is not trusted then.
WINDOW_DAYS = 14


def _within_window(earlier: date, later: date) -> bool:
    """Return whether ``earlier`` is strictly before ``later`` by a trusted gap."""
    return earlier < later and later - earlier <= timedelta(days=WINDOW_DAYS)


def merge_date(tmdb: date | None, tvmaze: date | None) -> tuple[date | None, bool]:
    """Pick the date to store when both sources are available.

    Args:
        tmdb: The TMDB date, the base of the catalog.
        tvmaze: The TVmaze date, or None when it has none for the episode.

    Returns:
        The date to store and whether it came from TVmaze. TVmaze wins when it is
        earlier by at most ``WINDOW_DAYS``, or when TMDB has no date at all.
    """
    if tvmaze is None:
        return tmdb, False
    if tmdb is None or _within_window(tvmaze, tmdb):
        return tvmaze, True
    return tmdb, False


def keep_earlier(tmdb: date | None, stored: date | None) -> tuple[date | None, bool]:
    """Pick the date to store when TVmaze failed this time.

    A resync during a TVmaze outage must not push a streaming date, stored by an
    earlier sync, back to the later linear one.

    Args:
        tmdb: The TMDB date.
        stored: The date already stored for the episode.

    Returns:
        The date to store and whether the stored (TVmaze) date was kept.
    """
    if stored is not None and (tmdb is None or _within_window(stored, tmdb)):
        return stored, True
    return tmdb, False
