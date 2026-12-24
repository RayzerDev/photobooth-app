import logging
import sys
import threading
import time
import uuid
from types import ModuleType
from unittest import mock

import pytest

from photobooth.services.config.groups.cameras import Gphoto2Parameters, GroupCameraGphoto2


class FakeGPhoto2Error(Exception):
    pass


def _fake_gp_module() -> ModuleType:
    gp = ModuleType("gphoto2")
    for idx, name in enumerate(
        [
            "GP_WIDGET_WINDOW",
            "GP_WIDGET_SECTION",
            "GP_WIDGET_TEXT",
            "GP_WIDGET_RANGE",
            "GP_WIDGET_TOGGLE",
            "GP_WIDGET_RADIO",
            "GP_WIDGET_MENU",
            "GP_WIDGET_BUTTON",
            "GP_WIDGET_DATE",
        ]
    ):
        setattr(gp, name, idx)
    for idx, name in enumerate(
        ["GP_EVENT_UNKNOWN", "GP_EVENT_TIMEOUT", "GP_EVENT_FILE_ADDED", "GP_EVENT_FOLDER_ADDED", "GP_EVENT_CAPTURE_COMPLETE", "GP_EVENT_FILE_CHANGED"]
    ):
        setattr(gp, name, idx)
    gp.GPhoto2Error = FakeGPhoto2Error
    gp.Camera = mock.MagicMock()
    gp.Context = mock.MagicMock()
    gp.__version__ = "mock"
    gp.GP_VERSION_VERBOSE = 0
    gp.gp_library_version = mock.MagicMock(return_value="mock")
    gp.gp_port_library_version = mock.MagicMock(return_value="mock")
    gp.check_result = mock.MagicMock()
    gp.use_python_logging = mock.MagicMock()
    gp.GP_FILE_TYPE_NORMAL = 1
    gp.GP_LOG_ERROR, gp.GP_LOG_DEBUG, gp.GP_LOG_VERBOSE, gp.GP_LOG_DATA = 0, 1, 2, 3
    return gp


@pytest.fixture
def backend_module():
    fake_gp = _fake_gp_module()
    with mock.patch.dict(sys.modules, {"gphoto2": fake_gp}):
        sys.modules.pop("photobooth.services.backends.gphoto2", None)
        import photobooth.services.backends.gphoto2 as module

        yield module, fake_gp
    sys.modules.pop("photobooth.services.backends.gphoto2", None)


def _make_backend(module, fake_gp, init_side_effect):
    backend = module.Gphoto2Backend(GroupCameraGphoto2())
    backend.CAMERA_READY_POLL_INTERVAL = 0
    camera = mock.MagicMock()
    camera.init.side_effect = init_side_effect
    fake_gp.Camera = mock.MagicMock(return_value=camera)
    return backend, camera


def test_default_iso_is_fixed_400():
    iso = [p for p in GroupCameraGphoto2().parameterset_device_init if p.name == "iso"]
    assert iso and iso[0].value == "400" and iso[0].enabled


def test_setup_waits_until_camera_ready_with_single_log(backend_module, caplog):
    module, fake_gp = backend_module
    errors = [FakeGPhoto2Error("[-105] Unknown model")] * 3 + [None]
    backend, camera = _make_backend(module, fake_gp, errors)

    with caplog.at_level(logging.INFO, logger=module.__name__):
        backend.setup_resource()

    assert camera.init.call_count == 4
    waiting = [r for r in caplog.records if "waiting up to" in r.getMessage()]
    assert len(waiting) == 1


def test_setup_raises_connectionerror_after_timeout(backend_module):
    module, fake_gp = backend_module
    backend, camera = _make_backend(module, fake_gp, FakeGPhoto2Error("[-110] I/O in progress"))
    backend.CAMERA_READY_TIMEOUT = 0

    with pytest.raises(ConnectionError):
        backend.setup_resource()
    assert camera.init.call_count == 1


def test_setup_stops_waiting_when_service_stopped(backend_module):
    module, fake_gp = backend_module
    backend, camera = _make_backend(module, fake_gp, FakeGPhoto2Error("[-105] Unknown model"))
    backend._stop_event = threading.Event()
    backend._stop_event.set()

    with pytest.raises(ConnectionError):
        backend.setup_resource()
    assert camera.init.call_count == 1


def test_invalid_choice_keeps_camera_value_and_logs_once(backend_module, caplog):
    module, fake_gp = backend_module
    backend, _ = _make_backend(module, fake_gp, None)

    child = mock.MagicMock()
    child.get_readonly.return_value = False
    child.get_type.return_value = fake_gp.GP_WIDGET_RADIO
    child.get_name.return_value = "iso"
    child.get_value.return_value = "Auto"
    child.get_choices.return_value = ["100", "200", "800"]
    camera_config = mock.MagicMock()
    camera_config.get_child_by_name.return_value = child
    backend._camera = mock.MagicMock()
    backend._camera.get_config.return_value = camera_config

    params = [Gphoto2Parameters(name="iso", value="400")]
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        backend._handle_switchmode(params)
        backend._handle_switchmode(params)

    child.set_value.assert_not_called()
    assert backend._camera.set_config.call_count == 2
    assert len([r for r in caplog.records if "is not an option for 'iso'" in r.getMessage()]) == 1


def test_refused_trigger_is_retried_once_then_dropped(backend_module):
    module, fake_gp = backend_module
    backend, _ = _make_backend(module, fake_gp, [None])
    req = module.StillRequest(uuid.uuid4(), subdevice_index=0)
    exc = FakeGPhoto2Error("[-110] I/O in progress")

    assert backend._retry_still_request(req, exc) is True
    assert list(backend._hires_queue) == [req]
    backend._hires_queue.clear()
    assert backend._retry_still_request(req, exc) is False
    assert not backend._hires_queue


def test_still_wait_covers_a_refused_trigger_and_its_retry(backend_module):
    module, fake_gp = backend_module
    backend, _ = _make_backend(module, fake_gp, [None])
    assert backend._still_wait_timeout() > 2 * 10


class _Event:
    def __init__(self, folder, name):
        self.folder, self.name = folder, name


def _eos_backend(module, fake_gp, files_on):
    """Backend whose camera adds a file only after the release values listed in files_on."""
    backend, camera = _make_backend(module, fake_gp, [None])
    backend._eos_supported = True
    backend.AF_TIMEOUT_S = backend.MF_TIMEOUT_S = 0.05
    presses = []
    backend._eos_release = presses.append
    fake_gp.GP_EVENT_FILE_ADDED = module.gp.GP_EVENT_FILE_ADDED

    def wait_for_event(_timeout):
        if presses and presses[-1] in files_on:
            files_on.remove(presses[-1])
            return module.gp.GP_EVENT_FILE_ADDED, _Event("/", "capt0000.jpg")
        return module.gp.GP_EVENT_TIMEOUT, None

    camera.wait_for_event.side_effect = wait_for_event
    backend._camera = camera
    return backend, presses


def test_eos_focus_found_shoots_with_autofocus(backend_module):
    module, fake_gp = backend_module
    backend, presses = _eos_backend(module, fake_gp, ["Press Full AF"])
    assert backend._trigger_capture() == [("/", "capt0000.jpg")]
    assert presses == ["Release Full", "Release Half", "Press Full AF", "Release Full", "Release Half"]


def test_eos_focus_not_found_shoots_without_focus(backend_module):
    module, fake_gp = backend_module
    backend, presses = _eos_backend(module, fake_gp, ["Press Full MF"])
    assert backend._trigger_capture() == [("/", "capt0000.jpg")]
    assert presses[2:] == ["Press Full AF", "Release Full", "Release Half", "Press Full MF", "Release Full", "Release Half"]


def test_eos_no_picture_at_all_is_a_refused_trigger(backend_module):
    module, fake_gp = backend_module
    backend, _ = _eos_backend(module, fake_gp, [])
    with pytest.raises(FakeGPhoto2Error):
        backend._trigger_capture()


def test_other_cameras_keep_trigger_capture(backend_module):
    module, fake_gp = backend_module
    backend, camera = _make_backend(module, fake_gp, [None])
    backend._camera = camera
    backend._eos_supported = False
    assert backend._trigger_capture() == []
    camera.trigger_capture.assert_called_once()


def test_eos_release_picks_choices_by_position_whatever_the_locale(backend_module):
    module, fake_gp = backend_module
    backend, camera = _make_backend(module, fake_gp, [None])
    labels = ["Aucune", "Press Half AF", "Press Full AF", "Press Half MF", "Press Full MF", "Relâchez à moitié", "Relâchez complètement"]
    widget = camera.get_config.return_value.get_child_by_name.return_value
    widget.count_choices.return_value = len(labels)
    widget.get_choice.side_effect = labels.__getitem__
    backend._camera = camera

    assert backend._eos_release_supported() is True
    backend._eos_release("Release Full")
    widget.set_value.assert_called_with("Relâchez complètement")
    camera.set_config.assert_called_once()


def _capture(backend, camera, monkeypatch, tmp_path):
    """Runs the service in a thread, requests one still and returns (error, seconds waited)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tmp").mkdir()
    backend._camera = camera
    backend._eos_supported = False
    backend.STILL_WAIT_TIMEOUT_S = 10
    thread = threading.Thread(target=backend.run_service, daemon=True)
    thread.start()
    started = time.monotonic()
    try:
        with pytest.raises(Exception) as error:
            backend.wait_for_still_file()
        return error.value, time.monotonic() - started
    finally:
        backend._stop_event.set()
        thread.join(5)


def test_missing_jpeg_is_reported_at_once(backend_module, monkeypatch, tmp_path):
    module, fake_gp = backend_module
    backend, camera = _make_backend(module, fake_gp, [None])
    camera.wait_for_event.return_value = (fake_gp.GP_EVENT_TIMEOUT, None)
    error, waited = _capture(backend, camera, monkeypatch, tmp_path)
    assert "no jpeg" in str(error) and waited < 5


def test_failed_download_is_reported_at_once_without_leftover(backend_module, monkeypatch, tmp_path):
    module, fake_gp = backend_module
    backend, camera = _make_backend(module, fake_gp, [None])
    camera.wait_for_event.side_effect = [(fake_gp.GP_EVENT_FILE_ADDED, _Event("/", "a.jpg")), (fake_gp.GP_EVENT_CAPTURE_COMPLETE, None)]
    camera.file_get.side_effect = FakeGPhoto2Error("[-7] I/O problem")
    error, waited = _capture(backend, camera, monkeypatch, tmp_path)
    assert "I/O problem" in str(error) and waited < 5
    assert not list((tmp_path / "tmp").iterdir())


def test_abandoned_request_is_neither_retried_nor_delivered(backend_module, tmp_path):
    module, fake_gp = backend_module
    backend, _ = _make_backend(module, fake_gp, [None])
    backend.STILL_WAIT_TIMEOUT_S = 0.05
    with pytest.raises(TimeoutError):
        backend.wait_for_still_file()
    req = backend._hires_queue.popleft()
    assert backend._retry_still_request(req, FakeGPhoto2Error()) is False
    assert req.complete(tmp_path / "late.jpg") is False


def test_service_crash_fails_the_capture_in_progress(backend_module):
    module, fake_gp = backend_module
    backend, _ = _make_backend(module, fake_gp, [None])
    backend._active_request = req = module.StillRequest(uuid.uuid4(), subdevice_index=0)
    crash = FakeGPhoto2Error("[-52] no usb device")
    try:
        raise crash
    except FakeGPhoto2Error as exc:
        backend._report_crash(exc)
    assert req.error is crash


def test_reopened_camera_gets_its_settings_again(backend_module):
    module, fake_gp = backend_module
    backend, _ = _make_backend(module, fake_gp, [None, None])
    backend._handle_switchmode_init = mock.MagicMock()

    for _ in range(2):  # start, then recovery after a USB cut
        backend.setup_resource()
        backend._mode_machine.process_switchmode("video")
        backend._mode_machine.process_switchmode("video")
    assert backend._handle_switchmode_init.call_count == 2
