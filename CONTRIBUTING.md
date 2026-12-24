# Contributing to SUTRA

Thanks for looking. By participating, you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

This is a small, deliberately conservative plugin: it sits in front of a model's context and writes tool output to disk, so a rule that removes too much — or promises bytes it did not keep — is worse than a rule that removes nothing.

## The rules that will not be relaxed

- **Never invent content.** Only remove, collapse, elide or compact existing wording. Recoverable previews and elisions carry a marker naming what was removed and how to restore it; preserve-gated prose and tool-schema compaction in the hybrid request optimizer rewrite wording without a recovery id. See [docs/reference/contract.md](docs/reference/contract.md).
- **Never rewrite a diff.** Patches and `git diff` output must be byte-identical.
- **Never reshape a payload.** A JSON array in is a JSON array out; a document in re-parses as a document. If a truncation cannot be represented without changing the schema, do not perform it.
- **Never lose the end of a traceback.**
- **Never cite an id that is not on disk.** The marker is written after the original is stored, or it says the original was not retained.
- **Never exceed a configured bound.** `SUTRA_MAX_BYTES` caps the rewrite; the store caps entry size, total size, count and age; retrieval caps its response.
- **Never run retrieved text.** Recovery is literal and read-only.
- **Never raise.** Any unexpected shape returns the original result.
- **Always record the saving** in the stats file so a claim can be checked.

## Development

```bash
git clone https://github.com/g0GobliN/sutra
cd sutra
python3 -m venv .venv
.venv/bin/pip install pytest ruff
.venv/bin/python -m pytest tests -q
.venv/bin/python bench/benchmark.py      # optional: refreshes deterministic fixture artifacts
.venv/bin/python bench/hybrid_stack.py   # optional: refreshes the deterministic combined-stack benchmark
```

If you have Hermes installed, also run the loader the way Hermes does:

```bash
hermes plugins validate .
```

The documentation map, including the authoritative integration matrix and the
release runbook, is in [docs/README.md](docs/README.md).

That check loads the plugin, calls `register()`, and verifies the manifest
declares exactly the tools and middleware that were registered. A plugin that
fails it does not load in a real session.

## Continuous integration

Every code pull request runs the suite before a maintainer looks at it;
documentation-only changes skip the heavy matrix through path classification
while the lint and link checks still run.

- `ci.yml` — Python 3.11–3.14 on Linux, Windows 3.11–3.14, macOS 3.13 on pushes
  to `main` and manual runs (not pull requests because hosted macOS runners have
  not been assigned on this repository), the installed wheel exercised through
  the CLI, a hyphenated checkout, Hermes validation and the live adapter tests.
- `lint.yml` — `ruff check .` at the pinned version, plus
  `scripts/check_github_config.py`, which validates the workflows, issue forms,
  Dependabot configuration and `CODEOWNERS`, and checks the workflows'
  permissions and triggers; a separate docs job runs
  `scripts/check_markdown_links.py`.

`security.yml` audits the optional dependencies and the workflow trust
boundaries, `codeql.yml` analyzes the Python sources, and
`dependency-review.yml` fails a pull request that introduces a high or critical
advisory. None of them need anything from you beyond a normal pull request.

Run the same commands in your checkout before opening it: `python -m pytest tests -q` and
`ruff check .`. The release workflow is manual (`workflow_dispatch`) and only
publishes from a tag; you do not need to touch it. What each workflow enforces, and which protections
live in repository settings rather than in these files, is recorded in
[docs/development/repository-settings.md](docs/development/repository-settings.md).

Report a vulnerability through the private advisory page described in
[SECURITY.md](SECURITY.md), not in an issue or a pull request.

## What makes a good pull request

1. **One rule per PR.** A new compression rule, a fix to an existing one, a
   recovery change, or a docs change — not several at once.
2. **A failing test first.** The test should show the shape that is currently
   mishandled. Use a real tool result if you have one — paste it as a fixture,
   with secrets removed.
3. **Proof it is still recoverable.** Show the marker text the model would see,
   the `sutra_restore` call that gets the elided content back, and the byte
   count of both.
4. **The byte numbers.** Before and after, for the fixture, from
   `bench/benchmark.py`; request-wide changes also report
   `bench/hybrid_stack.py`.
5. **No new dependencies** unless the standard library genuinely cannot do the
   job. The package currently has one runtime dependency, `cryptography>=46`,
   for encrypted store records.

## What a good bug report contains

- The tool that produced the result (`terminal`, `read_file`, a custom tool).
- The result shape — a string, or a dict and which keys.
- The size, and the `SUTRA_*` settings in force.
- What was lost or mangled, and what you expected instead.
- If recovery failed: the id, the mode, and the response status.

A report that says "it broke my output" cannot be acted on; a report with a 4 KB fixture and the settings can be fixed in one commit.

## Scope

In scope: compression rules, safety rules, the original-output store, the
retrieval protocol, configuration, measurement, the request-wide hybrid
optimizer, Hermes plugin wiring, host adapters and the stdio MCP server that
exposes the same two tools to any MCP client.

Out of scope: summarising with a model, rewriting content, network calls made
by compression, new telemetry backends, and adapters that reimplement SUTRA for
another agent framework. The existing optional OpenTelemetry exporter in
`telemetry.py` is supported and must remain best-effort and off by default. A
new MCP client is a config entry against the existing server, not a second
implementation; anything that copies the rules into a framework-specific path
needs its own discussion first. SUTRA is deterministic and runs its compression in-process on purpose.
