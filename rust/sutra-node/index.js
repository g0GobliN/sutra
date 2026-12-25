// Node entry point for the Rust core. The native module is built by
// scripts/build_node_binding.sh; without it require() fails loudly rather than
// silently falling back to a Python process.
//
// Resolution order:
//   1. ./sutra_node.node          the from-source build dropped beside index.js
//   2. ./prebuilds/<triple>/sutra_node.node   a prebuilt binary shipped in the
//      @goblin01/core package or staged from Prebuild workflow artifacts
//      triple is derived from process.platform/process.arch:
//        linux/x64  -> x86_64-unknown-linux-gnu
//        linux/arm64 -> aarch64-unknown-linux-gnu
//        darwin/x64  -> x86_64-apple-darwin
//        darwin/arm64 -> aarch64-apple-darwin
//        win32/x64   -> x86_64-pc-windows-msvc
//      any other platform/arch falls through to the throw below.
const fs = require("node:fs");
const path = require("node:path");

const ROOT_ARTIFACT = path.join(__dirname, "sutra_node.node");

function tripleForCurrentPlatform() {
  const platform = process.platform;
  const arch = process.arch;
  const table = {
    linux: { x64: "x86_64-unknown-linux-gnu", arm64: "aarch64-unknown-linux-gnu" },
    darwin: { x64: "x86_64-apple-darwin", arm64: "aarch64-apple-darwin" },
    win32: { x64: "x86_64-pc-windows-msvc" },
  };
  const archTable = table[platform];
  if (!archTable) {
    return undefined;
  }
  return archTable[arch] || undefined;
}

function prebuildArtifact() {
  const triple = tripleForCurrentPlatform();
  if (!triple) {
    return undefined;
  }
  return path.join(__dirname, "prebuilds", triple, "sutra_node.node");
}

let artifact = undefined;
if (fs.existsSync(ROOT_ARTIFACT)) {
  artifact = ROOT_ARTIFACT;
} else {
  const prebuilt = prebuildArtifact();
  if (prebuilt && fs.existsSync(prebuilt)) {
    artifact = prebuilt;
  }
}

if (!artifact) {
  const checked = [ROOT_ARTIFACT, prebuildArtifact()].filter(Boolean).join(" and ");
  throw new Error(
    `sutra-node is not built (checked ${checked}); ` +
    "run scripts/build_node_binding.sh first, or install the prebuilt " +
    "@goblin01/core package for your platform",
  );
}

const binding = require(artifact);

// napi-rs exports camelCase; the Python API is snake_case. Accept both.
module.exports = {
  find: binding.find,
  wordIn: binding.wordIn,
  word_in: binding.wordIn,
  parserOrder: binding.parserOrder,
  parser_order: binding.parserOrder,
  formatPasses: binding.formatPasses,
  format_passes: binding.formatPasses,
  looksLikePatch: binding.looksLikePatch,
  looks_like_patch: binding.looksLikePatch,
  processResult: binding.processResult,
  process_result: binding.processResult,
  processResultArity: binding.processResultArity,
  process_result_arity: binding.processResultArity,
  compressText: binding.compressText,
  compress_text: binding.compressText,
  compressToolDescription: binding.compressToolDescription,
  compress_tool_description: binding.compressToolDescription,
  compressLine: binding.compressLine,
  compress_line: binding.compressLine,
};
