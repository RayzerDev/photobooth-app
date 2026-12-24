import logging
import os
import time
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile

import gphoto2 as gp

from ...utils.helper import filename_str_time
from ..config.groups.cameras import Gphoto2Parameters, GroupCameraGphoto2
from .abstractbackend import AbstractBackend, StillRequest

logger = logging.getLogger(__name__)


class GpWidgets(Enum):
    GP_WIDGET_WINDOW = 0
    GP_WIDGET_SECTION = 1
    GP_WIDGET_TEXT = 2
    GP_WIDGET_RANGE = 3
    GP_WIDGET_TOGGLE = 4
    GP_WIDGET_RADIO = 5
    GP_WIDGET_MENU = 6
    GP_WIDGET_BUTTON = 7
    GP_WIDGET_DATE = 8


# generate dict for clear events clear text names
# defined events http://www.gphoto.org/doc/api/gphoto2-camera_8h.html#a438ab2ac60ad5d5ced30e4201476800b (docs outdated!)
class GpEvents(Enum):
    GP_EVENT_UNKNOWN = 0
    GP_EVENT_TIMEOUT = 1
    GP_EVENT_FILE_ADDED = 2
    GP_EVENT_FOLDER_ADDED = 3
    GP_EVENT_CAPTURE_COMPLETE = 4
    GP_EVENT_FILE_CHANGED = 5


# assert to ensure our definition is always the same as in libgphoto
assert {e.name: e.value for e in GpWidgets} == {name: getattr(gp, name) for name in GpWidgets.__members__}, "GP_WIDGET are inconsistent"
assert {e.name: e.value for e in GpEvents} == {name: getattr(gp, name) for name in GpEvents.__members__}, "GP_EVENT are inconsistent"


class Gphoto2Backend(AbstractBackend):
    CAMERA_READY_TIMEOUT: float = 120.0
    CAMERA_READY_POLL_INTERVAL: float = 2.0
    # LK: a trigger refused by the camera (-110 after ~10 s, autofocus not found) is tried once more
    CAPTURE_RETRIES: int = 1
    # last resort: failures are reported at once. Covers two full attempts (AF press, MF press, ~15 s each).
    STILL_WAIT_TIMEOUT_S: float = 35.0
    # LK: Canon EOS: autofocus gets AF_TIMEOUT_S to fire; past that the shot is taken without focus (MF release)
    AF_TIMEOUT_S: float = 2.5  # after the press returns (it blocks while focusing)
    MF_TIMEOUT_S: float = 6.0
    EOS_RELEASE = "eosremoterelease"
    # positions in libgphoto2's choice list: its labels are translated with the app locale ("Release Full" is
    # "Relâchez complètement" in fr_FR), and an English label then is refused (-6), leaving the shutter pressed
    EOS_RELEASE_CHOICES = {"Press Full AF": 2, "Press Full MF": 4, "Release Half": 5, "Release Full": 6}

    def __init__(self, config: GroupCameraGphoto2):
        self._config: GroupCameraGphoto2 = config
        super().__init__(
            config.orientation,
            num_subdevices=1,
            idle_timeout=self._config.camera_standby_when_inactive_time if self._config.camera_standby_when_inactive else None,
        )

        if gp is None:
            raise ModuleNotFoundError("Backend is not available - either wrong platform or not installed!")

        self._camera = gp.Camera()
        self._camera_context = gp.Context()
        self._camera_wait_logged = False
        self._warned_settings: set[tuple[str, str]] = set()
        self._capture_attempts: dict = {}
        self._active_request: StillRequest | None = None  # LK: capture in progress, failed at once if the service crashes
        self._eos_supported: bool | None = None  # LK: probed at the first capture after each camera setup

        logger.info(f"python-gphoto2: {gp.__version__}")
        logger.info(f"libgphoto2: {gp.gp_library_version(gp.GP_VERSION_VERBOSE)}")
        logger.info(f"libgphoto2_port: {gp.gp_port_library_version(gp.GP_VERSION_VERBOSE)}")

        # enable logging to python. need to store callback, otherwise logging does not work.
        # gphoto2 logging is too verbose, reduce mapping
        self._logger_callback = gp.check_result(
            gp.use_python_logging(
                mapping={
                    gp.GP_LOG_ERROR: logging.INFO,
                    gp.GP_LOG_DEBUG: logging.DEBUG - 1,
                    gp.GP_LOG_VERBOSE: logging.DEBUG - 3,
                    gp.GP_LOG_DATA: logging.DEBUG - 6,
                }
            )
        )

    def start(self):
        super().start()

    def stop(self):
        super().stop()

    def _handle_switchmode_init(self):
        logger.debug("configure camera during device init")
        self._handle_switchmode(self._config.parameterset_device_init)

    def _handle_switchmode_video_mode(self):
        logger.debug("configure camera optimized for video")
        self._handle_switchmode(self._config.parameterset_video)

    def _handle_switchmode_still_mode(self):
        logger.debug("configure camera optimized for still capture")
        self._handle_switchmode(self._config.parameterset_still)

    def _handle_switchmode_standby(self):
        logger.debug("configure camera optimized for standby")
        self._handle_switchmode(self._config.parameterset_standby)

    def _handle_switchmode(self, parameterset: list[Gphoto2Parameters]) -> None:
        camera_config = self._camera.get_config()

        for cfg in parameterset:
            if cfg.enabled:
                try:
                    self._update_camera_config(camera_config, cfg.name, cfg.value)
                except Exception as exc:
                    # log once per setting to avoid flooding the log on every mode switch; the camera keeps its current value.
                    key = (cfg.name, str(cfg.value))
                    if key not in self._warned_settings:
                        self._warned_settings.add(key)
                        logger.warning(f"Error setting config: {exc}. It will be ignored.")

        self._camera.set_config(camera_config)  # ... and write all at once to camera

    def _update_camera_config(self, camera_config, name: str, value_new: str | int | bool | float):
        assert gp

        if name == "" or value_new == "":
            raise ValueError(f"setting is missing name '{name}' or value '{value_new}'")

        child = camera_config.get_child_by_name(name)
        is_readonly = child.get_readonly()
        typ = child.get_type()
        name = child.get_name()
        value_old = child.get_value()

        if is_readonly:
            raise PermissionError(f"'{name}' is readonly!")

        # update configuration object and properly cast the new value
        config_type = GpWidgets(typ)
        if config_type is GpWidgets.GP_WIDGET_TEXT:
            value_new_casted = str(value_new)
        elif config_type in (GpWidgets.GP_WIDGET_RADIO, GpWidgets.GP_WIDGET_MENU):
            # radio/menu widgets allow only specific values, so it allows to validate the user provided data before it's sent
            # to the camera and breaks everything. The available choices reported by the camera may differ by the selected mode
            available_choices = [choice for choice in child.get_choices()]

            if value_new not in available_choices:
                raise ValueError(f"{value_new} is not an option for '{name}' in current mode. Available choices are {available_choices}")

            value_new_casted = str(value_new)
        elif config_type is GpWidgets.GP_WIDGET_TOGGLE:
            value_new_casted = 1 if str(value_new).lower() in ("true", "1") else 0
        else:
            raise RuntimeError(f"The app does not support the setting's type '{config_type}' for {child.get_name()}")

        try:
            child.set_value(value_new_casted)  # update the python object ...
            logger.debug(f"Camera setting '{name}' changed from '{value_old}' to '{value_new}' ({value_new_casted})")
        except Exception as exc:
            logger.exception(exc)
            raise RuntimeError(f"Cannot set '{name}' to '{value_new}'! Command ignored. Error: {exc}") from exc

    def setup_resource(self):
        assert gp
        self._eos_supported = None
        self._mode_machine.reinitialize()

        # after boot the USB camera may need some time to be ready (errors like -105 unknown model or -110 I/O in progress).
        # wait a bounded time with a single log line instead of letting the supervisor log a crash every few seconds.
        # if it still fails it raises an exception and the supervisor tries to restart.
        deadline = time.monotonic() + self.CAMERA_READY_TIMEOUT
        while True:
            # better use fresh object.
            self._camera = gp.Camera()
            try:
                self._camera.init()  # if init was success, the backend is ready to deliver, no additional later checks needed.
                return
            except gp.GPhoto2Error as exc:
                if time.monotonic() >= deadline or self._stop_event.is_set():
                    logger.debug(
                        "error occured, please check https://photobooth-app.org/help/faq/#gphoto2-camera-found-but-no-access for troubleshooting."
                    )
                    raise ConnectionError(f"Could not connect to camera, error: {exc}") from exc

                if not self._camera_wait_logged:
                    logger.info(f"waiting up to {self.CAMERA_READY_TIMEOUT}s for the camera to be ready, last error: {exc}")
                    self._camera_wait_logged = True

            self._stop_event.wait(self.CAMERA_READY_POLL_INTERVAL)

    def display_config(self, camera_config):
        for child in camera_config:
            # label = f"{child.get_label()} ({child.get_name()}=({child.get_value()}))"
            if GpWidgets(child.get_type()) == GpWidgets.GP_WIDGET_SECTION:
                print("\n\n- SECTION: ", end="")
                print(f"{child.get_label()} ({child.get_name()})")

                self.display_config(child)
            else:
                print(f"{child.get_name()}='{child.get_value()}'   {child.get_label()}   {' (readonly) ' if child.get_readonly() else ''}  ")
                print(f"type={GpWidgets(child.get_type()).name}")
                if GpWidgets(child.get_type()) in (GpWidgets.GP_WIDGET_RADIO, GpWidgets.GP_WIDGET_MENU):
                    print(f"available options {{index, value}} are {[{idx: choice} for idx, choice in enumerate(child.get_choices())]}")
                print()

    def _still_wait_timeout(self) -> float:
        # LK: a refused trigger (-110, usually autofocus not found) answers after ~10 s; the job waits for one retry.
        return self.STILL_WAIT_TIMEOUT_S

    def _retry_still_request(self, req: StillRequest, exc: Exception) -> bool:
        """LK: puts a still request back once after a refused trigger; False when it was already retried (request dropped)."""
        attempts = self._capture_attempts.get(req.id, 0) + 1
        if req.error or attempts > self.CAPTURE_RETRIES:
            self._capture_attempts.pop(req.id, None)
            return False
        self._capture_attempts[req.id] = attempts
        with self._hires_lock:
            if not self._hires_queue:
                self._hires_queue.append(req)
        return True

    def _report_crash(self, exc: Exception):
        super()._report_crash(exc)
        if self._active_request:
            self._active_request.fail(exc)

    def _eos_release_supported(self) -> bool:
        """LK: True when the camera offers the Canon EOS remote release with a manual-focus full press."""
        try:
            widget = self._camera.get_config().get_child_by_name(self.EOS_RELEASE)
            # layout check on an untranslated label
            return widget.count_choices() > self.EOS_RELEASE_CHOICES["Release Full"] and widget.get_choice(4) == "Press Full MF"
        except gp.GPhoto2Error:
            return False

    def _eos_release(self, value: str):
        # whole config, as set by the rest of this backend
        config = self._camera.get_config()
        widget = config.get_child_by_name(self.EOS_RELEASE)
        widget.set_value(widget.get_choice(self.EOS_RELEASE_CHOICES[value]))
        self._camera.set_config(config)

    def _wait_files(self, timeout_s: float) -> list[tuple[str, str]]:
        """LK: camera events until a file is added or timeout_s passes; the files added."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            evt_typ, evt_data = self._camera.wait_for_event(200)
            if evt_typ == gp.GP_EVENT_FILE_ADDED:
                return [(evt_data.folder, evt_data.name)]
        return []

    def _release_buttons(self):
        """LK: lets go of the full and half press; a refusal is logged and does not stop the capture."""
        for value in ("Release Full", "Release Half"):
            try:
                self._eos_release(value)
            except gp.GPhoto2Error as exc:
                logger.debug(f"{value} refused ({exc})")

    def _trigger_capture(self) -> list[tuple[str, str]]:
        """
        LK: fires the camera and returns the files already added. Canon EOS: full press with autofocus; if no picture
        within AF_TIMEOUT_S after the press (focus not found: dark room, lens cap), release and full press without
        autofocus: a blurry photo rather than a booth stuck on a refused trigger (-110 after ~10 s). Releasing only the
        full press left the half press held and the camera ignored the next shots: both are released, before and after.
        Other cameras: gphoto2 trigger_capture.
        """
        if self._eos_supported is None:
            self._eos_supported = self._eos_release_supported()
        if not self._eos_supported:
            self._camera.trigger_capture()
            return []

        self._release_buttons()
        self._eos_release("Press Full AF")  # blocks while the camera focuses (up to ~5.5 s when it fails)
        files = self._wait_files(self.AF_TIMEOUT_S)
        self._release_buttons()
        if files:
            return files
        logger.warning("autofocus not found, taking the picture without focus")
        self._eos_release("Press Full MF")
        files = self._wait_files(self.MF_TIMEOUT_S)
        self._release_buttons()
        if not files:
            raise gp.GPhoto2Error(-110)  # counted as a refused trigger, not a USB failure (lkbooth camera recovery)
        return files

    def teardown_resource(self):
        if self._camera:
            self._camera.exit()

    def run_service(self):
        assert gp

        preview_failcounter = 0

        while not self._stop_event.is_set():  # repeat until stopped
            with self._hires_lock:
                req = self._hires_queue.popleft() if self._hires_queue else None
            self._active_request = req if isinstance(req, StillRequest) else None

            if req:
                if isinstance(req, StillRequest):
                    if req.error:
                        continue  # the job gave up waiting, do not shoot

                    # capture hq picture
                    logger.info("taking hq picture")

                    # hold a list of captured files during capture. this is needed if JPG+RAW is shot.
                    # there is no guarantee that the first is the JPG and second the RAW image. Also depending on the capturetarget
                    # the sequence the images appear can be different. gp.GP_CAPTURE_IMAGE vs gp.GP_CAPTURE_RAW seems not reliable to rely on
                    captured_files: list[tuple[str, str]] = []

                    with self._mode_machine.ext_mode_switch_lock:
                        # we force the camera to still mode and do not allow to change the mode until it is completed.
                        # otherwise the app could request
                        self._mode_machine.process_switchmode("still")

                        try:
                            captured_files.extend(self._trigger_capture())
                        except gp.GPhoto2Error as exc:
                            if self._retry_still_request(req, exc):
                                logger.warning(f"capture refused by the camera ({exc}), trying once more")
                            else:
                                logger.critical(f"error capture! check logs for errors. {exc}")
                                req.fail(exc)

                            # try again in next loop
                            time.sleep(0.6)  # if it fails before next round, wait little because it might fail fast again
                            continue

                    # empty the event queue, needed in case of RAW+JPG shooting usually.
                    # used usually only if capture JPG+RAW enabled (2 files added in one capture)
                    # if not cleared, the second capture might fail due to pending events in libgphoto2
                    # also if raw, we might have the JPG added later in these events, not received from .capture above
                    # https://github.com/jim-easterbrook/python-gphoto2/issues/65#issuecomment-433615025
                    while True:
                        evt_typ_cam, evt_data_cam = self._camera.wait_for_event(2000)
                        evt_typ = GpEvents(evt_typ_cam)

                        if evt_typ in (GpEvents.GP_EVENT_CAPTURE_COMPLETE, GpEvents.GP_EVENT_TIMEOUT):
                            logger.debug(f"Event '{evt_typ.name}' received, capture is complete, continue to download capture.")
                            break
                        elif evt_typ is GpEvents.GP_EVENT_FILE_ADDED:
                            logger.debug(f"Event '{evt_typ.name}' received', event data is '{evt_data_cam}'")
                            captured_files.append((evt_data_cam.folder, evt_data_cam.name))
                        else:
                            logger.debug(f"Event '{evt_typ.name}' received', event data is '{evt_data_cam}'")

                    logger.info(f"got {captured_files=}")

                    # now decide which file to download, we watch out for the jpg
                    file_to_download = None
                    for captured_file in captured_files:
                        _, file_extension = os.path.splitext(captured_file[1])  # get file extension (including .)
                        if file_extension.lower() in (".jpg", ".jpeg"):
                            file_to_download = captured_file

                            logger.info(f"determined {file_to_download=}")
                            break

                    # check if a file was found. if no, maybe capture failed or
                    if file_to_download is None:
                        logger.critical("no capture or no jpeg captured! shooting in raw-only mode?")
                        req.fail(RuntimeError("no jpeg captured"))

                        # try again in next loop
                        time.sleep(0.6)  # if it fails before next round, wait little because it might fail fast again
                        continue

                    # read from camera
                    try:
                        # only capture one pic and return to lores streaming afterwards
                        filepath = Path(
                            NamedTemporaryFile(
                                mode="wb",
                                delete=False,
                                dir="tmp",
                                prefix=f"{filename_str_time()}_gphoto2_",
                                suffix=".jpg",
                            ).name
                        )

                        camera_file = self._camera.file_get(file_to_download[0], file_to_download[1], gp.GP_FILE_TYPE_NORMAL)
                        camera_file.save(str(filepath))

                    except gp.GPhoto2Error as exc:
                        logger.critical(f"error reading camera file! check logs for errors. {exc}")
                        filepath.unlink(missing_ok=True)
                        req.fail(exc)

                        # try again in next loop
                        time.sleep(0.6)  # if it fails before next round, wait little because it might fail fast again
                        continue

                    if not req.complete(filepath):
                        filepath.unlink(missing_ok=True)

                    if not self.is_video_backend and self._config.camera_standby_when_inactive:
                        self._mode_machine.request_standby_if_not_video_requested()
                else:
                    logger.warning(f"this backend does not support {type(req)} requests")
                    continue
            else:
                # lores/preview stream

                self._mode_machine.process_switchmode()

                if self._mode_machine.active_mode != "video":
                    time.sleep(0.2)
                    continue

                # Pi5 seems too fast for the old fashioned gphoto lib, permanently producing
                # (ptp_usb_getresp [usb.c:516]) PTP_OC 0x9153 receiving resp failed: Camera Not Ready (0xa102) (port_log.py:20)
                # in the logs. to avoid that, we just sleep a bit here effectively frame limiting and
                # giving gphoto2 time to settle and avoid flooded logs.
                self._framerate.wait_until_fps(25)

                try:
                    camera_file = self._camera.capture_preview()
                    self._frame_tick()
                    img_bytes = memoryview(camera_file.get_data_and_size()).tobytes()

                    with self._lores_data[0].condition:
                        self._lores_data[0].data = img_bytes
                        self._lores_data[0].condition.notify_all()

                except Exception as exc:
                    preview_failcounter += 1

                    if preview_failcounter <= 10:
                        logger.warning(f"error capturing frame from DSLR: {exc}")
                        # abort this loop iteration and continue sleeping...
                        time.sleep(0.5)  # add another delay to avoid flooding logs

                        continue
                    else:
                        logger.critical(f"aborting capturing frame, camera disconnected? retry to connect {exc}")
                        try:
                            self._camera.exit()
                        except Exception:
                            pass  # fail in silence, because things got already wrong. this one is just to try to cleanup, might help or not...

                        # stop device requested by leaving worker loop, so supvervisor can restart
                        raise RuntimeError(f"Error communicating with the camera: {exc}") from exc
                else:
                    preview_failcounter = 0
