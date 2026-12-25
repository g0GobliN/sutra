# Inspecting what runs

`sutra explain` answers the questions a `print` statement would, without
reading the source and without revealing private paths.

```console
$ sutra explain
sutra 0.1.5 at /opt/sutra/cli.py
  scanner   rust/parsers-rs    native: parsers.find and _word_in
  wording   rust/language-rs   native: language.compress_text and compress_tool_description
  patch     rust/engine-rs     native: engine._looks_like_patch
  elision   rust/core-rs       native: engine._elide_middle
```

## Topics

| Topic | Answers |
|---|---|
| `architecture` | The version, the Python module handling the value, and for each required Rust crate whether this interpreter loaded it at import |
| `pipeline` | The mode, the stage order a tool result goes through, and the search settings |
| `paths` | The store, stats log, replay file and ledger in use, with the home directory replaced by `~` |

Every topic takes `--json` and prints the same facts as a document.

## Recording, replaying and timing

`sutra logs` prints the newest records in the savings log: when, which tool,
which rule, the bytes before and after, and the recovery id. The tool output
itself is never written to that log, so the command cannot show it; a record
whose id you want to read is fetched with `sutra restore --id`.

`sutra benchmark` times the build you are running on a generated payload and
reports the bytes before and after and the latency. It redirects both the
store and the savings log to a temporary directory, so a run cannot evict a
real entry or add rows an operator would later read as production traffic.

`sutra integrations list` reports every supported host, whether it was
detected and how its adapter runs. Detection evidence names files, so the
home directory is replaced by `~` here too.

## Where the other reports live

| Question | Command |
|---|---|
| Which clients are installed and configured | `sutra status` |
| Whether an installed integration actually works | `sutra doctor` |
| How many results were rewritten and what was saved (by rule, tool and host) | `sutra stats` |
| Which engine each mode turns on | `sutra mode` |
| The effective configuration, resolved | `sutra config` |
| The resolved agent policy, variant and carrier state | `sutra policy [--json]` |
| Which supported hosts exist and which are detected | `sutra integrations list` |
| The newest savings records, without the tool output | `sutra logs` |
| A timing for this build over a generated payload | `sutra benchmark` |
| Reproducible timings for the native paths | `python3 scripts/bench_rust_paths.py` |

`sutra explain` decides "native" from what the loader found at import time, so
a crate that was built after the interpreter started still reports the state it
loaded. Rebuild with `./scripts/build_rust_extensions.sh` and start the host
again.
