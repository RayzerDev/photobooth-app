from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from photobooth.appconfig import appconfig
from photobooth.services.acquisition import AcquisitionService
from photobooth.services.processing import ProcessingService
from photobooth.services.processor.collage import JobModelCollage
from photobooth.services.sse.sse_ import SseEventProcessStateinfo


def _run_collage(tmp_path: Path, results: list, approval: bool = False):
    """runs a collage job up to its processing; results: one entry per trigger, an exception or None for a photo"""
    config = appconfig.actions.collage[0]
    config.jobcontrol.ask_approval_each_capture = approval
    config.jobcontrol.approve_autoconfirm_timeout = 0.1
    config.jobcontrol.countdown_capture = config.jobcontrol.countdown_capture_second_following = 0
    taken: list[Path] = []

    def shoot():
        result = results.pop(0) if results else None
        if result:
            raise result
        taken.append(tmp_path / f"{len(taken)}.jpg")
        taken[-1].touch()
        return taken[-1]

    acquisition = Mock(spec=AcquisitionService)
    acquisition.wait_for_still_file.side_effect = shoot
    service = ProcessingService(acquisition, Mock(), Mock())
    # the state machine binds the callbacks when the job is created
    with patch.object(JobModelCollage, "on_enter_completed", lambda self: None):
        service._workflow_jobmodel = job = JobModelCollage(config, acquisition)
        service._process_fun()
    return job, taken, acquisition.wait_for_still_file.call_count


@pytest.mark.parametrize("approval", [False, True])
def test_failed_pose_is_taken_again_and_keeps_the_others(tmp_path: Path, approval: bool):
    job, taken, triggers = _run_collage(tmp_path, [None, RuntimeError("refused")], approval)
    total = job.total_captures_to_take
    assert total >= 2
    assert triggers == total + 1
    assert [s.captures[0].filepath for s in job._capture_sets] == taken
    assert len(taken) == total and all(p.exists() for p in taken)


def test_pose_failing_again_ends_the_job_without_leftovers(tmp_path: Path):
    _, taken, triggers = _run_collage(tmp_path, [None, RuntimeError("refused"), RuntimeError("refused")])
    assert triggers == 3
    assert len(taken) == 1 and not taken[0].exists()


def test_camera_not_answering_is_not_retried(tmp_path: Path):
    _, _, triggers = _run_collage(tmp_path, [TimeoutError()])
    assert triggers == 1


def test_connecting_client_is_told_idle():
    with patch("photobooth.services.processing.sse_service.dispatch_event") as dispatch:
        ProcessingService(Mock(), Mock(), Mock()).initial_emit()
    event = dispatch.call_args.args[0]
    assert isinstance(event, SseEventProcessStateinfo)
    assert event.data == "{}"
