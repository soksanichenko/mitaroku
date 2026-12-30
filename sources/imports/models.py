"""Background imports of a user's library from another tracker.

Every read goes through ``objects.for_user(user)``. The model is deliberately
not registered in the admin: it is user data.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone
from tracking.models import UserScopedManager


class ImportJob(models.Model):
    """One import of an uploaded file, processed by background chunks.

    The job first resolves every title of the file (``resolve`` phase, results in
    ``resolved``: ``"provider:id"`` to a title id or a reason string), then writes
    the library entries and watch events (``write`` phase). ``cursor`` is the
    position inside the current phase and ``total`` the number of entry plans.
    ``payload`` holds the uploaded bytes and is cleared when the job ends.
    ``stop_reason`` explains a ``stopped`` or ``failed`` job. ``touched_at`` is the
    last moment a chunk saved progress: a job that nobody touches is lost.
    """

    class Format(models.TextChoices):
        YAMTRACK = 'yamtrack'

    class State(models.TextChoices):
        QUEUED = 'queued'
        RUNNING = 'running'
        DONE = 'done'
        STOPPED = 'stopped'
        FAILED = 'failed'

    class Phase(models.TextChoices):
        RESOLVE = 'resolve'
        WRITE = 'write'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='import_jobs',
    )
    format = models.CharField(max_length=16, choices=Format, default=Format.YAMTRACK)
    overwrite = models.BooleanField(default=False)
    state = models.CharField(max_length=10, choices=State, default=State.QUEUED)
    phase = models.CharField(max_length=10, choices=Phase, default=Phase.RESOLVE)
    cursor = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    resolved = models.JSONField(default=dict)
    payload = models.BinaryField(null=True)
    counts = models.JSONField(default=dict)
    report = models.JSONField(default=dict)
    stop_reason = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    touched_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    objects = UserScopedManager()

    @property
    def is_finished(self) -> bool:
        """Whether the job has ended, successfully or not."""
        return self.state in (self.State.DONE, self.State.STOPPED, self.State.FAILED)

    def __str__(self) -> str:
        return f'{self.user} / {self.format} [{self.state}]'
