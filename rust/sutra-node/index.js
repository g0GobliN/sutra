// Node entry point for the Rust core. The native module is built by
// scripts/build_node_binding.sh; without it require() fails loudly rather than
// silently falling back to a Python process.
const fs = require("node:fs");
const path = require("node:path");

const artifact = path.join(__dirname, "sutra_node.node");

if (!fs.existsSync(artifact)) {
  throw new Error(
    `sutra-node is not built (${artifact}); run scripts/build_node_binding.sh first`,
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
  compressText: binding.compressText,
  compress_text: binding.compressText,
  compressToolDescription: binding.compressToolDescription,
  compress_tool_description: binding.compressToolDescription,
  compressLine: binding.compressLine,
  compress_line: binding.compressLine,
};
