"""Run the analysis run worker (2026-12-04 analysis-run async-job brief D1~D6=A).

``POST …/analysis/jobs/{job_id}/run`` and the draft finalize only enqueue; this
worker claims the queued analysis run and runs the extraction runner — the
extraction LLM and the identity judging that follows it — outside the request,
so a slow analysis no longer trips the proxy's 100-second limit (the 524/499
that motivated the brief).

Mirrors ``identity_group_approval_worker.py``: one-shot by default, ``--loop``
runs a daemon until SIGTERM, and the atomic claim (find_one_and_update + lease)
is what makes concurrent/replica execution safe. A run whose analysis job is
still ``running`` when claimed again was interrupted; it is closed as
``interrupted`` rather than re-run (D3=A).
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

from services.application.app.analysis.run_worker import AnalysisRunJobRunner
from services.application.app.main import build_analysis_run_worker


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the analysis run worker (one-shot by "
        "default; --loop runs a claiming daemon until SIGTERM/SIGINT)."
    )
    parser.add_argument(
        "--loop", action="store_true",
        help="Run as a long-lived daemon: claim+execute until SIGTERM/SIGINT.",
    )
    parser.add_argument(
        "--interval", type=float,
        default=float(os.environ.get("ANALYSIS_RUN_WORKER_INTERVAL", "3")),
        help="Seconds to idle-sleep between passes when no job is claimable.",
    )
    return parser.parse_args(argv)


def run_pass(runner: AnalysisRunJobRunner) -> dict[str, Any] | None:
    """Claim and execute one analysis run if available; None when nothing was."""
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
    build_fn: Callable[[], AnalysisRunJobRunner] = build_analysis_run_worker,
    run_pass_fn: Callable[[AnalysisRunJobRunner], dict[str, Any] | None] =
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
    build_fn: Callable[[], AnalysisRunJobRunner] = build_analysis_run_worker,
    run_pass_fn: Callable[[AnalysisRunJobRunner], dict[str, Any] | None] =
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
