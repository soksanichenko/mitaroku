"""Merge the plans that resolved to one catalog title and write them for a user.

The file's status and score are written as they are, and nothing here goes through
``tracking.services`` (no ``set_status``, no status rules after watching), so a
Planned show with watched episodes stays Planned. The one exception is the
automatic Completed of a series: once the viewings are written, a Watching or
Completed series is settled by ``settled_status``, so a show the file calls
Completed with episodes still unwatched is Watching.
"""

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from accounts.models import User
from catalog.models import Episode, Season, Title
from django.db import transaction
from notifications.moments import user_zone
from providers.models import AnimeMapping
from tracking.models import LibraryEntry, WatchEvent
from tracking.queries import aired_episodes, main_episodes, progress
from tracking.services import settled_status

from .entries import NOTE_LIMIT, EntryPlan
from .records import Moment

logger = logging.getLogger(__name__)

# A day without a time is the middle of that day in the user's zone.
NOON = time(12)
# A viewing dated by a bare day counts as already there when the title has one
# less than this far from the computed noon: the same day, whichever zone the user
# had when it was imported. Two days are 24 hours apart, so they stay apart.
DAY_ONLY_WINDOW = timedelta(hours=12)


@dataclass
class WriteResult:
    """What writing one title did.

    Attributes:
        entry: ``added``, ``kept`` or ``overwritten``.
        viewings_added: Watch events created.
        viewings_existing: Viewings of the plan that were already there.
        flags: Per-title facts for the report, only the non-zero ones:
            ``not_aired``, ``future``, ``episode_not_found``,
            ``anime_season_not_found``, ``bad_date``, ``import_dated`` and
            ``incomplete``.
    """

    entry: str
    viewings_added: int = 0
    viewings_existing: int = 0
    flags: dict[str, int] = field(default_factory=dict)


def merge(entries: list[EntryPlan]) -> EntryPlan:
    """Merge the plans of the source ids that resolved to one title.

    The status is the one the plans agree on (plans with no status do not
    vote); when they disagree it is ``watching``. The score is the mean of the
    non-zero scores rounded half up. Notes are joined by a blank line without
    repeats and cut at ``NOTE_LIMIT``. Viewings, marks, parts and flags are
    concatenated.

    Args:
        entries: At least one plan; the first gives the key, kind and name.

    Returns:
        The only plan of a list of one, otherwise a new merged plan.
    """
    if len(entries) == 1:
        return entries[0]
    first = entries[0]
    statuses = {entry.status for entry in entries if entry.status}
    if len(statuses) > 1:
        status = LibraryEntry.Status.WATCHING.value
    else:
        status = next(iter(statuses), '')
    scores = [entry.score for entry in entries if entry.score]
    # Integer form of floor(mean + 1/2): half up, with no float rounding.
    score = (2 * sum(scores) + len(scores)) // (2 * len(scores)) if scores else 0
    notes: list[str] = []
    for entry in entries:
        if entry.note and entry.note not in notes:
            notes.append(entry.note)
    note = '\n\n'.join(notes)
    flags = {flag for entry in entries for flag in entry.flags}
    if len(note) > NOTE_LIMIT:
        note = note[:NOTE_LIMIT]
        flags.add('note_cut')
    return EntryPlan(
        key=first.key,
        kind=first.kind,
        name=first.name,
        status=status,
        score=score,
        note=note,
        movie_viewings=[v for entry in entries for v in entry.movie_viewings],
        placeholder_viewings=[
            v for entry in entries for v in entry.placeholder_viewings
        ],
        episode_viewings=[v for entry in entries for v in entry.episode_viewings],
        season_marks=[m for entry in entries for m in entry.season_marks],
        anime_parts=[p for entry in entries for p in entry.anime_parts],
        flags=flags,
    )


def to_moment(value: Moment, zone: tzinfo) -> datetime:
    """Convert a moment of a file to an aware UTC datetime.

    Args:
        value: A datetime (always aware) or a day without a time.
        zone: The user's zone, used to place a day at 12:00.

    Returns:
        The moment in UTC.
    """
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    return datetime.combine(value, NOON, tzinfo=zone).astimezone(UTC)


def _is_day(value: Moment) -> bool:
    """Whether a moment of a file is a bare day (a ``datetime`` is a ``date``)."""
    return not isinstance(value, datetime)


class _Viewings:
    """The user's events of one title and the ones this write adds.

    A viewing is identified by ``(episode_id or None, watched_at)``: the same
    key as the database constraints, which for movies (``episode`` empty) is a
    partial constraint of its own, so both kinds are deduplicated here as well.
    """

    def __init__(self, user: User, title: Title) -> None:
        self.user = user
        self.title = title
        self.known: set[tuple[int | None, datetime]] = set(
            WatchEvent.objects.for_user(user)
            .filter(title=title)
            .values_list('episode_id', 'watched_at')
        )
        self.watched_episodes = {
            episode_id for episode_id, _ in self.known if episode_id is not None
        }
        self.times: dict[int | None, list[datetime]] = {}
        for episode_id, watched_at in self.known:
            self.times.setdefault(episode_id, []).append(watched_at)
        self.rows: list[WatchEvent] = []
        self.existing = 0

    def add(
        self, episode: Episode | None, when: datetime, *, day_only: bool = False
    ) -> None:
        """Queue a viewing unless the user already has it.

        Args:
            episode: The episode watched, None for a movie.
            when: The moment, in UTC.
            day_only: The moment is the noon of a bare day. It is then taken as
                there already when the same movie or episode has a viewing within
                ``DAY_ONLY_WINDOW`` of it, so importing again after a change of
                time zone adds nothing. A real moment is matched exactly.
        """
        episode_id = episode.pk if episode else None
        if (episode_id, when) in self.known or (
            day_only
            and any(
                abs(seen - when) < DAY_ONLY_WINDOW
                for seen in self.times.get(episode_id, ())
            )
        ):
            self.existing += 1
            return
        self.known.add((episode_id, when))
        self.times.setdefault(episode_id, []).append(when)
        if episode_id is not None:
            self.watched_episodes.add(episode_id)
        self.rows.append(
            WatchEvent(
                user=self.user, title=self.title, episode=episode, watched_at=when
            )
        )

    def save(self) -> None:
        """Create the queued events; a concurrent duplicate is ignored."""
        if self.rows:
            WatchEvent.objects.bulk_create(self.rows, ignore_conflicts=True)


class _TitleWriter:
    """Turns the viewings of a plan into watch events of one title."""

    def __init__(
        self, user: User, title: Title, plan: EntryPlan, now: datetime, today: date
    ) -> None:
        self.plan = plan
        self.title = title
        self.now = now
        self.today = today
        self.zone = user_zone(user.profile.timezone)
        self.viewings = _Viewings(user, title)
        self.flags: Counter[str] = Counter()
        self.episodes: list[Episode] = []
        self.aired: set[int] = set()
        if plan.kind != Title.Kind.MOVIE:
            self.episodes = list(
                Episode.objects.filter(season__title=title)
                .select_related('season')
                .order_by('season__number', 'number')
            )
            self.aired = {e.pk for e in aired_episodes(self.episodes, title, today)}
        self.main_ids = (
            set(main_episodes(title).values_list('pk', flat=True))
            if self.episodes
            else set()
        )

    def _moment(self, value: Moment) -> datetime | None:
        """Return the moment in UTC, or None (and count it) when it is future."""
        when = to_moment(value, self.zone)
        if when > self.now:
            self.flags['future'] += 1
            return None
        return when

    def _pools(self, show: str) -> list[list[Episode]]:
        """Return the episode lists to search, best first.

        One catalog title can hold seasons of several TMDB shows (an anime
        franchise), so numbers mean nothing without the show. With a ``show``
        its own seasons come first, then the seasons that name no show, never
        another show's; with none, every episode is searched.
        """
        if not show:
            return [self.episodes]
        return [
            [e for e in self.episodes if str(e.season.tmdb_tv_id) == show],
            [e for e in self.episodes if e.season.tmdb_tv_id is None],
        ]

    def _find(self, season: int, number: int, show: str) -> Episode | None:
        """Find an episode by TMDB numbers, else by catalog numbers.

        The catalog numbers are used only for an episode with no TMDB numbers
        (provider data without them); one that has them is a different episode
        when the numbers differ.
        """
        for pool in self._pools(show):
            for episode in pool:
                if (episode.tmdb_season_number, episode.tmdb_episode_number) == (
                    season,
                    number,
                ):
                    return episode
            for episode in pool:
                if (
                    episode.tmdb_season_number is None
                    and episode.tmdb_episode_number is None
                    and (episode.season.number, episode.number) == (season, number)
                ):
                    return episode
        return None

    def _season_episodes(self, season: int, show: str) -> list[Episode]:
        """Return the main episodes of a season: by TMDB number, else catalog number."""
        for pool in self._pools(show):
            main = [e for e in pool if e.pk in self.main_ids]
            found = [e for e in main if e.tmdb_season_number == season] or [
                e
                for e in main
                if e.tmdb_season_number is None and e.season.number == season
            ]
            if found:
                return found
        return []

    def movie_viewings(self) -> None:
        """Queue the viewings of a movie."""
        for value in self.plan.movie_viewings:
            when = self._moment(value)
            if when is not None:
                self.viewings.add(None, when, day_only=_is_day(value))

    def placeholder_viewings(self) -> None:
        """Queue the placeholder viewings, if the title has no viewing at all.

        Run after every other kind: a placeholder only stands for a viewing the
        file does not date, so it is never a rewatch of one the user has.
        """
        for value in self.plan.placeholder_viewings:
            if self.viewings.known:
                self.viewings.existing += 1
                continue
            when = self._moment(value)
            if when is not None:
                self.viewings.add(None, when)
                self.flags['import_dated'] += 1

    def episode_viewings(self) -> None:
        """Queue the watched episodes of a show."""
        for viewing in self.plan.episode_viewings:
            episode = self._find(viewing.season, viewing.episode, viewing.show)
            if episode is None:
                self.flags['episode_not_found'] += 1
            elif episode.pk not in self.aired:
                self.flags['not_aired'] += 1
            else:
                when = self._moment(viewing.when)
                if when is not None:
                    self.viewings.add(episode, when, day_only=_is_day(viewing.when))

    def season_marks(self) -> None:
        """Queue a viewing for each aired main episode of a marked season.

        Episodes that have a viewing (of any time) are left as they are.
        """
        for mark in self.plan.season_marks:
            episodes = self._season_episodes(mark.season, mark.show)
            if not episodes:
                self.flags['episode_not_found'] += 1
                continue
            aired = [e for e in episodes if e.pk in self.aired]
            if not aired:
                self.flags['not_aired'] += 1
                continue
            when = self._moment(mark.when)
            if when is None:
                continue
            for episode in aired:
                if episode.pk in self.viewings.watched_episodes:
                    self.viewings.existing += 1
                else:
                    self.viewings.add(episode, when)

    def anime_parts(self) -> None:
        """Queue the first ``progress`` aired episodes of each MAL entry."""
        for part in self.plan.anime_parts:
            season = self._anime_season(part.mal_id)
            if season is None:
                self.flags['anime_season_not_found'] += 1
            elif part.when is None:
                self.flags['bad_date'] += 1
            else:
                self._mark_first(season, part.progress, part.when)

    def _anime_season(self, mal_id: str) -> Season | None:
        """Return the season of the title that the MAL id maps to."""
        if not (mal_id.isascii() and mal_id.isdigit()):
            return None
        return (
            Season.objects.filter(
                title=self.title,
                anilist_id__in=AnimeMapping.objects.filter(mal_id=int(mal_id)).values(
                    'anilist_id'
                ),
            )
            .order_by('number')
            .first()
        )

    def _mark_first(self, season: Season, progress: int, value: Moment) -> None:
        """Queue the first ``progress`` aired episodes of ``season`` at ``value``.

        Episodes the user already has a viewing of are counted, not written again.
        """
        own = [e for e in self.episodes if e.season_id == season.pk]
        aired = [e for e in own if e.pk in self.aired]
        chosen = aired[:progress]
        if len(chosen) < progress:
            # Episodes that exist but have not aired, or that the catalog lacks.
            self.flags[
                'not_aired' if len(own) > len(aired) else 'episode_not_found'
            ] += progress - len(chosen)
        when = self._moment(value) if chosen else None
        if when is not None:
            for episode in chosen:
                # Like a season mark: an episode with any viewing is left alone,
                # so an updated export adds no rewatch of the earlier ones.
                if episode.pk in self.viewings.watched_episodes:
                    self.viewings.existing += 1
                else:
                    self.viewings.add(episode, when)

    def incomplete(self) -> bool:
        """Return whether a Completed title has fewer watched than aired episodes."""
        if self.plan.status != LibraryEntry.Status.COMPLETED or not self.main_ids:
            return False
        aired = self.main_ids & self.aired
        return len(self.main_ids & self.viewings.watched_episodes) < len(aired)


def _write_entry(user: User, title: Title, plan: EntryPlan, overwrite: bool) -> str:
    """Create, keep or overwrite the user's library entry; return what happened."""
    entry, created = LibraryEntry.objects.get_or_create(
        user=user,
        title=title,
        defaults={
            'status': plan.status or LibraryEntry.Status.WATCHING,
            'score': plan.score,
            'note': plan.note,
        },
    )
    if created:
        return 'added'
    if not overwrite:
        return 'kept'
    if plan.status:
        entry.status = plan.status
    if plan.score > 0:
        entry.score = plan.score
    if plan.note:
        entry.note = plan.note
    entry.save(update_fields=['status', 'score', 'note', 'updated_at'])
    return 'overwritten'


def _settle_entry(user: User, title: Title) -> None:
    """Give the series entry the status its viewings call for (Watching or Completed)."""
    entry = LibraryEntry.objects.for_user(user).get(title=title)
    state = progress(user, title)
    status = settled_status(entry.status, state.watched, state.total)
    if status != entry.status:
        entry.status = status
        entry.save(update_fields=['status', 'updated_at'])


def write_title(
    user: User,
    title: Title,
    plan: EntryPlan,
    *,
    overwrite: bool,
    now: datetime,
    today: date,
) -> WriteResult:
    """Write the library entry and the watch events of one title, atomically.

    A new entry is created as in the file (an empty status is ``watching``). An
    existing entry is kept unless ``overwrite``, which replaces the status, the
    score and the note by the file's non-empty ones only. Viewings are only
    ever added: ones the user already has are counted and left alone, so a
    second run of the same plan adds nothing.

    Args:
        user: The owner of the library.
        title: The catalog title the plan resolved to.
        plan: The merged plan of the title.
        overwrite: Whether the file wins over an existing entry.
        now: The current moment; later viewings are skipped.
        today: The current date in the user's zone; unaired episodes are skipped.

    Returns:
        What happened to the entry and the viewings, with the per-title facts.
    """
    with transaction.atomic():
        entry = _write_entry(user, title, plan, overwrite)
        writer = _TitleWriter(user, title, plan, now, today)
        writer.movie_viewings()
        writer.episode_viewings()
        writer.season_marks()
        writer.anime_parts()
        writer.placeholder_viewings()
        writer.viewings.save()
        if writer.incomplete():
            writer.flags['incomplete'] += 1
        if title.kind != Title.Kind.MOVIE:
            _settle_entry(user, title)
    logger.info(
        'Wrote title %s: entry %s, %s viewings added, %s existing',
        title.pk,
        entry,
        len(writer.viewings.rows),
        writer.viewings.existing,
    )
    return WriteResult(
        entry=entry,
        viewings_added=len(writer.viewings.rows),
        viewings_existing=writer.viewings.existing,
        flags=dict(writer.flags),
    )
