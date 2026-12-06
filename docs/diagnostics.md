# Inspecting what runs

`sutra explain` answers the questions a `print` statement would, without
reading the source and without revealing private paths.

```console
$ sutra explain
sutra 0.6.3 at /opt/sutra/cli.py
  scanner   rust/parsers-rs    native: parsers.find and _word_in
  wording   rust/language-rs   native: language.compress_text and compress_tool_description
  patch     rust/engine-rs     native: engine._looks_like_patch
  elision   rust/core-rs       native: engine._elide_middle
```

## Topics

| Topic | Answers |
|---|---|
| `architecture` | The version, the Python module handling the value, and for each Rust crate whether this interpreter loaded it or fell back to Python |
| `pipeline` | The mode, the stage order a tool result goes through, and the search settings |
| `paths` | The store, stats log, replay file and ledger in use, with the home directory replaced by `~` |

Every topic takes `--json` and prints the same facts as a document.

## Where the other reports live

| Question | Command |
|---|---|
| Which clients are installed and configured | `sutra status` |
| Whether an installed integration actually works | `sutra doctor` |
| How many results were rewritten and what was saved | `sutra stats` |
| Which engine each mode turns on | `sutra mode` |
| The effective configuration, resolved | `sutra config` |
| Reproducible timings for the native paths | `python3 scripts/bench_rust_paths.py` |

`sutra explain` decides "native" from what the loader found at import time, so
a crate that was built after the interpreter started still reports the
fallback it is actually using. Rebuild with
`./scripts/build_rust_extensions.sh` and start the host again.
