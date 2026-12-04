#!/usr/bin/env bash
# Builds every rust/*-rs crate and drops the shared object where
# its Python package imports it; CI runs this before the suite so
# the differential tests exercise the extension instead of skipping.
# Build the optional Rust extension modules and copy each into the Python
# package that imports it. Every extension is optional: `sutra` falls back to
# the pure-Python implementation when a module is missing, so this script only
# decides whether the Rust path is exercised.
#
# Usage: scripts/build_rust_extensions.sh
set -euo pipefail

# ``--optional`` degrades a missing or too-old toolchain to a warning: a user
# install can then run the Python path without the accelerator. CI calls this
# script without the flag on purpose, so a broken accelerator fails the build
# instead of silently rotting.
optional=0
if [[ "${1:-}" == "--optional" ]]; then
    optional=1
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_root"

built_any=0
for manifest in rust/*-rs/Cargo.toml; do
    [ -e "$manifest" ] || continue
    crate_dir=${manifest%/Cargo.toml}

    package_name=$(sed -n 's/^name = "\([^"]*\)"$/\1/p' "$crate_dir/Cargo.toml" | head -n 1)
    lib_name=$(awk '
        /^\[lib\]/ { in_lib = 1; next }
        /^\[/ { in_lib = 0 }
        in_lib && $1 == "name" { value = $3; gsub(/"/, "", value); print value; exit }
    ' "$crate_dir/Cargo.toml")
    # Cargo defaults the library name to the package name, with dashes
    # replaced by underscores.
    lib_name=${lib_name:-${package_name//-/_}}
    if [ -z "$lib_name" ]; then
        echo "skip $crate_dir: no package name" >&2
        continue
    fi

    if ! (cd "$crate_dir" && cargo build --release); then
        if [ "$optional" -eq 1 ]; then
            echo "warning: $crate_dir did not build; keeping the Python path" >&2
            continue
        fi
        echo "$crate_dir did not build" >&2
        exit 1
    fi

    # cargo names the artifact per platform: lib<name>.so (Linux),
    # lib<name>.dylib (macOS), <name>.dll (Windows). Pick the one it built.
    built=""
    for candidate in "$crate_dir"/target/release/lib"$lib_name".so \
                     "$crate_dir"/target/release/lib"$lib_name".dylib \
                     "$crate_dir"/target/release/"$lib_name".dll; do
        [ -f "$candidate" ] && built="$candidate" && break
    done
    if [ -z "$built" ]; then
        echo "missing build artifact for $lib_name in $crate_dir/target/release" >&2
        exit 1
    fi

    package=$(basename "$crate_dir" | sed 's/-rs$/_rs/')
    case "$built" in
        *.dll) destination="$crate_dir/python/$package/_native.abi3.pyd" ;;
        *)     destination="$crate_dir/python/$package/_native.abi3.so" ;;
    esac
    package_init="$crate_dir/python/$package/__init__.py"
    if [ ! -f "$package_init" ]; then
        echo "missing Python package: $package_init" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$destination")"
    cp "$built" "$destination"
    echo "built $destination"
    built_any=1
done

# The registry order is part of the contract: `find` returns matches in the
# order the Python registry declares its parsers. Assert it here so a drift
# fails CI instead of silently changing first-match behaviour.
if [ -f rust/parsers-rs/python/parsers_rs/_native.abi3.so ]; then
    python3 - <<'PY'
import importlib.util
import sys
from pathlib import Path

root = Path.cwd()
spec = importlib.util.spec_from_file_location(
    "sutra_plugin", root / "__init__.py", submodule_search_locations=[str(root)]
)
pkg = importlib.util.module_from_spec(spec)
sys.modules["sutra_plugin"] = pkg
spec.loader.exec_module(pkg)
parsers = importlib.import_module("sutra_plugin.parsers")

scanner = parsers._RUST_SCANNER
if scanner is None:
    raise SystemExit("scanner extension missing after build")
order = list(scanner.parser_order())
registry = [parser.name for parser in parsers.PARSER_REGISTRY._parsers]
if order != registry:
    raise SystemExit(f"scanner order {order} != registry order {registry}")
print(f"scanner order matches the {len(registry)}-parser registry")
PY
fi

if [ "$built_any" -eq 0 ]; then
    echo "no Rust extension crates found under rust/" >&2
    exit 1
fi
