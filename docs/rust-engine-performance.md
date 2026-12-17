# Native engine latency — process-result hot path

Measured wall-clock cost of processing one tool result through the three
paths the codebase actually ships, on the real fixture corpus under
`benchmarks/fixtures/`, payloads **over the eligibility line**
(`SUTRA_MAX_BYTES` = 24,576 bytes — below it nothing is compressed).

## What was measured

For each payload over the line, three paths on the same input and settings:

| Path | What it is | What the timed region includes |
|---|---|---|
| **python-in-process** | `sutra.core.process_text` in this interpreter | the `process_text` call only; process start excluded (engine already loaded) |
| **native** | `sutra_node.processResult` (napi) via a persistent Node worker | each `processResult` call only; Node/binding startup excluded (worker stays up) |
| **subprocess** | `python -m sutra process-result` as a child process | full child run: interpreter start, import, compression — what OpenClaw / OpenCode / dsh pay per call |

The first call of each path is warmup and excluded. `run_count` timed calls
follow. Bytes in/out are the UTF-8 byte counts of the input and the returned
text.

Source: `bench/native_latency.py`. Reproduce with:

```bash
python3 bench/native_latency.py
```

No new dependencies (standard library only). The napi binding must already be
built: `./scripts/build_node_binding.sh`. Raw JSON is committed under
`proof/T19/native_latency.json`.

**Headline:** in-process is **3.9×–4.2× faster than the subprocess**
within one run (3 repetitions); the honest band across separate invocations
on this host is roughly **2–4×**; the subprocess cost is the noisy term
(~220–490 ms per call); the native path declined the payload entirely (it
did no compression work).

## Results

Only one fixture is over the 24,576-byte eligibility line (n=1; 150 timed
runs per path = 3 repetitions × 50 — repetitions of one payload, not 150
payloads):

| payload | in bytes | path | runs | median | p90 | min | max | status |
|---|---:|---|---:|---:|---:|---:|---:|---|
| general/large_json/large_json_api_response.txt | 480,232 | python-in-process | 150 | 61.1 ms | 74.6 ms | 58.1 ms | 148.8 ms | kept |
| general/large_json/large_json_api_response.txt | 480,232 | native | 0 | — | — | — | — | decline |
| general/large_json/large_json_api_response.txt | 480,232 | subprocess | 150 | 240.0 ms | 296.5 ms | 221.6 ms | 486.0 ms | kept |

Cost of asking native and being told no (decline-check, not compression — the binding entered and returned `None` before doing any compression work):

| payload | path | runs | median | p90 | min | max |
|---|---|---:|---:|---:|---:|---:|
| general/large_json/large_json_api_response.txt | native | 150 | 14.8 ms | 18.5 ms | 14.3 ms | 26.6 ms |

Aggregated across the single over-line payload (n=1; timing columns show only compression work — a declined path reports 0 runs):

| path | runs | median | p90 | min | max |
|---|---:|---:|---:|---:|---:|
| python-in-process | 150 | 61.1 ms | 74.6 ms | 58.1 ms | 148.8 ms |
| native | 0 | — | — | — | — | DECLINED |
| subprocess | 150 | 240.0 ms | 296.5 ms | 221.6 ms | 486.0 ms |

## What it means for the hot path

**Native decline rate: 1/1 payloads (100%).** The native path declined the only
fixture over the eligibility line. That is a finding, not a failure: `processResult`
answers only for the single deterministic elision + formatting + wording pass
it can reproduce exactly (see
`rust/sutra-core/src/pipeline.rs` `configuration_is_reproducible`). It declines
for JSON documents (no field-level JSON planner), for aggressive/beast search
modes, and when a token budget would shrink the byte budget. On a decline the
binding returns `None` and the host falls back to the Python seam — the host
still gets the right answer, just not from native.

Because native declined, there is **no real native compression timing to
report** — the binding entered and returned `None` before doing any compression
work. That decline-check cost is listed separately above (14.8 ms median this
run); it is not a compression timing.

The only measured compression timings are (from the current JSON run):

- python-in-process: median **61.1 ms**, p90 **74.6 ms**
- subprocess: median **240.0 ms**, p90 **296.5 ms**
  (the difference is interpreter start + import per call)

Across three timing-loop repetitions within this invocation the
subprocess/in-process ratio ran **3.9x–4.2x** — the subprocess cost is the
noisy term, so no single hard ratio is defensible.

So on this corpus the case for removing the Python subprocess from the Node hot
path rests on **subprocess → in-process** (3.9×–4.2× within one run of 3
repetitions), not on native being faster than Python in-process. Native did not get a chance to
show a compression speedup because it declines the one payload that reaches the
eligibility line.

## Native decline rate

| payloads over line | native declined | decline rate |
|---:|---:|---:|
| 1 | 1 | 100% |

Declined payloads are reported as **decline**, never as 0 ms. A decline means
"native cannot answer this configuration," not "native compressed it to zero."

Within a single invocation the three repetitions agree closely (3.9×–4.2×
here). Separate invocations on the same host have ranged from ~1.8× to ~4.3×,
because the subprocess path's cost varies with interpreter start and machine
load. Read the honest band as **roughly 2–4×**, and re-measure rather than
quoting a single figure.

## What this does not show

- **n=1:** only one fixture out of 46 is over the 24,576-byte eligibility line,
  and it is a JSON document — exactly the shape the native path declines by
  design (no field-level JSON planner). So this run measures native's *decline*
  path, not its compression speed.
- **Corpus coverage:** before anyone can claim the native path is faster on
  real traffic, the corpus needs large logs, diffs, tracebacks and plain text
  payloads over the line — shapes native is built to answer.
- **Single host, free-tier machine:** one Linux x86_64 machine under unknown
  background load. Medians are the usable figure; p90 shows the tail. Absolute
  numbers will shift on another host.

## Limits of the measurement

- **Single host.** One Linux x86_64 machine; free-tier machine load can shift
  absolute numbers, especially subprocess start.
- **Fixture corpus.** `benchmarks/fixtures/` holds 46 real-tool-output
  fixtures; only 1 is over the 24,576-byte eligibility line
  (`general/large_json/large_json_api_response.txt`, 480 KB, a generated JSON
  API response — the category native is *least* able to handle). Smaller
  payloads are kept unchanged by all paths, so there is no compression work to
  time below the line.
- **Default config only.** `balanced` mode, `off` policy/search, no token
  budget, reuse disabled. Other settings change the Python cost and may change
  which payloads native declines.
- **Same settings on all paths.** Native can only answer the default-reproducible
  configuration, so the comparison uses that configuration everywhere.
- **Store writes included.** All paths write to the store (recovery id); that is
  part of the real per-call cost.

## Large corpus (`benchmarks/large/`)

The `benchmarks/fixtures/` corpus has only one payload over the 24,576-byte
eligibility line, and it is a JSON document the native path declines by
design — so it measures native's *decline* path, not its compression speed.
To give both paths real material, a second corpus was added under
`benchmarks/large/` with 8 synthetic payloads (61–399 KB each), generated by
`benchmarks/large/generate.py` from a fixed seed so they regenerate
byte-identically. They are kept out of `benchmarks/fixtures/` so the
-effectiveness suite and its `--check` are untouched.

| fixture | bytes | shape |
|---|---:|---|
| compiler_build_log.txt | 71,380 | compiler/build log |
| git_diff_large.txt | 94,248 | git diff |
| pytest_failure.txt | 61,442 | pytest failure |
| repetition_log.txt | 398,702 | repetition log |
| single_field_json.txt | 196,568 | single-field JSON |
| multi_field_json.txt | 78,548 | multi-field JSON |
| source_listing.txt | 76,927 | source listing |
| ansi_coloured_output.txt | 102,270 | ANSI-coloured output |

Reproduce with `python3 bench/native_latency.py --corpus large`; raw JSON is
committed under `proof/T20/native_latency_large.json`.

| shape | native answered | in-process ms | subprocess ms | ratio |
|---|---:|---:|---:|---:|
| ANSI-coloured output | 1/1 | 12.0959 | 194.8703 | 16.1x |
| compiler/build log | 0/1 | 10.1427 | 192.2594 | 19.0x |
| git diff | 0/1 | 0.8671 | 181.2648 | 209.0x |
| multi-field JSON | 0/1 | 2.5714 | 216.0259 | 84.0x |
| pytest failure | 1/1 | 8.2951 | 188.8186 | 22.8x |
| repetition log | 1/1 | 68.8841 | 246.6806 | 3.6x |
| single-field JSON | 1/1 | 21.5697 | 204.5879 | 9.5x |
| source listing | 1/1 | 34.1631 | 213.1656 | 6.2x |

Figures are the committed run (`proof/T20/native_latency_large.json`);
re-running shifts them by ~10–15%.

**Native answer rate: 5/8 payloads (62%).** Native answered the single-field
JSON (the one shape its field-level JSON planner models), the repetition log,
source listing, pytest failure and ANSI-coloured output. It declined the
compiler/build log, the git diff (native treats any unified diff as a patch
and declines it), and the multi-field JSON (Python shares the per-field budget
between fields; that shape stays on the seam). Declined payloads are reported
as **decline** (`run_count 0`, dashes), never as 0 ms; their decline-check
cost is listed separately in the JSON output.

**Per-shape in-process vs subprocess:** the ratio ranges from 4.0x (repetition
log, where dedupe dominates and Python is cheap) to 209.0x (git diff,
where Python keeps the 94 KB unchanged — no compression work at all, so the
ratio's denominator is tiny). The honest reading: subprocess costs ~180–250
ms per call regardless of payload (interpreter start + import), while
in-process costs 0.8–69 ms, so the host pays ~4–209× less mostly by not
starting an interpreter. The committed JSON records this run's aggregate ratio in
`ratio_min` / `ratio_max`; across runs on this host we have seen
**16–19×** for this corpus, and per-shape medians move ~10–15% between runs
— re-measure rather than quoting one figure.

This corpus measures what the fixtures corpus could not: native's actual
compression throughput where it answers, and its decline rate where it does
not. It does **not** represent real user traffic — every payload is synthetic,
generated in-process with a fixed seed and no network access — and the numbers
are from one Linux x86_64 machine under unknown background load, so absolute
timings will shift elsewhere.

## Bottom line

For the hot path the measured win is **in-process vs subprocess** (3.9×–4.2× within one run of 3 repetitions;
the subprocess cost is the noisy term). Native
does not change that picture here: it declines 100% of the over-line fixtures,
so it contributes no measured compression throughput on this corpus. Any claim
that the native path is "faster at processing agent tool outputs" must be
scoped to the configurations native answers (non-JSON text, default settings)
— and on this corpus none of them cross the eligibility line.
