"""Rows read from an import file, independent of the tracker they came from."""

from dataclasses import dataclass
from datetime import date, datetime

# A ``date`` is a day without a time; a ``datetime`` is always timezone-aware.
Moment = date | datetime


@dataclass(frozen=True)
class Row:
    """One data row of an import file.

    Attributes:
        line: Line of the file the row starts on (the header is line 1).
        media_type: ``movie``, ``tv``, ``season``, ``episode`` or ``anime``.
        source: Provider the ``media_id`` belongs to (``tmdb`` or ``mal``).
        media_id: Provider id, possibly empty.
        title: Title as written in the file.
        season: Season number, if the row has one.
        episode: Episode number, if the row has one.
        score: Whole score from 0 to 10; 0 is unrated.
        status: A ``LibraryEntry.Status`` value, or ``''`` when unknown or empty.
        note: Free-text note.
        progress: Number of watched units as written in the file.
        end: Date or moment the row says the title was finished.
        imported_at: Moment the row was added to the source tracker.
        bad_date: Whether the ``end`` cell had a value that could not be read.
    """

    line: int
    media_type: str
    source: str
    media_id: str
    title: str
    season: int | None
    episode: int | None
    score: int
    status: str
    note: str
    progress: int
    end: Moment | None
    imported_at: datetime | None
    bad_date: bool


@dataclass(frozen=True)
class Skipped:
    """A row left out because its kind is not tracked.

    Attributes:
        media_type: The kind as written in the file.
        title: Title as written in the file.
        reason: Why the row was left out (``type``).
    """

    media_type: str
    title: str
    reason: str


@dataclass
class ParsedFile:
    """The content of an import file.

    Attributes:
        rows: Rows of tracked kinds, in file order.
        skipped: Rows left out.
    """

    rows: list[Row]
    skipped: list[Skipped]
