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

    (cd "$crate_dir" && cargo build --release)

    built="$crate_dir/target/release/lib${lib_name}.so"
    if [ ! -f "$built" ]; then
        echo "missing build artifact: $built" >&2
        exit 1
    fi

    package=$(basename "$crate_dir" | sed 's/-rs$/_rs/')
    destination="$crate_dir/python/$package/_native.abi3.so"
    mkdir -p "$(dirname "$destination")"
    cp "$built" "$destination"
    echo "built $destination"
    built_any=1
done

if [ "$built_any" -eq 0 ]; then
    echo "no Rust extension crates found under rust/" >&2
    exit 1
fi
