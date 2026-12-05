#!/usr/bin/env bash
# Build the N-API binding and place it where index.js loads it.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
crate="$root/rust/sutra-node"
cargo build --release --manifest-path "$crate/Cargo.toml"
case "$(uname -s)" in
  Darwin) artifact=libsutra_node.dylib ;;
  MINGW*|MSYS*|CYGWIN*) artifact=sutra_node.dll ;;
  Linux*) artifact=libsutra_node.so ;;
  *) echo "unsupported platform: $(uname -s)" >&2; exit 1 ;;
esac
cp "$crate/target/release/$artifact" "$crate/sutra_node.node"
echo "built rust/sutra-node/sutra_node.node"
