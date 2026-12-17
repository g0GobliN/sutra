# ADR 0002: Python reference engine with optional Rust accelerators

## Status

Accepted.

## Context

SUTRA ships both a Python engine and optional Rust extensions for latency-
sensitive paths (compression, wording, parser detection and the Node binding).
Two independent implementations can drift in output or gating, especially now
that one `ModePolicy` table controls optimization modes. Hosts also install the
Python package alone, so a native path cannot be the only correct path.

## Decision

The Python engine and resolver are the canonical reference implementation and
the only place policy decisions are made. Rust crates are optional accelerators
for well-bounded hot paths; they implement the same pure transformations and
decline any configuration or payload shape they cannot reproduce exactly.

The native binding answers only the configuration it can reproduce byte for
byte (currently the default balanced path without search or budgets) and
returns a decline signal for everything else, so the host falls back to the
Python seam. Differential tests drive Python and native paths over the same
payloads and modes and assert identical output or an explicit decline. Mode
gating stays in Python; native entry points accept resolved settings rather
than owning their own feature switches.

Adapters and host plugins translate protocols and delegate all compression,
recovery, request-stage and policy decisions to the shared Python seam.

## Consequences

- One authoritative behaviour definition; a missing or stale extension cannot
  silently change output or bypass a mode gate.
- Native code stays small and verifiable because it can decline unsupported
  cases and fall back instead of reimplementing the engine.
- New features (such as enhanced parsers or new modes) may run only on the
  Python path until a Rust implementation proves parity, with no behavioural
  difference beyond latency.
- Tests must keep native and Python paths in differential coverage and keep
  fail-open behavior when an extension raises or returns an empty reply.
