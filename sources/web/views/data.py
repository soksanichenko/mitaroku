"""The Import and Export pages of the settings.

Import: upload a file, follow the job, read its report. Export: download the
library as a JSON backup or a Yamtrack CSV.
"""

from dataclasses import dataclass, field

from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_GET, require_POST
from exports import LOSSES, backup
from exports import yamtrack as yamtrack_export
from imports import limits, report
from imports.models import ImportJob
from imports.runner import (
    ImportBusy,
    ImportLimit,
    ProviderNotConfigured,
    UploadTooLarge,
    start_import,
)
from imports.yamtrack import FormatError
from notifications.moments import user_zone

# What the lists of the report are called and why their entries are there.
BUCKET_TEXTS = {
    'skipped_type': (
        _('Left out: other kinds of media'),
        _('Only movies, TV shows and anime are imported. The kind is shown.'),
    ),
    'unmatched': (
        _('Not found'),
        _('No matching title was found, so these were not imported.'),
    ),
    'ambiguous': (
        _('Several matches'),
        _(
            'Several titles fit these names, so none was picked and they were not imported.'
        ),
    ),
    'failed': (
        _('Failed'),
        _('These could not be imported. Import the file again to retry them.'),
    ),
    'import_dated': (
        _('Dated by the import'),
        _(
            'The file has no watch date for these, so the viewing is dated to the day it was added to the tracker.'
        ),
    ),
    'anime_approximated': (
        _('Anime progress approximated'),
        _(
            'The file only has the number of watched episodes, so their dates are approximate.'
        ),
    ),
    'notes_cut': (
        _('Notes shortened'),
        _('These notes were longer than the limit and were cut.'),
    ),
    'incomplete': (
        _('Partly imported'),
        _('Some watched episodes of these were not imported.'),
    ),
    'unreadable_dates': (
        _('Unreadable dates'),
        _('Some dates or rows of these could not be read and were left out.'),
    ),
    'unaired': (
        _('Not aired yet'),
        _('Episodes marked as watched before they aired were left out.'),
    ),
}
REASONS = {
    'provider': _('a title database did not answer'),
    'error': _('it could not be written'),
    'not_aired': _('not aired yet'),
    'future': _('dated in the future'),
    'episode_not_found': _('an episode was not found'),
    'anime_season_not_found': _('a season was not found'),
    'bad_date': _('unreadable date'),
    'bad_episode_row': _('unreadable episode row'),
}
COUNT_LABELS = (
    ('rows', _('Rows in the file')),
    ('entries', _('Titles in the file')),
    ('titles_created', _('Titles new to the catalog')),
    ('entries_added', _('Added to your library')),
    ('entries_kept', _('Kept as they were')),
    ('entries_overwritten', _('Overwritten')),
    ('viewings_added', _('Viewings added')),
    ('viewings_existing', _('Viewings already there')),
)
STATE_LABELS = {
    ImportJob.State.QUEUED: _('Waiting to start'),
    ImportJob.State.RUNNING: _('Importing'),
    ImportJob.State.DONE: _('Finished'),
    ImportJob.State.STOPPED: _('Stopped'),
    ImportJob.State.FAILED: _('Failed'),
}
STOP_TEXTS = {
    'provider': _(
        'The title databases stopped answering, so the import was stopped. '
        'Nothing was added to your library yet. The titles found so far are '
        'remembered, so running the import again is faster. Try again later.'
    ),
    'error': _('The import failed because of an error. Try again later.'),
    'stale': _('The import was lost: nothing had been done for too long. Try again.'),
    'unavailable': _('The import could not be queued. Try again later.'),
}


@dataclass
class ReportSection:
    """One list of the report, ready for the template.

    Attributes:
        key: The bucket name.
        title: What the list is called.
        text: Why its entries are there.
        items: ``(name, reason)`` pairs; the reason may be empty.
        more: How many entries did not fit under the cap of the list.
    """

    key: str
    title: str
    text: str
    items: list[tuple[str, str]] = field(default_factory=list)
    more: int = 0


@dataclass
class JobView:
    """A job with what the template needs to draw it.

    Attributes:
        job: The job, loaded without its payload.
        state_label: The translated state.
        polling: Whether the fragment keeps asking for its own update.
        stop_text: Why a stopped or failed job ended, or an empty string.
        counts: ``(label, value)`` pairs of the counters.
        sections: The lists of the report; only of a finished job.
    """

    job: ImportJob
    state_label: str
    polling: bool
    stop_text: str
    counts: list[tuple[str, int]]
    sections: list[ReportSection]


def _sections(job: ImportJob) -> list[ReportSection]:
    """Return the lists of the report of ``job``, in the order of the buckets.

    The names come from the uploaded file: the template escapes them.
    """
    lists = job.report.get('lists', {})
    more = job.report.get('more', {})
    sections = []
    for bucket in report.BUCKETS:
        items = lists.get(bucket)
        if not items:
            continue
        title, text = BUCKET_TEXTS[bucket]
        # The reason of a skipped entry is its kind in the file, as written there.
        sections.append(
            ReportSection(
                key=bucket,
                title=str(title),
                text=str(text),
                items=[
                    (
                        item['name'],
                        item['reason']
                        if bucket == 'skipped_type'
                        else str(REASONS.get(item['reason'], '')),
                    )
                    for item in items
                ],
                more=more.get(bucket, 0),
            )
        )
    return sections


def job_view(job: ImportJob) -> JobView:
    """Prepare ``job`` for ``_import_job.html``."""
    finished = job.is_finished
    return JobView(
        job=job,
        state_label=str(STATE_LABELS[job.state]),
        polling=not finished,
        stop_text=str(STOP_TEXTS.get(job.stop_reason, '')) if finished else '',
        counts=[(str(label), job.counts.get(key, 0)) for key, label in COUNT_LABELS],
        sections=_sections(job) if finished else [],
    )


def _recent_jobs(request: HttpRequest) -> list[ImportJob]:
    """Return the jobs of the user from the retention window, newest first.

    The uploaded bytes (up to 20 MiB) and the resolved ids are never loaded.
    """
    return list(
        ImportJob.objects.for_user(request.user)
        .defer('payload', 'resolved')
        .filter(created_at__gte=timezone.now() - limits.RETENTION)
        .order_by('-created_at', '-pk')
    )


def _render_page(
    request: HttpRequest, error: str = '', status: int = 200
) -> HttpResponse:
    """Render the Import page: the form, the error if any and the recent jobs."""
    views = [job_view(job) for job in _recent_jobs(request)]
    return render(
        request,
        'web/import.html',
        {
            'error': error,
            'latest': views[0] if views else None,
            'past': views[1:],
            'max_mb': limits.MAX_UPLOAD_BYTES // (1024 * 1024),
        },
        status=status,
    )


@require_GET
def import_page(request: HttpRequest) -> HttpResponse:
    """Show the upload form and the user's imports of the last 7 days.

    Args:
        request: The GET request.

    Returns:
        The page; the newest import is drawn with its report.
    """
    return _render_page(request)


def _refusal(request: HttpRequest) -> str:
    """Return why the upload cannot start an import, or an empty string."""
    upload = request.FILES.get('file')
    if upload is None:
        return gettext('Choose a file to import.')
    if not upload.name.lower().endswith('.csv'):
        return gettext('The file must be a .csv export from Yamtrack.')
    if upload.size == 0:
        return gettext('The file is empty.')
    return ''


@require_POST
def import_start(request: HttpRequest) -> HttpResponse:
    """Check the uploaded file and queue an import of it.

    Args:
        request: The multipart POST: ``file`` and the ``overwrite`` checkbox.

    Returns:
        A redirect to the page once the job is queued (post/redirect/get), or the
        page with the reason and a 400 when nothing was queued. The message of a
        ``FormatError`` is short English text that names columns: shown as is.
    """
    error = _refusal(request)
    if error:
        return _render_page(request, error, status=400)
    # One byte over the cap is enough for start_import to refuse the file.
    data = request.FILES['file'].read(limits.MAX_UPLOAD_BYTES + 1)
    try:
        start_import(request.user, data, overwrite=bool(request.POST.get('overwrite')))
    except UploadTooLarge:
        error = gettext('The file is too large. The limit is %(mb)s MB.') % {
            'mb': limits.MAX_UPLOAD_BYTES // (1024 * 1024)
        }
    except FormatError as exc:
        error = str(exc)
    except ProviderNotConfigured:
        error = gettext('Import needs a TMDB key on the server; ask the administrator.')
    except ImportBusy:
        error = gettext('An import is already in progress. Wait for it to finish.')
    except ImportLimit:
        error = gettext(
            'You have started too many imports in the last 24 hours. Try again later.'
        )
    if error:
        return _render_page(request, error, status=400)
    return HttpResponseRedirect(reverse('import_page'))


@require_GET
def import_job(request: HttpRequest, pk: int) -> HttpResponse:
    """Return the fragment of one import, which polls itself while it is active.

    Args:
        request: The GET request.
        pk: Primary key of the job; a job of another user is a 404.

    Returns:
        The fragment, uncacheable. Only an active job carries the poll trigger.
    """
    job = get_object_or_404(
        ImportJob.objects.for_user(request.user).defer('payload', 'resolved'), pk=pk
    )
    response = render(request, 'web/_import_job.html', {'item': job_view(job)})
    response['Cache-Control'] = 'no-store'
    return response


# The formats of the Export page: key, name, what it is for.
EXPORT_FORMATS = (
    (
        'json',
        _('JSON backup'),
        _('Your whole library in one file, to keep as a backup.'),
    ),
    (
        'yamtrack',
        _('Yamtrack CSV'),
        _('Your library as a Yamtrack file, to move it to Yamtrack.'),
    ),
)


@require_GET
def export_page(request: HttpRequest) -> HttpResponse:
    """Show the two export formats, what each one loses and a download button.

    Args:
        request: The GET request.

    Returns:
        The page. It shows no data of the user.
    """
    formats = [
        {'key': key, 'name': name, 'text': text, 'losses': LOSSES[key]}
        for key, name, text in EXPORT_FORMATS
    ]
    return render(request, 'web/export.html', {'formats': formats})


@require_GET
def export_download(request: HttpRequest) -> HttpResponse:
    """Download the library of the user in the format of ``?format=``.

    Args:
        request: The GET request; ``format`` is ``json`` or ``yamtrack``.

    Returns:
        The file as an attachment named after the day in the user's zone and
        never cached. The CSV is streamed. An unknown format is a 400.
    """
    now = timezone.now()
    day = now.astimezone(user_zone(request.user.profile.timezone)).date()
    fmt = request.GET.get('format')
    if fmt == 'json':
        response = HttpResponse(
            backup.dumps(request.user, now), content_type='application/json'
        )
        name = f'mitaroku-backup-{day}.json'
    elif fmt == 'yamtrack':
        response = StreamingHttpResponse(
            yamtrack_export.lines(request.user, now),
            content_type='text/csv; charset=utf-8',
        )
        name = f'mitaroku-yamtrack-{day}.csv'
    else:
        return HttpResponseBadRequest('Unknown format.')
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    response['Cache-Control'] = 'no-store'
    return response
