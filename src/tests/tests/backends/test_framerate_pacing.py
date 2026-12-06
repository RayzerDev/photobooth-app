import time

from photobooth.services.backends.abstractbackend import Framerate


def test_capture_time_counts_in_the_period():
    """25 fps targeted with a 25 ms capture must stay near 25 fps (the old pacing gave 1 / (25 + 40 ms) = 15 fps)"""
    framerate = Framerate()
    start = time.monotonic()
    frames = 0
    while time.monotonic() - start < 1.0:
        framerate.wait_until_fps(25)
        time.sleep(0.025)  # simulated capture_preview
        framerate.add_frame()
        frames += 1

    assert 22 <= frames <= 26


def test_no_burst_after_a_long_pause():
    framerate = Framerate()
    framerate.wait_until_fps(25)
    time.sleep(0.3)  # standby or still capture
    start = time.monotonic()
    framerate.wait_until_fps(25)
    framerate.wait_until_fps(25)
    assert time.monotonic() - start >= 0.035
