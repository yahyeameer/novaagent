#!/usr/bin/env python3
"""Run the NOVA dashboard and the agent worker side by side, as one container.

The two share SQLite files and check each other by process id, so they belong on one host and
in one process namespace. One container gives both on Docker, Kubernetes and a plain VM alike,
which is why this exists instead of a two-container layout per platform.

Rules:

- **The dashboard is the container's main process.** If it stops, the container stops, and
  whatever started the container restarts it.
- **The worker is restarted here,** waiting longer each time up to a minute. A worker that
  cannot start (a bad channel token, say) must not take down the screen that says why.
- **Stopping is orderly.** SIGTERM reaches both, and the worker gets time to put work down.
- **Orphans are reaped.** As process 1 this inherits every grandchild an agent leaves behind.

Usage: supervise.py -- <dashboard command...> -- <worker command...>
Standard library only.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

#: Seconds the children get after SIGTERM; NOVA_STOP_GRACE changes it. Below the 40s of `docker stop` as the installer and
#: the Kubernetes chart set it, so this process does the killing and can say so.
GRACE_SECONDS = 25.0
MAX_BACKOFF_SECONDS = 60.0
#: A worker that ran this long was healthy, so its next restart starts from a short wait again.
STABLE_SECONDS = 120.0


def log(message: str) -> None:
    print(f"nova-supervise: {message}", file=sys.stderr, flush=True)


def split_commands(argv: list[str]) -> tuple[list[str], list[str]]:
    if not argv or argv[0] != "--" or "--" not in argv[1:]:
        raise SystemExit("usage: supervise.py -- <dashboard command...> -- <worker command...>")
    middle = argv.index("--", 1)
    dashboard, worker = argv[1:middle], argv[middle + 1 :]
    if not dashboard or not worker:
        raise SystemExit("supervise.py: both commands are required")
    return dashboard, worker


def exit_code(status: int) -> int:
    code = os.waitstatus_to_exitcode(status)
    return 128 - code if code < 0 else code


def reap() -> dict[int, int]:
    """Every child that has ended since the last call, as ``{pid: exit code}``."""
    ended: dict[int, int] = {}
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return ended
        if pid == 0:
            return ended
        ended[pid] = exit_code(status)


def start(command: list[str]) -> int:
    # Its own session, so a signal to one child's group never reaches the other.
    return subprocess.Popen(command, start_new_session=True).pid


def send(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        pass


def main(argv: list[str]) -> int:
    dashboard_command, worker_command = split_commands(argv)
    stopping = False

    def request_stop(signum, _frame) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    dashboard = start(dashboard_command)
    worker = start(worker_command)
    worker_started = time.monotonic()
    backoff = 1.0
    restart_at = 0.0
    result = 0

    while not stopping:
        ended = reap()
        if dashboard in ended:
            result = ended[dashboard] or 1
            log(f"the dashboard stopped (exit {ended[dashboard]}); stopping the container")
            dashboard = 0
            break
        now = time.monotonic()
        if worker and worker in ended:
            if now - worker_started > STABLE_SECONDS:
                backoff = 1.0
            log(f"the worker stopped (exit {ended[worker]}); restarting it in {backoff:.0f}s")
            worker, restart_at = 0, now + backoff
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
        if not worker and now >= restart_at:
            worker, worker_started = start(worker_command), now
        time.sleep(0.2)

    running = {pid for pid in (dashboard, worker) if pid}
    for pid in running:
        send(pid, signal.SIGTERM)
    grace = float(os.environ.get("NOVA_STOP_GRACE") or GRACE_SECONDS)
    deadline = time.monotonic() + grace
    while running and time.monotonic() < deadline:
        running -= reap().keys()
        time.sleep(0.1)
    for pid in running:
        log(f"process {pid} did not stop within {grace:.0f}s; killing it")
        send(pid, signal.SIGKILL)
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
