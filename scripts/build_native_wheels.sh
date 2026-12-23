#!/usr/bin/env bash
# Build the pure wheel and the four required native wheels into one directory.
# Nothing is uploaded; this is the local/CI wheelhouse step before publishing.
#
# Usage: scripts/build_native_wheels.sh [outdir] [python]
# Requires: python -m pip install maturin build
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
outdir=${1:-"$repo_root/dist-native"}
python_bin=${2:-python3}
mkdir -p "$outdir"

# Local test runs leave Python bytecode caches beside the wheel packages;
# maturin copies python-source trees verbatim, and verify_dist rejects any
# __pycache__ or .pyc that reaches a wheel.
find "$repo_root/rust" -type d -name __pycache__ -prune -exec rm -rf {} +

for crate in core-rs engine-rs language-rs parsers-rs; do
    (cd "$repo_root/rust/$crate" && \
        maturin build --release --out "$outdir" --interpreter "$python_bin")
done

"$python_bin" -m build --wheel --outdir "$outdir" "$repo_root"

# Validate the wheelhouse: every native distribution must stay in lockstep
# with the required dependencies, and each wheel must pass the same content checks
# used for a release. The checks copy one wheel at a time into a temp dir
# because verify_dist expects a single release directory.
"$python_bin" "$repo_root/scripts/check_native_lockstep.py" "$outdir"
check_one() {
    local wheel=$1
    local tmp
    tmp=$(mktemp -d)
    cp "$wheel" "$tmp/"
    "$python_bin" "$repo_root/scripts/verify_dist.py" "$tmp"
    rm -rf "$tmp"
}
for wheel in "$outdir"/sutra_agent-*.whl "$outdir"/sutra_agent_native_*.whl; do
    check_one "$wheel"
done

echo "wheelhouse: $outdir"
ls -1 "$outdir"/*.whl
