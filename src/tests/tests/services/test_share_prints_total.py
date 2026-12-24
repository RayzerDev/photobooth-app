import subprocess
import threading
import time
from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.container import Container, container
from photobooth.database.models import Mediaitem
from photobooth.services.config.groups.share import ShareConfigurationSet, ShareProcessing, ShareProcessingParameters
from photobooth.services.config.models.trigger import Trigger
from photobooth.services.share import LKBOOTH_PRINTS_TOTAL_KEY

PRINT_CMD = "echo {filename} {printer_name} {copies}"


def _action(name: str, command: str, ask: bool = False, valid_max: str = "5") -> ShareConfigurationSet:
    params = [ShareProcessingParameters(valid_max=valid_max)] if "{copies}" in command else []
    return ShareConfigurationSet(
        name=name,
        handles_images_only=False,
        processing=ShareProcessing(share_command=command, share_blocked_time=0, ask_user_for_parameter_input=ask, parameters=params),
        trigger=Trigger(),
    )


@pytest.fixture(scope="function")
def _container() -> Generator[Container, None, None]:
    appconfig.share.sharing_enabled = True
    appconfig.share.actions.clear()
    appconfig.share.actions.append(_action("direct", PRINT_CMD))
    appconfig.share.actions.append(_action("copies", PRINT_CMD, ask=True))
    appconfig.share.actions.append(_action("mail", "echo {filename}"))
    container.share_service.limit_counter_reset_all()
    container.start()
    yield container
    container.stop()
    appconfig.share.lkbooth_max_prints_total = 0


def _share(c: Container, index: int, params: dict[str, str] | None = None):
    c.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), index, params)


@patch("photobooth.services.share.run_command")
def test_limit_counts_copies_across_print_actions(mock_run, _container: Container):
    appconfig.share.lkbooth_max_prints_total = 5
    _share(_container, 0)
    _share(_container, 1, {"copies": "3"})
    assert _container.share_service.prints_total_remaining() == 1

    with pytest.raises(BlockingIOError, match="1 print.s. left, 2 requested"):
        _share(_container, 1, {"copies": "2"})
    assert mock_run.call_count == 2

    _share(_container, 0)
    with pytest.raises(BlockingIOError):
        _share(_container, 0)
    assert _container.share_service.prints_total_remaining() == 0


@patch("photobooth.services.share.run_command")
def test_non_print_action_not_counted_nor_blocked(mock_run, _container: Container):
    appconfig.share.lkbooth_max_prints_total = 1
    _share(_container, 0)
    _share(_container, 2)
    _share(_container, 2)
    assert _container.share_service.prints_total_used() == 1


@patch("photobooth.services.share.run_command")
def test_zero_means_unlimited_but_still_counts(mock_run, _container: Container):
    for _ in range(4):
        _share(_container, 1, {"copies": "5"})
    assert _container.share_service.prints_total_remaining() is None
    assert _container.share_service.prints_total_used() == 20


@patch("photobooth.services.share.run_command")
def test_reset_field_restores_quota(mock_run, _container: Container):
    appconfig.share.lkbooth_max_prints_total = 1
    _share(_container, 0)
    with pytest.raises(BlockingIOError):
        _share(_container, 0)

    _container.share_service.limit_counter_reset(LKBOOTH_PRINTS_TOTAL_KEY)
    _share(_container, 0)


@patch("photobooth.services.share.run_command")
def test_interval_record_exposes_remaining(mock_run, _container: Container):
    assert _container.information_service.get_interval_inforecord().lkbooth_prints_remaining is None
    appconfig.share.lkbooth_max_prints_total = 4
    _share(_container, 1, {"copies": "3"})
    assert _container.information_service.get_interval_inforecord().lkbooth_prints_remaining == 1


def _image(tmp_path: Path, size: tuple[int, int]) -> Mediaitem:
    path = tmp_path / f"{size[0]}x{size[1]}.jpg"
    Image.new("RGB", size).save(path)
    return Mediaitem(media_type="image", processed=path)


@pytest.mark.parametrize(
    ("size", "copies", "expected"),
    [((100, 300), "1", 1), ((300, 100), "3", 3), ((150, 100), "1", 1)],
)
@patch("photobooth.services.share.run_command")
def test_strip_sheet_counts_one(mock_run, _container: Container, tmp_path: Path, size, copies, expected):
    _container.share_service.share(_image(tmp_path, size), 1, {"copies": copies})
    assert _container.share_service.prints_total_used() == expected


@patch("photobooth.services.share.run_command")
def test_strip_allowed_when_one_left(mock_run, _container: Container, tmp_path: Path):
    appconfig.share.lkbooth_max_prints_total = 1
    _container.share_service.share(_image(tmp_path, (100, 200)), 0)
    mock_run.assert_called_once()
    assert _container.share_service.prints_total_remaining() == 0


@patch("photobooth.services.share.run_command")
def test_two_requests_at_once_cannot_both_take_the_last_print(mock_run, _container: Container):
    appconfig.share.lkbooth_max_prints_total = 1
    mock_run.side_effect = lambda command, timeout: time.sleep(0.3) or subprocess.CompletedProcess(command, 0, b"", b"")
    refused = []

    def request():
        try:
            _share(_container, 0)
        except BlockingIOError as exc:
            refused.append(exc)

    threads = [threading.Thread(target=request) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert mock_run.call_count == 1
    assert len(refused) == 1
    assert _container.share_service.prints_total_used() == 1
