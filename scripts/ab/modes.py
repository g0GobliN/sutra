#!/usr/bin/env python3
"""Run the frozen A/B protocol once per optimization mode.

The runner in ``scripts/ab/run.py`` has two arms, and the treatment arm runs
whatever mode ``~/.sutra/mode`` names. Comparing modes therefore means setting
the mode file, restarting the gateway so the next session reads it, waiting
until the host answers, and then running one ordinary ``--arm on`` pass. This
script does exactly that, for each mode, in sequence:

    python3 scripts/ab/modes.py --modes balanced,aggressive,beast \
        --passes 1 --protocol v3 --out bench/live-modes
    python3 scripts/ab/modes.py --dry-run          # print the plan, touch nothing

The mode file is operator state, so the original bytes are captured before the
first write and put back in a ``finally`` block, together with a best-effort
``hermes plugins enable sutra``. Ctrl-C takes the same path. A failure in one
mode or one pass is recorded and the next one still runs; nothing already
written to the results files is removed.

This harness is not the control arm. ``--arm off`` (plugin disabled entirely)
remains the control; every pass here runs ``--arm on`` under one named mode.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import os
import pathlib
import shlex
import subprocess
import sys
import time

MODES = ("off", "balanced", "aggressive", "beast")
DEFAULT_MODES = ("balanced", "aggressive", "beast")
DEFAULT_OUT = "bench/live-modes"
DEFAULT_PROTOCOL = "v3"
DEFAULT_PASSES = 2
DEFAULT_TIMEOUT_S = 1_800.0

# Copied from the live ABBA probe used for the v3 runs (/tmp/abba-fix6.sh):
# twelve attempts, 150 s each, six seconds apart. A gateway restart needs a
# startup budget of its own and is not retried.
PROBE_PROMPT = "Reply with exactly: READY"
PROBE_ATTEMPTS = 12
PROBE_ATTEMPT_TIMEOUT_S = 150.0
PROBE_RETRY_DELAY_S = 6.0
RESTART_TIMEOUT_S = 180.0

RUNNER = pathlib.Path(__file__).resolve().parent / "run.py"
MODE_FILE = "~/.sutra/mode"
MODE_FILE_ENV = "SUTRA_MODE_FILE"

_RUNNER_MODULE = None


# --- the plan ---------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Step:
    """One planned action; ``command`` is empty for the mode-file write."""

    mode: str
    kind: str  # mode-file | restart | probe | pass
    command: tuple[str, ...] = ()
    pass_index: int | None = None


@dataclasses.dataclass
class Result:
    """One executed action, kept even when a later action fails."""

    mode: str
    kind: str
    status: str  # ok | failed
    command: tuple[str, ...] = ()
    pass_index: int | None = None
    returncode: int | None = None
    duration_s: float = 0.0
    detail: str = ""


@dataclasses.dataclass
class Report:
    """Everything one invocation recorded, plus the cleanup outcome."""

    results: list[Result]
    original_mode: str | None
    restore_error: str | None = None
    enable_error: str | None = None

    @property
    def failures(self) -> int:
        return sum(1 for result in self.results if result.status != "ok")

    @property
    def ok(self) -> bool:
        return (self.failures == 0 and not self.restore_error
                and not self.enable_error)


def mode_file_path() -> pathlib.Path:
    """``$SUTRA_MODE_FILE`` or ``~/.sutra/mode``, exactly as SUTRA resolves it."""
    raw = os.environ.get(MODE_FILE_ENV) or MODE_FILE
    return pathlib.Path(os.path.abspath(os.path.expanduser(raw)))


def parse_modes(raw: str) -> tuple[str, ...]:
    """A comma-separated mode list, validated, duplicates dropped in order."""
    values = [value.strip().lower() for value in str(raw).split(",")
              if value.strip()]
    if not values:
        raise ValueError("--modes must name at least one mode")
    unknown = [value for value in values if value not in MODES]
    if unknown:
        raise ValueError(
            f"unknown mode(s) {', '.join(unknown)}; "
            f"choose from {', '.join(MODES)}")
    ordered: list[str] = []
    for value in values:
        if value not in ordered:
            ordered.append(value)
    return tuple(ordered)


def _load_runner():
    """Load ``run.py`` by path, once, to reuse its protocol table."""
    global _RUNNER_MODULE
    if _RUNNER_MODULE is None:
        spec = importlib.util.spec_from_file_location(
            "sutra_ab_runner_for_modes", RUNNER)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _RUNNER_MODULE = module
    return _RUNNER_MODULE


def runner_protocols() -> tuple[str, ...]:
    return tuple(_load_runner().PROTOCOLS)


def python_command() -> tuple[str, ...]:
    return (sys.executable or "python3",)


def pass_command(mode: str, pass_index: int, protocol: str,
                 out_dir: pathlib.Path) -> tuple[str, ...]:
    return (*python_command(), str(RUNNER), "--host", "hermes", "--arm", "on",
            "--protocol", protocol, "--pass-index", str(pass_index),
            "--out", str(out_dir / mode))


def build_plan(modes: tuple[str, ...], passes: int, protocol: str,
               out_dir: pathlib.Path) -> list[Step]:
    """The exact ordered plan: per mode, write, restart, probe, then passes."""
    plan: list[Step] = []
    for mode in modes:
        plan.append(Step(mode, "mode-file"))
        plan.append(Step(mode, "restart",
                         ("hermes", "gateway", "restart", "--yes")))
        plan.append(Step(mode, "probe",
                         ("hermes", "chat", "-q", PROBE_PROMPT)))
        for pass_index in range(1, passes + 1):
            plan.append(Step(mode, "pass",
                             pass_command(mode, pass_index, protocol, out_dir),
                             pass_index=pass_index))
    return plan


def render_plan(plan: list[Step], out_dir: pathlib.Path,
                original: str | None) -> list[str]:
    """The dry-run text: every step, in order, with its exact command."""
    lines = [f"out: {out_dir}",
             f"mode file: {mode_file_path()}",
             f"restore on exit: {'remove the file (it did not exist)' if original is None else repr(original)}",
             "restore on exit: the sutra plugin's enabled state from before the run"]
    for step in plan:
        if step.kind == "mode-file":
            lines.append(
                f"[{step.mode}] write {mode_file_path()} <- {step.mode}")
        elif step.kind == "probe":
            lines.append(
                f"[{step.mode}] {shlex.join(step.command)} "
                f"(up to {PROBE_ATTEMPTS} attempts, "
                f"{PROBE_ATTEMPT_TIMEOUT_S:g}s each, "
                f"{PROBE_RETRY_DELAY_S:g}s apart)")
        elif step.kind == "pass":
            lines.append(
                f"[{step.mode}] pass {step.pass_index}: {shlex.join(step.command)}")
        else:
            lines.append(f"[{step.mode}] {shlex.join(step.command)}")
    return lines


# --- mode-file state --------------------------------------------------------

def read_mode_file(path: pathlib.Path) -> str | None:
    """The exact bytes of the mode file, or None when it does not exist."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def write_mode_file(path: pathlib.Path, mode: str) -> None:
    """Atomically persist ``mode``; a bad mode never reaches the disk."""
    value = str(mode or "").strip().lower()
    if value not in MODES:
        raise ValueError(f"unknown mode {mode!r}; choose {', '.join(MODES)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(value + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def restore_mode_file(path: pathlib.Path, original: str | None) -> None:
    """Put back what was there: the exact text, or no file at all."""
    if original is None:
        try:
            path.unlink()
        except FileNotFoundError:
            return
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(original, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


# --- execution --------------------------------------------------------------

def run_command(command, *, timeout: float):
    """One bounded command; the seam tests replace to avoid the live host."""
    return subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout)


def _tail(text: str | None, limit: int = 500) -> str:
    return (text or "").strip()[-limit:]


def _execute(command: tuple[str, ...], timeout: float,
             mode: str, kind: str,
             pass_index: int | None = None) -> Result:
    started = time.monotonic()
    try:
        proc = run_command(list(command), timeout=timeout)
    except subprocess.TimeoutExpired:
        return Result(mode, kind, "failed", command, pass_index,
                      duration_s=round(time.monotonic() - started, 1),
                      detail=f"timed out after {timeout:g}s")
    except OSError as exc:
        return Result(mode, kind, "failed", command, pass_index,
                      duration_s=round(time.monotonic() - started, 1),
                      detail=str(exc))
    duration = round(time.monotonic() - started, 1)
    if proc.returncode != 0:
        detail = (f"exit {proc.returncode}: "
                  f"{_tail(proc.stderr) or _tail(proc.stdout) or 'no output'}")
        return Result(mode, kind, "failed", command, pass_index,
                      returncode=proc.returncode, duration_s=duration,
                      detail=detail)
    detail = _tail(proc.stdout).splitlines()[-1] if (proc.stdout or "").strip() else ""
    return Result(mode, kind, "ok", command, pass_index,
                  returncode=0, duration_s=duration, detail=detail)


def plugin_enabled() -> bool | None:
    """Whether the sutra plugin is enabled now, or None when that is unreadable."""
    try:
        proc = run_command(["hermes", "plugins", "info", "sutra"],
                           timeout=RESTART_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).lower()
    if "status: enabled" in output:
        return True
    if "status: disabled" in output:
        return False
    return None


def wait_ready() -> tuple[bool, str]:
    """Probe the restarted host with the ABBA budget; True once it says READY."""
    detail = "probe budget exhausted"
    for attempt in range(1, PROBE_ATTEMPTS + 1):
        try:
            proc = run_command(["hermes", "chat", "-q", PROBE_PROMPT],
                               timeout=PROBE_ATTEMPT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            detail = (f"attempt {attempt}/{PROBE_ATTEMPTS}: "
                      f"timed out after {PROBE_ATTEMPT_TIMEOUT_S:g}s")
        except OSError as exc:
            detail = f"attempt {attempt}/{PROBE_ATTEMPTS}: {exc}"
        else:
            answer = ""
            for line in reversed((proc.stdout or "").splitlines()):
                if line.strip():
                    answer = line.strip()
                    break
            if answer == "READY":
                return True, f"ready on attempt {attempt}/{PROBE_ATTEMPTS}"
            detail = (f"attempt {attempt}/{PROBE_ATTEMPTS}: exit "
                      f"{proc.returncode}, the answer was {answer!r}, not READY")
        if attempt < PROBE_ATTEMPTS:
            time.sleep(PROBE_RETRY_DELAY_S)
    return False, detail


def _cleanup(path: pathlib.Path, original: str | None,
             plugin_was_enabled: bool | None = True
             ) -> tuple[str | None, str | None]:
    """Restore the mode file and the recorded plugin state; return failures."""
    restore_error = None
    try:
        restore_mode_file(path, original)
    except OSError as exc:
        restore_error = f"could not restore {path}: {exc}"
    enable_error = None
    action = "disable" if plugin_was_enabled is False else "enable"
    try:
        proc = run_command(["hermes", "plugins", action, "sutra"],
                           timeout=RESTART_TIMEOUT_S)
        if proc.returncode != 0:
            enable_error = (f"`hermes plugins {action} sutra` exited "
                            f"{proc.returncode}: {_tail(proc.stderr)}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        enable_error = f"`hermes plugins {action} sutra` failed: {exc}"
    return restore_error, enable_error


def _say(message: str) -> None:
    print(message, flush=True)


def run_harness(modes: tuple[str, ...], passes: int, protocol: str,
                out_dir: pathlib.Path, timeout: float) -> Report:
    """Execute the plan, always restoring the operator's state on the way out."""
    path = mode_file_path()
    try:
        original = read_mode_file(path)
    except OSError as exc:
        _say(f"ABORT: could not read {path} before changing it: {exc}")
        return Report(results=[Result("", "mode-file", "failed",
            detail=f"could not read {path}: {exc}")], original_mode=None)
    plugin_was_enabled = plugin_enabled()
    report = Report(results=[], original_mode=original)
    try:
        for mode in modes:
            _say(f"mode {mode}: writing {path}")
            try:
                write_mode_file(path, mode)
            except (OSError, ValueError) as exc:
                report.results.append(Result(
                    mode, "mode-file", "failed",
                    detail=f"could not write {path}: {exc}"))
                _say(f"mode {mode}: FAILED to set the mode file: {exc}")
                continue
            restart = _execute(
                ("hermes", "gateway", "restart", "--yes"), RESTART_TIMEOUT_S,
                mode, "restart")
            report.results.append(restart)
            _say(f"mode {mode}: {restart.status} gateway restart "
                 f"({restart.duration_s:g}s) {restart.detail}")
            if restart.status != "ok":
                continue
            ready, ready_detail = wait_ready()
            if not ready:
                report.results.append(Result(
                    mode, "probe", "failed",
                    ("hermes", "chat", "-q", PROBE_PROMPT),
                    detail=ready_detail))
                _say(f"mode {mode}: FAILED readiness probe: {ready_detail}")
                continue
            _say(f"mode {mode}: {ready_detail}")
            for pass_index in range(1, passes + 1):
                command = pass_command(mode, pass_index, protocol, out_dir)
                result = _execute(command, timeout, mode, "pass", pass_index)
                report.results.append(result)
                _say(f"mode {mode}: pass {pass_index} {result.status} "
                     f"({result.duration_s:g}s) {result.detail}")
    finally:
        report.restore_error, report.enable_error = _cleanup(
            path, original, plugin_was_enabled)
        restored = ("removed (it did not exist before)" if original is None
                    else f"restored {original!r}")
        _say(f"cleanup: {path} {restored}")
        if report.restore_error:
            print(f"cleanup: {report.restore_error}", file=sys.stderr)
        _say("cleanup: hermes plugins enable sutra: "
             + ("ok" if report.enable_error is None else report.enable_error))
        if report.enable_error:
            print(f"cleanup: {report.enable_error}", file=sys.stderr)
    return report


def _summary(report: Report, out_dir: pathlib.Path) -> None:
    _say("")
    _say("summary")
    for result in report.results:
        label = result.kind if result.kind != "pass" else f"pass {result.pass_index}"
        _say(f"  {result.mode:10s} {label:10s} {result.status:6s} "
             f"{result.duration_s:7.1f}s  {result.detail}")
    _say(f"  output: {out_dir}")
    _say(f"  failures: {report.failures}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--modes", default=",".join(DEFAULT_MODES),
        help="comma-separated modes to measure in order "
             f"(default: {','.join(DEFAULT_MODES)}; known: {', '.join(MODES)})")
    parser.add_argument(
        "--passes", type=int, default=DEFAULT_PASSES,
        help=f"passes per mode, numbered from 1 (default: {DEFAULT_PASSES})")
    parser.add_argument(
        "--protocol", default=DEFAULT_PROTOCOL,
        help=f"A/B protocol from scripts/ab/run.py (default: {DEFAULT_PROTOCOL})")
    parser.add_argument(
        "--out", default=DEFAULT_OUT,
        help=f"output root; each mode writes to <out>/<mode> (default: {DEFAULT_OUT})")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="print the plan and exit; no file write, restart or session")
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT_S,
        help="wall-clock budget for each pass in seconds "
             f"(default: {DEFAULT_TIMEOUT_S:g})")
    args = parser.parse_args(argv)

    try:
        modes = parse_modes(args.modes)
    except ValueError as exc:
        parser.error(str(exc))
    if args.passes < 1:
        parser.error("--passes must be at least 1")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        protocols = runner_protocols()
    except Exception as exc:  # noqa: BLE001 - a broken runner is a hard abort
        print(f"ABORT: could not load {RUNNER}: {exc}", file=sys.stderr)
        return 2
    if args.protocol not in protocols:
        parser.error(
            f"unknown protocol {args.protocol!r}; choose from "
            f"{', '.join(protocols)}")

    out_dir = pathlib.Path(args.out).expanduser().resolve()
    plan = build_plan(modes, args.passes, args.protocol, out_dir)
    if args.dry_run:
        original = read_mode_file(mode_file_path())
        _say(f"dry run: {len(modes)} mode(s) x {args.passes} pass(es), "
             f"protocol {args.protocol}, host hermes")
        for line in render_plan(plan, out_dir, original):
            _say(line)
        return 0

    try:
        report = run_harness(modes, args.passes, args.protocol, out_dir,
                             args.timeout)
    except KeyboardInterrupt:
        print("interrupted: the mode file and the sutra plugin were restored",
              file=sys.stderr)
        return 130
    _summary(report, out_dir)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
