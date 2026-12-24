#!/usr/bin/env bash
# Build the single-distribution sutra-agent platform wheel and sdist.
#
# The four PyO3 extensions compile into one platform-specific cp39-abi3 wheel
# (setuptools-rust); there are no separate sutra-agent-native-* distributions
# and no pure-Python fallback wheel. Building from source requires a Rust
# toolchain; installing the built wheel does not.
#
# Usage: scripts/build_native_wheels.sh [outdir] [python]
# Requires: python -m pip install build setuptools-rust
# Optional environment:
#   SUTRA_WHEEL_PLATFORM  wheel platform tag override (Linux defaults to
#                         manylinux_2_34_x86_64 / manylinux_2_34_aarch64)
#   SUTRA_BUILD_SDIST=0   skip the sdist (multi-platform CI jobs)
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
outdir=${1:-"$repo_root/dist-native"}
python_bin=${2:-python3}
mkdir -p "$outdir"
outdir=$(cd "$outdir" && pwd)
case "$python_bin" in
    /*) ;;
    *) python_bin=$(command -v "$python_bin") ;;
esac

# Local test runs leave Python bytecode beside package sources; setuptools
# copies package directories verbatim, and verify_dist rejects caches.
find "$repo_root" -type d -name target -prune -o -type d -name __pycache__ \
    -prune -exec rm -rf {} +

if [ "$(uname -s)" = "Linux" ] && [ -z "${SUTRA_WHEEL_PLATFORM:-}" ]; then
    case "$(uname -m)" in
        x86_64|amd64) export SUTRA_WHEEL_PLATFORM=manylinux_2_34_x86_64 ;;
        aarch64|arm64) export SUTRA_WHEEL_PLATFORM=manylinux_2_34_aarch64 ;;
    esac
fi
platform_args=()
if [ -n "${SUTRA_WHEEL_PLATFORM:-}" ]; then
    platform_args+=(--config-setting="--build-option=--plat-name=${SUTRA_WHEEL_PLATFORM}")
fi

if [ "${SUTRA_BUILD_SDIST:-1}" != "0" ]; then
    "$python_bin" -m build --sdist --no-isolation --outdir "$outdir" "$repo_root"
fi
if [ "${#platform_args[@]}" -gt 0 ]; then
    "$python_bin" -m build --wheel --no-isolation --outdir "$outdir" \
        "${platform_args[@]}" "$repo_root"
else
    "$python_bin" -m build --wheel --no-isolation --outdir "$outdir" "$repo_root"
fi

"$python_bin" "$repo_root/scripts/check_native_lockstep.py" "$outdir"
"$python_bin" "$repo_root/scripts/verify_dist.py" "$outdir"

echo "wheelhouse: $outdir"
ls -1 "$outdir"/*.whl "$outdir"/*.tar.gz 2>/dev/null || true
