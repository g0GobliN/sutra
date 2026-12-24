# Documentation

SUTRA's documentation is split by the question it answers. Start with the
[README](../README.md) for the product and installation; use this index when you
need the detail behind a claim.

## Guides

Task-oriented pages for installing, running and maintaining SUTRA.

| Document | Answers |
|---|---|
| [README](../README.md) | What SUTRA is, how to install it, and what it supports |
| [faq.md](guides/faq.md) | Short answers on cost, privacy, recovery, supported agents, modes, measured savings, platform requirements and native runtime |
| [automatic-install.md](guides/automatic-install.md) | What `sutra install` changes for each client, with backups and rollback |
| [universal-integration.md](guides/universal-integration.md) | Host-API evidence: which hook each agent documents, including Codex's PostToolUse feedback contract |
| [upgrade-and-uninstall.md](guides/upgrade-and-uninstall.md) | Update checks and `--apply`, manual and source upgrades, per-client uninstall, what is removed and kept, local cleanup paths |
| [migration.md](guides/migration.md) | Moving from legacy `SUTRA_SEARCH` installs and older modes to the unified mode setting |
| [troubleshooting.md](guides/troubleshooting.md) | Restore statuses, plugin state, removal and common failures |

## Reference

Settings, contracts and the interfaces SUTRA exposes.

| Document | Answers |
|---|---|
| [configuration.md](reference/configuration.md) | Every environment variable, default and bound, including hybrid weights and request-stage caps |
| [modes.md](reference/modes.md) | `off`/`balanced`/`aggressive`/`beast`: engine plans, request-wide hybrid layers, how the winner is chosen, migration and limits |
| [agent-policy.md](reference/agent-policy.md) | Cost-aware execution guidance: modes, variants, every host carrier, explicit overrides, safeguards and measured effect |
| [accounting.md](reference/accounting.md) | The full token and cost accounting set — formulas, fields, a worked example, enforced rules — plus the durable savings log and the `sutra stats` report over it |
| [cache.md](reference/cache.md) | The five cache layers, entry metadata, invalidation and break-even economics |
| [recovery.md](reference/recovery.md) | Marker grammar, restore modes, response statuses and bounds |
| [store.md](reference/store.md) | Encrypted store layout, key handling, quotas, eviction and rotation |
| [contract.md](reference/contract.md) | Correctness guarantees including the request-wide hybrid layers, each with the test that enforces it |
| [provider-matrix.md](reference/provider-matrix.md) | Provider usage fields, tokenizers and why no token count or price is universal |
| [output-optimization.md](reference/output-optimization.md) | What SUTRA reduces before generation across tool results and the whole request, and why post-generation output is not rewritten |
| [custom-parsers.md](reference/custom-parsers.md) | The parser contract and runtime registration with `register_parser()` |
| [capability-matrix.md](reference/capability-matrix.md) | Per-surface capability matrix and evidence, with its companion [capability-matrix.json](reference/capability-matrix.json) |
| [diagnostics.md](reference/diagnostics.md) | `sutra explain`: which Rust extensions loaded, the stage order, and where the store and logs live, with home paths redacted |
| [tui.md](reference/tui.md) | `sutra-tui`: the terminal dashboard over configuration, hosts, savings, store, modes and Doctor |
| [ui.md](reference/ui.md) | The shared CLI/TUI theme: palette, themed commands, `NO_COLOR`, JSON and non-TTY fallbacks |
| [telemetry.md](reference/telemetry.md) | Optional OTLP metrics, trace sampling, failure behavior and privacy boundary |
| [json-array-preview.md](reference/json-array-preview.md) | Why a safe generic array preview is deferred |

## Architecture

How SUTRA is put together and why the pieces behave the way they do.

| Document | Answers |
|---|---|
| [architecture.md](architecture/architecture.md) | Core engine, storage and recovery, request-wide hybrid optimizer, adapters, safety guarantees and references |
| [hybrid-optimizer-design.md](architecture/hybrid-optimizer-design.md) | Implemented request-wide hybrid optimizer: layers, mode profiles, weighted cost, greedy control, host seams and verification |
| [optimization-model.md](architecture/optimization-model.md) | The result-stage SPC/SROF/SEOF/SACE/SMESP model and the request-wide weighted greedy layer, with what is estimated rather than measured |
| [rust-engine.md](architecture/rust-engine.md) | The required native extensions: crates, build, single platform wheel, Python-owned scope, native-latency measurements, Node binding and limits |
| [semantic-retrieval.md](architecture/semantic-retrieval.md) | Why semantic ranking is not offered yet |
| [context-intelligence.md](architecture/context-intelligence.md) | Budgeted context selection: relevance formula, exact and greedy algorithms, measured near-duplicate accuracy |
| [redundancy.md](architecture/redundancy.md) | Dependency-aware classification of repeated work: reuse, revalidate, must execute or unknown |

## Integrations

| Document | Answers |
|---|---|
| [integrations.md](integrations/integrations.md) | The authoritative per-client matrix: mechanism, automatic or explicit, request-wide hybrid seams, install, verification, limits |
| [host-validation.md](integrations/host-validation.md) | The host contract, what the suite covers, and how to prove a live installation with `sutra restore` |

## Development

Benchmarks, releases and repository operations.

| Document | Answers |
|---|---|
| [benchmark.md](development/benchmark.md) | Fixtures, method, timings, memory and reproduction |
| [ab-benchmark.md](development/ab-benchmark.md) | The frozen live-model A/B protocols: v1 (8 tasks, default), v2 (30 tasks) and v3 (6 large-result tasks), with measured pairs, provider-token checks, a bounded single-turn request-wide A/B and a realistic four-turn pipeline A/B |
| [eval-harness.md](development/eval-harness.md) | Development-only eval harness: three-condition A/B/C task runner and model-free replay; not shipped in the installed wheel |
| [competitive-analysis.md](development/competitive-analysis.md) | Source-backed comparison with Caveman and Ponytail: architecture, capabilities, adopt/adapt/retain/reject decisions and remaining optional work |
| [release.md](development/release.md) | Trusted Publishing, versioning, TestPyPI rehearsal and production approval |
| [versioning.md](development/versioning.md) | Public compatibility rules, version sources and release-line conventions |
| [repository-settings.md](development/repository-settings.md) | What the files in `.github/` enforce, the current protection and environment state inspected on GitHub, and the settings only an administrator can change |

## Decisions and project

| Document | Answers |
|---|---|
| [adr/0001-mode-policy-seam.md](adr/0001-mode-policy-seam.md) | Why one `ModePolicy` seam owns every mode-controlled feature |
| [adr/0002-python-reference-rust-accelerators.md](adr/0002-python-reference-rust-accelerators.md) | Historical: why Python was the reference engine and Rust an optional accelerator; 0.1.3 makes the bundled Rust extensions required |
| [adr/0003-hybrid-cost-optimizer.md](adr/0003-hybrid-cost-optimizer.md) | Why request-wide optimization is one cache-aware, preserving controller |
| [adr/README.md](adr/README.md) | Index of architecture decision records |
| [../GLOSSARY.md](../GLOSSARY.md) | Shared domain terms: mode, ModePolicy, policy, marker, recovery, adapter and seam |
| [../SECURITY.md](../SECURITY.md) | Threat model, storage protections, prompt-injection handling |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Development, tests and pull-request expectations |
