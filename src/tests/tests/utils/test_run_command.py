import subprocess
import sys
import time

import pytest

from photobooth.utils.run_command import run_command


def test_returns_output():
    assert run_command([sys.executable, "-c", "print('ok')"], timeout=20).stdout.strip() == b"ok"


def test_failure_raises_with_stderr():
    with pytest.raises(subprocess.CalledProcessError) as exc:
        run_command([sys.executable, "-c", "import sys; sys.exit('no paper')"], timeout=20)
    assert b"no paper" in exc.value.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are posix only, like the booths")
def test_timeout_stops_the_relaunched_process_too(tmp_path):
    printed = tmp_path / "printed"
    child = f"import time, pathlib; time.sleep(2); pathlib.Path({str(printed)!r}).touch()"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"

    with pytest.raises(subprocess.TimeoutExpired):
        run_command([sys.executable, "-c", parent], timeout=1)
    time.sleep(3)
    assert not printed.exists()
