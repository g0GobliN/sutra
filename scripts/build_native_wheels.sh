#!/usr/bin/env bash
# Build the pure wheel and the four optional native wheels into one directory.
# Nothing is uploaded; this is the local/CI wheelhouse step before publishing.
#
# Usage: scripts/build_native_wheels.sh [outdir] [python]
# Requires: python -m pip install maturin build
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
outdir=${1:-"$repo_root/dist-native"}
python_bin=${2:-python3}
mkdir -p "$outdir"

for crate in core-rs engine-rs language-rs parsers-rs; do
    (cd "$repo_root/rust/$crate" && \
        maturin build --release --out "$outdir" --interpreter "$python_bin")
done

"$python_bin" -m build --wheel --outdir "$outdir" "$repo_root"
echo "wheelhouse: $outdir"
ls -1 "$outdir"/*.whl
