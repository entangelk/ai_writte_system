"""Run the identity group approval worker (2026-12-04 async-job brief D1=A).

``POST …/review-inbox/groups/{group_id}/approve`` only enqueues (202); this
worker claims the queued approval and runs the Slice 5 pass — compare judge
calls included — outside the request, so a slow model no longer trips the
proxy's 100-second limit (the 524 that motivated the brief).

Mirrors ``generation_job_worker.py``: one-shot by default, ``--loop`` runs a
daemon until SIGTERM, and the atomic claim (find_one_and_update + lease) is
what makes concurrent/replica execution safe. A separate loop from the
generation worker on purpose (the brief's D1): a long generation job must not
queue an approval behind it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, TextIO

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.application.app.analysis.identity_group_approval_runner import (
    GroupApprovalJobRunner,
)
from services.application.app.main import build_group_approval_runner


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the identity group approval worker (one-shot by "
        "default; --loop runs a claiming daemon until SIGTERM/SIGINT)."
    )
    parser.add_argument(
        "--loop", action="store_true",
        help="Run as a long-lived daemon: claim+execute until SIGTERM/SIGINT.",
    )
    parser.add_argument(
        "--interval", type=float,
        default=float(os.environ.get("GROUP_APPROVAL_WORKER_INTERVAL", "3")),
        help="Seconds to idle-sleep between passes when no job is claimable.",
    )
    return parser.parse_args(argv)


def run_pass(runner: GroupApprovalJobRunner) -> dict[str, Any] | None:
    """Claim and execute one approval if available; None when nothing was."""
    return asyncio.run(runner.run_next())


class _GracefulShutdown:
    """SIGTERM/SIGINT flag so the loop exits at the next job boundary."""

    def __init__(self) -> None:
        self.requested = False

    def request(self, *_args: object) -> None:
        self.requested = True

    def is_requested(self) -> bool:
        return self.requested


def _install_signal_handlers(stop: _GracefulShutdown) -> None:
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop.request)


def run_loop(
    args: argparse.Namespace,
    *,
    build_fn: Callable[[], GroupApprovalJobRunner] = build_group_approval_runner,
    run_pass_fn: Callable[[GroupApprovalJobRunner], dict[str, Any] | None] =
    run_pass,
    stop: _GracefulShutdown,
    sleep_fn: Callable[[float], None] = time.sleep,
    stdout: TextIO | None = None,
) -> int:
    runner = build_fn()
    stream = stdout if stdout is not None else sys.stdout

    def emit(event: dict[str, Any]) -> None:
        print(json.dumps(event, ensure_ascii=False, sort_keys=True), file=stream)
        stream.flush()

    emit({"event": "loop_started", "interval_seconds": args.interval})
    passes = 0
    while not stop.is_requested():
        result = run_pass_fn(runner)
        passes += 1
        if result is not None:
            emit({"event": "pass", "pass": passes, "result": result})
        if stop.is_requested():
            break
        if result is None:
            sleep_fn(args.interval)
    emit({"event": "loop_stopped", "passes": passes})
    return 0


def main(
    argv: list[str] | None = None,
    *,
    build_fn: Callable[[], GroupApprovalJobRunner] = build_group_approval_runner,
    run_pass_fn: Callable[[GroupApprovalJobRunner], dict[str, Any] | None] =
    run_pass,
    run_loop_fn=run_loop,
    install_signal_handlers_fn=_install_signal_handlers,
    stdout: TextIO | None = None,
) -> int:
    args = parse_args(argv)
    stream = stdout if stdout is not None else sys.stdout
    if args.loop:
        stop = _GracefulShutdown()
        install_signal_handlers_fn(stop)
        return run_loop_fn(
            args, build_fn=build_fn, run_pass_fn=run_pass_fn,
            stop=stop, stdout=stdout)
    result = run_pass_fn(build_fn())
    print(json.dumps({"result": result}, ensure_ascii=False, indent=2,
                     sort_keys=True), file=stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
