"""Keep each synthetic pytest and its descendants in a group owned by this test."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

if sys.platform == "win32":
    import win32api  # type: ignore[import-untyped]
    import win32job  # type: ignore[import-untyped]


def _stop_group(process: subprocess.Popen[str], job: object | None) -> None:
    """A stopped worker cannot handle a shutdown request or close its own pipes."""
    if sys.platform == "win32":
        win32job.TerminateJobObject(job, 1)
        process.kill()  # Also cover a timeout before the interpreter joined the job.
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if sys.platform == "win32":
            info = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
            if not info["ActiveProcesses"]:
                return
        else:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
        time.sleep(0.01)
    pytest.exit("Synthetic pytest processes did not stop", returncode=1)


def pytest_in(folder: Path, *arguments: str) -> tuple[int, str]:
    if "PYTEST_XDIST_WORKER" in os.environ:
        raise RuntimeError("A worker cannot start another group of workers.")
    environment = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *arguments]
    job = None
    if sys.platform == "win32":
        name = f"pebbo-test-{uuid4()}"
        job = win32job.CreateJobObject(None, name)
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, kind, limits)
        command[1:3] = [__file__, name]

    with subprocess.Popen(  # noqa: S603 - this interpreter, fixed test arguments
        command,
        cwd=folder,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=sys.platform != "win32",
    ) as process:
        try:
            output, _ = process.communicate(timeout=60)
        except BaseException:
            _stop_group(process, job)
            raise
        finally:
            if job is not None:
                job.Close()
    return process.returncode, output


if __name__ == "__main__" and sys.platform == "win32":
    # Join before pytest can start workers. A virtual environment may start Python via a
    # launcher, so assigning the parent's Popen handle after startup would race its children.
    job = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS, False, sys.argv.pop(1))
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    job.Close()
    sys.path[0] = os.getcwd()
    sys.exit(pytest.main())
