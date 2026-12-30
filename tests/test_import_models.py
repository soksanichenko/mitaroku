import pytest
from imports.models import ImportJob


@pytest.mark.django_db
def test_defaults(alice):
    job = ImportJob.objects.create(user=alice, payload=b'a,b\n')
    job.refresh_from_db()
    assert job.format == ImportJob.Format.YAMTRACK
    assert job.state == ImportJob.State.QUEUED
    assert job.phase == ImportJob.Phase.RESOLVE
    assert job.cursor == 0
    assert bytes(job.payload) == b'a,b\n'
    assert not job.is_finished


@pytest.mark.django_db
def test_for_user_scopes(alice, bob):
    job = ImportJob.objects.create(user=alice)
    assert list(ImportJob.objects.for_user(alice)) == [job]
    assert not ImportJob.objects.for_user(bob).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('state', 'finished'),
    [
        (ImportJob.State.QUEUED, False),
        (ImportJob.State.RUNNING, False),
        (ImportJob.State.DONE, True),
        (ImportJob.State.STOPPED, True),
        (ImportJob.State.FAILED, True),
    ],
)
def test_finished_states(alice, state, finished):
    job = ImportJob.objects.create(user=alice, state=state)
    assert job.is_finished is finished
