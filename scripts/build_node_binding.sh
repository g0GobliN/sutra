#!/usr/bin/env bash
# Build the N-API binding and place it where index.js loads it.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
crate="$root/rust/sutra-node"
cargo build --release --manifest-path "$crate/Cargo.toml"
case "$(uname -s)" in
  Darwin) artifact=libsutra_node.dylib ;;
  *) artifact=libsutra_node.so ;;
esac
cp "$crate/target/release/$artifact" "$crate/sutra_node.node"
echo "built rust/sutra-node/sutra_node.node"
