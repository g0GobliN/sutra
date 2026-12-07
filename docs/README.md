# Documentation

SUTRA's documentation is split by the question it answers. Start with the
[README](../README.md) for the product and installation; use this index when you
need the detail behind a claim.

## Getting started and integrations

| Document | Answers |
|---|---|
| [README](../README.md) | What SUTRA is, how to install it, and what it supports |
| [integrations.md](integrations.md) | The authoritative per-client matrix: mechanism, automatic or explicit, install, verification, limits |
| [automatic-install.md](automatic-install.md) | What `sutra install` changes for each client, with backups and rollback |
| [universal-integration.md](universal-integration.md) | Host-API evidence: which hook each agent documents, including Codex's PostToolUse feedback contract |
| [configuration.md](configuration.md) | Every environment variable, default and bound |
| [diagnostics.md](diagnostics.md) | `sutra explain`: which Rust extensions loaded, the stage order, and where the store and logs live, with home paths redacted |
| [rust-engine.md](rust-engine.md) | The native extension: crates, build, fallbacks, measurements, Node binding and limits |
| [host-validation.md](host-validation.md) | The host contract, what the suite covers, and how to prove a live installation with `sutra restore` |
| [modes.md](modes.md) | `off`/`balanced`/`aggressive`/`beast`: what each enables, how the winner is chosen, migration and limits |
| [custom-parsers.md](custom-parsers.md) | The parser contract and runtime registration with `register_parser()` |
| [agent-policy.md](agent-policy.md) | Cost-aware session guidance: modes, Hermes API, safeguards and limits |
| [redundancy.md](redundancy.md) | Dependency-aware classification of repeated work: reuse, revalidate, must execute or unknown |
| [cache.md](cache.md) | The five cache layers, entry metadata, invalidation and break-even economics |
| [provider-matrix.md](provider-matrix.md) | Provider usage fields, tokenizers and why no token count or price is universal |
| [output-optimization.md](output-optimization.md) | What SUTRA can and cannot save before and after model generation |

## Correctness and recovery

| Document | Answers |
|---|---|
| [contract.md](contract.md) | The guarantees, each with the test that enforces it |
| [recovery.md](recovery.md) | Marker grammar, restore modes, response statuses and bounds |
| [json-array-preview.md](json-array-preview.md) | Why a safe generic array preview is deferred |
| [semantic-retrieval.md](semantic-retrieval.md) | Why semantic ranking is not offered yet |

## Evidence

| Document | Answers |
|---|---|
| [benchmark.md](benchmark.md) | Fixtures, method, timings, memory and reproduction |
| [optimization-model.md](optimization-model.md) | The SPC/SROF/SEOF/SACE/SMESP model, where each formula runs, and what is estimated rather than measured |
| [context-intelligence.md](context-intelligence.md) | Budgeted context selection: relevance formula, exact and greedy algorithms, measured near-duplicate accuracy |
| [accounting.md](accounting.md) | The full token and cost accounting set — formulas, fields, a worked example, enforced rules — plus the durable savings log and the `sutra stats` report over it |
| [phase2-hermes-cost-report.md](phase2-hermes-cost-report.md) | Model-free Hermes cost replay: definitions, savings, quality and what is not measured |
| [effectiveness-pilot.md](effectiveness-pilot.md) | The completed deterministic and host-adapter pilot, with live metrics marked unavailable |
| [ab-benchmark.md](ab-benchmark.md) | The frozen live-model A/B protocols: v1 (8 tasks, default) and v2 (30 tasks); not yet run |

## Operations and contribution

| Document | Answers |
|---|---|
| [troubleshooting.md](troubleshooting.md) | Restore statuses, plugin state, removal and common failures |
| [telemetry.md](telemetry.md) | Optional OTLP metrics, trace sampling, failure behavior and privacy boundary |
| [../SECURITY.md](../SECURITY.md) | Threat model, storage protections, prompt-injection handling |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Development, tests and pull-request expectations |
| [release.md](release.md) | Trusted Publishing, versioning, TestPyPI rehearsal and production approval |
| [repository-settings.md](repository-settings.md) | What the files in `.github/` enforce, the protection state inspected on GitHub, and the settings only an administrator can change |

## Historical prototypes

The original OpenCode bridge spike and internal prototypes were removed from the
public release. The shipped integration is documented in
[automatic-install.md](automatic-install.md) and
[integrations.md](integrations.md).
