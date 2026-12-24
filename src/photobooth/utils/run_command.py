import os
import signal
import subprocess


def run_command(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    """
    Parameters
    command: program and arguments.
    timeout: seconds the command may take.

    What it does
    Like subprocess.run(check=True, capture_output=True), but a timeout stops the command and all the processes it
    started. subprocess.run stops only the first one: a print script that relaunched itself kept printing uncounted.

    Output
    The completed process. Raises CalledProcessError, TimeoutExpired or OSError.
    """
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            raise

    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
