## Title

<!-- The title says what the change does, not which process produced it:

         type(scope): imperative summary

     Lowercase, no trailing period, 72 characters or fewer. The scope is
     optional and names the host or module the change touches.

         fix(opencode): isolate V1 plugin state per factory
         fix(cli): resolve the fnm multishell dir before wiring hooks
         fix(proxy): correlate provider usage with native sessions
         docs: correct the install flag and the Node version note
         perf(compress): skip re-tokenizing output that is already trimmed

     Types: feat, fix, docs, perf, refactor, test, build, ci, chore.
     Scopes in use: cli, proxy, compress, store, hermes, claude-code,
     codex, opencode, openclaw, mcp, bench, ci.
-->

## Summary

<!-- What does this change, in one or two sentences? -->

## Motivation

<!-- Why is it necessary? Link the issue or the failing case. -->

## Changes

<!-- The main modifications. One rule per PR: a new compression rule, a fix to
one, a recovery change, or documentation. -->

## Recoverability

<!-- Delete this section when the change cannot affect stored output. -->

Marker text the model sees:

```
<!-- paste it here, with the byte count -->
```

`sutra_restore` call that gets the elided content back:

```
<!-- id, mode, response status -->
```

| | before | after |
|---|---|---|
| fixture | | |

From `bench/benchmark.py`; paste the fixture alongside if it is new.

## Testing

- [ ] Tests added or updated for the new behavior, and the test fails on the old behavior
- [ ] `python -m pytest -q` passes
- [ ] `ruff check .` passes
- [ ] `hermes plugins validate .` passes (if Hermes is installed)
- [ ] `python -m build` and `python scripts/verify_dist.py dist` pass (if packaging changed)

## Compatibility

- [ ] No breaking change: existing stored output and configuration keep working
- [ ] Breaking changes are explained above, with the migration path

## Security

- [ ] No secrets, credentials or private paths were introduced
- [ ] No unsafe permission was introduced in a workflow (`.github/workflows/`)
- [ ] Execution, integration or configuration-handling changes were considered for
      their effect on what a host is allowed to do

## Documentation

- [ ] Documentation was updated where the behavior is user-visible
- [ ] No documentation change is needed

## Checklist

- [ ] The change follows the conventions in `CONTRIBUTING.md`; no rule there was relaxed
- [ ] The change is scoped to one concern and contains no unrelated modification
- [ ] No new dependency was added (SUTRA has one runtime dependency, `cryptography>=46`)
- [ ] The pull request title follows `type(scope): summary` and says what changed, not which process produced it
