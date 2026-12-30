"""Helpers over the report and the counters of an ``ImportJob``.

The report is a plain dict so it can live in a JSON column::

    {'lists': {bucket: [{'name': ..., 'reason': ...}, ...]},
     'more': {bucket: how many entries did not fit under the cap}}
"""

from . import limits

BUCKETS = (
    'skipped_type',
    'unmatched',
    'ambiguous',
    'failed',
    'import_dated',
    'anime_approximated',
    'notes_cut',
    'incomplete',
    'unreadable_dates',
    'unaired',
)
COUNTS = (
    'rows',
    'entries',
    'titles_created',
    'entries_added',
    'entries_kept',
    'entries_overwritten',
    'viewings_added',
    'viewings_existing',
)


# A listed name or reason is cut to this many characters: the lists are capped by
# entry count, so the text of an entry must be bounded too.
MAX_TEXT = 200


def new_counts() -> dict[str, int]:
    """Return counters that are all zero."""
    return dict.fromkeys(COUNTS, 0)


def add(job_report: dict, bucket: str, name: str, reason: str) -> None:
    """Append an entry to a bucket of the report.

    Args:
        job_report: The report of a job, changed in place.
        bucket: One of ``BUCKETS``.
        name: What the entry is called in the file.
        reason: Why it is listed; a short machine-readable key.

    ``name`` and ``reason`` are cut to ``MAX_TEXT`` characters. Past
    ``limits.REPORT_LIST_CAP`` entries in a bucket the entry is only
    counted under ``more``, so the report stays small however large the file is.
    """
    items = job_report.setdefault('lists', {}).setdefault(bucket, [])
    if len(items) < limits.REPORT_LIST_CAP:
        items.append({'name': name[:MAX_TEXT], 'reason': reason[:MAX_TEXT]})
        return
    more = job_report.setdefault('more', {})
    more[bucket] = more.get(bucket, 0) + 1


def bump(counts: dict, key: str, by: int = 1) -> None:
    """Add ``by`` to a counter, creating it when missing."""
    counts[key] = counts.get(key, 0) + by
