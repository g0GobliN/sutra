# Documentation

SUTRA's documentation is split by the question it answers. Start with the
[README](../README.md) for the product and installation; use this index when you
need the detail behind a claim.

## Getting started and integrations

| Document | Answers |
|---|---|
| [README](../README.md) | What SUTRA is, how to install it, and what it supports |
| [faq.md](faq.md) | Short answers on cost, privacy, recovery, supported agents, modes, measured savings, platform requirements and native runtime |
| [integrations.md](integrations.md) | The authoritative per-client matrix: mechanism, automatic or explicit, request-wide hybrid seams, install, verification, limits |
| [automatic-install.md](automatic-install.md) | What `sutra install` changes for each client, with backups and rollback |
| [universal-integration.md](universal-integration.md) | Host-API evidence: which hook each agent documents, including Codex's PostToolUse feedback contract |
| [configuration.md](configuration.md) | Every environment variable, default and bound, including hybrid weights and request-stage caps |
| [diagnostics.md](diagnostics.md) | `sutra explain`: which Rust extensions loaded, the stage order, and where the store and logs live, with home paths redacted |
| [tui.md](tui.md) | `sutra-tui`: the terminal dashboard over configuration, hosts, savings, store, modes and Doctor |
| [ui.md](ui.md) | The shared CLI/TUI theme: palette, themed commands, `NO_COLOR`, JSON and non-TTY fallbacks |
| [rust-engine.md](rust-engine.md) | The required native extensions: crates, build, Python-owned scope, native-latency measurements, Node binding and limits |
| [host-validation.md](host-validation.md) | The host contract, what the suite covers, and how to prove a live installation with `sutra restore` |
| [modes.md](modes.md) | `off`/`balanced`/`aggressive`/`beast`: engine plans, request-wide hybrid layers, how the winner is chosen, migration and limits |
| [custom-parsers.md](custom-parsers.md) | The parser contract and runtime registration with `register_parser()` |
| [agent-policy.md](agent-policy.md) | Cost-aware session guidance: modes, Hermes API, conditional hybrid policy layer, safeguards and limits |
| [redundancy.md](redundancy.md) | Dependency-aware classification of repeated work: reuse, revalidate, must execute or unknown |
| [cache.md](cache.md) | The five cache layers, entry metadata, invalidation and break-even economics |
| [provider-matrix.md](provider-matrix.md) | Provider usage fields, tokenizers and why no token count or price is universal |
| [output-optimization.md](output-optimization.md) | What SUTRA reduces before generation across tool results and the whole request, and why post-generation output is not rewritten |

## Architecture and decisions

| Document | Answers |
|---|---|
| [architecture.md](architecture.md) | Core engine, storage and recovery, request-wide hybrid optimizer, adapters, safety guarantees and references |
| [../GLOSSARY.md](../GLOSSARY.md) | Shared domain terms: mode, ModePolicy, policy, marker, recovery, adapter and seam |
| [adr/0001-mode-policy-seam.md](adr/0001-mode-policy-seam.md) | Why one `ModePolicy` seam owns every mode-controlled feature |
| [adr/0002-python-reference-rust-accelerators.md](adr/0002-python-reference-rust-accelerators.md) | Why Python is the reference engine and Rust is an optional accelerator |
| [adr/0003-hybrid-cost-optimizer.md](adr/0003-hybrid-cost-optimizer.md) | Why request-wide optimization is one cache-aware, preserving controller |
| [hybrid-optimizer-design.md](hybrid-optimizer-design.md) | Implemented request-wide hybrid optimizer: layers, mode profiles, weighted cost, greedy control, host seams and verification |
| [adr/README.md](adr/README.md) | Index of architecture decision records |

## Correctness and recovery

| Document | Answers |
|---|---|
| [contract.md](contract.md) | Correctness guarantees including the request-wide hybrid layers, each with the test that enforces it |
| [recovery.md](recovery.md) | Marker grammar, restore modes, response statuses and bounds |
| [json-array-preview.md](json-array-preview.md) | Why a safe generic array preview is deferred |
| [semantic-retrieval.md](semantic-retrieval.md) | Why semantic ranking is not offered yet |

## Evidence

| Document | Answers |
|---|---|
| [competitive-analysis.md](competitive-analysis.md) | Source-backed comparison with Caveman and Ponytail: architecture, capabilities, adopt/adapt/retain/reject decisions and remaining optional work |
| [benchmark.md](benchmark.md) | Fixtures, method, timings, memory and reproduction |
| [optimization-model.md](optimization-model.md) | The result-stage SPC/SROF/SEOF/SACE/SMESP model and the request-wide weighted greedy layer, with what is estimated rather than measured |
| [context-intelligence.md](context-intelligence.md) | Budgeted context selection: relevance formula, exact and greedy algorithms, measured near-duplicate accuracy |
| [accounting.md](accounting.md) | The full token and cost accounting set — formulas, fields, a worked example, enforced rules — plus the durable savings log and the `sutra stats` report over it |
| [eval-harness.md](eval-harness.md) | Development-only eval harness: three-condition A/B/C task runner and model-free replay; not shipped in the installed wheel |
| [ab-benchmark.md](ab-benchmark.md) | The frozen live-model A/B protocols: v1 (8 tasks, default), v2 (30 tasks) and v3 (6 large-result tasks), with measured pairs, provider-token checks, a bounded single-turn request-wide A/B and a realistic four-turn pipeline A/B |

## Operations and contribution

| Document | Answers |
|---|---|
| [troubleshooting.md](troubleshooting.md) | Restore statuses, plugin state, removal and common failures |
| [upgrade-and-uninstall.md](upgrade-and-uninstall.md) | Update checks and `--apply`, manual and source upgrades, per-client uninstall, what is removed and kept, local cleanup paths |
| [telemetry.md](telemetry.md) | Optional OTLP metrics, trace sampling, failure behavior and privacy boundary |
| [../SECURITY.md](../SECURITY.md) | Threat model, storage protections, prompt-injection handling |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Development, tests and pull-request expectations |
| [release.md](release.md) | Trusted Publishing, versioning, TestPyPI rehearsal and production approval |
| [repository-settings.md](repository-settings.md) | What the files in `.github/` enforce, the current protection and environment state inspected on GitHub, and the settings only an administrator can change |
