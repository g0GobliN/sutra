// The SUTRA host bundle: every stage this harness exposes, in one package.
//
//   tools/pre-execute   answer whether this call already produced a stored result
//   tools/post-execute  rewrite a tool result the model is about to read
//   mcpManager.register expose sutra_restore so a marker's id can be exchanged
//                       for the exact bytes the store kept
//
// Both stages call the same seam (`python -m sutra process-result`), so a host
// with no Python-side plugin still trims and still recovers.

import { spawn, spawnSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'dsh-sutra-host'

// Cordis reads `inject` as a service-name map: an object key would be taken as
// a service called "required". Only the tool service is a hard dependency, so
// the bundle starts as soon as it exists; anything else is read defensively.
export const inject = ['tools']

// The compiled binding is synchronous N-API, so it runs in a worker thread
// with this wall-clock bound (capped by config.timeoutMs). A stalled call is
// abandoned, the worker is replaced, and the Python seam answers instead.
const NATIVE_TIMEOUT_MS = 2500
// Mirror the engine's refusal ceiling. Declining oversized inputs also bounds
// what the worker is asked to copy and process.
const MAX_NATIVE_INPUT_BYTES = 64 * 1024 * 1024

const requireHere = createRequire(import.meta.url)

const DEFAULTS = {
  // Answer the rewrite with the compiled core instead of starting Python for
  // every result. Off by default: an operator turns it on after the binding is
  // built on that machine, and anything it cannot answer falls back to Python.
  native: false,
  python: 'python3',
  pythonPath: '',
  timeoutMs: 4000,
  minTextBytes: 2048,
}

// Same resolution as the Python adapter: DSH_HOME (or ~/.dsh), then sutra/.
function defaultHome() {
  const raw = process.env.DSH_HOME
  const value = typeof raw === 'string' ? raw.trim() : ''
  const base = value ? expandHome(value) : join(homedir(), '.dsh')
  return join(base, 'sutra')
}

// Mode is resolved by the Python seam at runtime from SUTRA_MODE, the mode
// file, legacy SUTRA_SEARCH and the default, exactly as the CLI does. Only an
// explicit, valid mode in the bundle config overrides that resolution.
const MODES = ['off', 'balanced', 'aggressive', 'beast']
const MODE_ALIASES = {
  0: 'off', false: 'off', no: 'off', disabled: 'off', none: 'off',
  1: 'balanced', true: 'balanced', on: 'balanced', safe: 'balanced',
  maximum: 'aggressive', max: 'aggressive',
}

function normalizedMode(value) {
  if (typeof value !== 'string' || value.trim() === '') return undefined
  const raw = value.trim().toLowerCase()
  const normalized = MODE_ALIASES[raw] || raw
  return MODES.includes(normalized) ? normalized : undefined
}

function configuredMode(rawConfig) {
  if (!rawConfig || typeof rawConfig !== 'object') return undefined
  return normalizedMode(rawConfig.mode)
}

const OFF_VALUES = new Set(['0', 'false', 'off', 'no'])

function modeFileMode() {
  try {
    const raw = process.env.SUTRA_MODE_FILE
    const target = expandHome(raw && raw.trim() ? raw : '~/.sutra/mode')
    if (!target) return undefined
    const first = readFileSync(target, 'utf8').split(/\r?\n/, 1)[0]
    return normalizedMode(first)
  } catch {
    return undefined
  }
}

// Resolve the full-off switch fresh on each stage call, matching the Python
// resolver: SUTRA_ENABLED, an explicit bundle mode, SUTRA_MODE, then the mode
// file (legacy SUTRA_SEARCH=off stays enabled). A failed read fails open.
function seamEnabled(config) {
  const rawEnabled = process.env.SUTRA_ENABLED
  if (rawEnabled !== undefined && String(rawEnabled).trim() !== '') {
    if (OFF_VALUES.has(String(rawEnabled).trim().toLowerCase())) return false
  }
  if (config && config.mode) return config.mode !== 'off'
  const rawMode = process.env.SUTRA_MODE
  if (rawMode !== undefined && String(rawMode).trim() !== '') {
    const mode = normalizedMode(rawMode)
    if (mode !== undefined) return mode !== 'off'
  }
  const fileMode = modeFileMode()
  if (fileMode !== undefined) return fileMode !== 'off'
  return true
}

const POLICY_MARKER = 'SUTRA cost policy'

function resolvePolicyText(config) {
  try {
    const reply = spawnSync(
      config.python,
      ['-m', 'sutra', 'policy', '--json'],
      { env: seamEnvironment(config), encoding: 'utf8', timeout: config.timeoutMs },
    )
    if (!reply || reply.status !== 0) return null
    let parsed
    try {
      parsed = JSON.parse(reply.stdout)
    } catch {
      return ''
    }
    if (parsed && parsed.uniform === true && typeof parsed.inject === 'string') {
      return parsed.inject
    }
    return ''
  } catch {
    // Fail open: a policy probe must never break host startup.
    return null
  }
}

function expandHome(value) {
  if (typeof value !== 'string' || value === '') return ''
  if (value !== '~' && !value.startsWith('~/') && !value.startsWith('~\\')) return value
  return value === '~' ? homedir() : join(homedir(), value.slice(2))
}

function hostName() {
  const configured = process.env.SUTRA_HOST
  return configured && String(configured).trim() !== ''
    ? String(configured).trim()
    : 'dsh'
}
if (!process.env.SUTRA_HOST || String(process.env.SUTRA_HOST).trim() === '') {
  process.env.SUTRA_HOST = hostName()
}

function seamEnvironment(config) {
  const env = {
    ...process.env,
    PYTHONPATH: config.pythonPath || process.env.PYTHONPATH || '',
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
    SUTRA_HOST: hostName(),
    SUTRA_STORE_DIR: join(config.home, 'store'),
    SUTRA_STATS_FILE: join(config.home, 'stats.jsonl'),
  }
  if (config.mode) env.SUTRA_MODE = config.mode
  return env
}

/** The session id a call is keyed on, when the host exposes one. */
function sessionOf(exec) {
  const id = exec?.agent?.session?.id
  return typeof id === 'string' ? id : ''
}

/** Read an environment switch the way the Python side does. */
function envFlag(name, fallback) {
  const raw = process.env[name]
  if (raw === undefined || raw === '') return fallback
  return !['0', 'false', 'off', 'no'].includes(String(raw).toLowerCase())
}

/**
 * The compiled core, when this machine has it.
 *
 * Resolved once and lazily: a host installed without the binding must keep
 * working through the Python seam, and a broken binding must not take the tool
 * stage down with it. `undefined` means "not asked yet", `null` "unavailable".
 */
let nativeCore
let nativeCorePath = null

function nativeTriple() {
  const table = {
    linux: { x64: "x86_64-unknown-linux-gnu", arm64: "aarch64-unknown-linux-gnu" },
    darwin: { x64: "x86_64-apple-darwin", arm64: "aarch64-apple-darwin" },
    win32: { x64: "x86_64-pc-windows-msvc" },
  }
  const arch = table[process.platform]
  return arch ? arch[process.arch] : undefined
}

function loadNativeCore() {
  if (nativeCore !== undefined) return nativeCore
  nativeCore = null
  nativeCorePath = null
  try {
    const here = dirname(fileURLToPath(import.meta.url))
    // The stored bundle and the repository checkout sit at different depths, so
    // look beside the bundle first and then in the checkout it was built from.
    const candidates = [
      join(here, 'sutra_node.node'),
      join(here, 'rust', 'sutra-node', 'sutra_node.node'),
      join(here, '..', 'rust', 'sutra-node', 'sutra_node.node'),
    ]
    const triple = nativeTriple()
    if (triple) {
      candidates.push(
        join(here, 'prebuilds', triple, 'sutra_node.node'),
        join(here, 'node_modules', '@goblin01', 'core', 'prebuilds', triple, 'sutra_node.node'),
        join(here, '..', 'node_modules', '@goblin01', 'core', 'prebuilds', triple, 'sutra_node.node'),
      )
    }
    for (const candidate of candidates) {
      if (existsSync(candidate)) {
        nativeCore = createRequire(import.meta.url)(candidate)
        nativeCorePath = candidate
        break
      }
    }
  } catch {
    nativeCore = null
    nativeCorePath = null
  }
  return nativeCore
}

// --- bounded native calls --------------------------------------------------
//
// `core.processResult` is a synchronous N-API call: running it on the host's
// thread would block the hook indefinitely if the binding stalled. One reusable
// worker thread loads the resolved binding path and answers requests by id;
// each request has a bounded deadline. On a timeout, worker error, missing
// worker_threads support or a malformed answer, all requests waiting on that
// worker resolve as `undefined` (decline) and the caller falls back to the
// bounded Python seam. The worker is created lazily, only after the native
// binding and its arity were checked, and is unref'd while idle so it never
// keeps the host process alive.
const NATIVE_WORKER_SOURCE = `
const { parentPort, workerData } = require("node:worker_threads");
let core = null;
try {
  core = require(workerData.bindingPath);
} catch {
  core = null;
}
parentPort.on("message", (message) => {
  const id = message && message.id;
  if (!core || typeof core.processResult !== "function") {
    try { parentPort.postMessage({ id, ok: false }); } catch {}
    return;
  }
  try {
    const reply = core.processResult(...message.args);
    try {
      parentPort.postMessage({ id, ok: true, reply });
    } catch {
      try { parentPort.postMessage({ id, ok: false }); } catch {}
    }
  } catch {
    try { parentPort.postMessage({ id, ok: false }); } catch {}
  }
});
`

let nativeWorker = null
let nativeWorkerBinding = null
let nextNativeRequest = 1
const nativePending = new Map()

function dropNativeWorker(worker, terminateWorker) {
  if (nativeWorker === worker) {
    nativeWorker = null
    nativeWorkerBinding = null
  }
  for (const [id, pending] of nativePending) {
    if (pending.worker !== worker) continue
    nativePending.delete(id)
    clearTimeout(pending.timer)
    pending.resolve(undefined)
  }
  if (terminateWorker && worker) {
    try {
      const done = worker.terminate()
      if (done && typeof done.catch === 'function') done.catch(() => {})
    } catch {
      // The worker is already gone or cannot be signalled; the next call
      // creates a fresh one.
    }
  }
}

function ensureNativeWorker(bindingPath) {
  if (nativeWorker && nativeWorkerBinding === bindingPath) return nativeWorker
  if (nativeWorker) dropNativeWorker(nativeWorker, true)
  let Worker
  try {
    ;({ Worker } = requireHere('node:worker_threads'))
  } catch {
    return null
  }
  if (typeof Worker !== 'function') return null
  try {
    const worker = new Worker(NATIVE_WORKER_SOURCE, {
      eval: true,
      workerData: { bindingPath },
    })
    nativeWorker = worker
    nativeWorkerBinding = bindingPath
    worker.on('message', (message) => {
      const id = message && message.id
      const pending = nativePending.get(id)
      if (!pending || pending.worker !== worker) return
      nativePending.delete(id)
      clearTimeout(pending.timer)
      if (message.ok) pending.resolve(message.reply)
      else pending.resolve(undefined)
    })
    worker.on('error', () => dropNativeWorker(worker, false))
    worker.on('exit', () => dropNativeWorker(worker, false))
    worker.unref()
    return worker
  } catch {
    return null
  }
}

function callNativeWorker(bindingPath, args, timeoutMs) {
  return new Promise((resolve) => {
    let worker
    try {
      worker = ensureNativeWorker(bindingPath)
    } catch {
      worker = null
    }
    if (!worker) {
      resolve(undefined)
      return
    }
    const id = nextNativeRequest++
    const limit = Number.isFinite(timeoutMs) && timeoutMs > 0
      ? timeoutMs
      : NATIVE_TIMEOUT_MS
    const timer = setTimeout(() => {
      if (!nativePending.delete(id)) return
      resolve(undefined)
      if (nativeWorker === worker) dropNativeWorker(worker, true)
    }, limit)
    nativePending.set(id, { worker, timer, resolve })
    try {
      worker.postMessage({ id, args })
    } catch {
      if (nativePending.delete(id)) {
        clearTimeout(timer)
        resolve(undefined)
      }
      if (nativeWorker === worker) dropNativeWorker(worker, true)
    }
  })
}

// Keep configuration scoped to this plugin instance. Concurrent first calls
// share the lookup, and a transient failure can be retried on the next call.
function nativeSettings(config) {
  let pending
  let attempts = 0
  return async () => {
    if (pending) return pending
    if (attempts >= 3) return null
    attempts += 1
    pending = seam(config, ['-m', 'sutra', 'config', '--json'], '')
    const resolved = await pending
    if (!resolved) pending = undefined
    return resolved
  }
}

/**
 * Run one result through the compiled core; null means "let Python answer".
 *
 * The arguments mirror `python -m sutra process-result` for a single text: the
 * store is where the marker's entry must land, and the id is derived from the
 * bytes so `sutra restore` finds it without being told anything else.
 */
async function nativeProcess(config, exec, text, session, limits) {
  const core = config.native ? loadNativeCore() : null
  if (!core || typeof core.processResult !== 'function' || typeof core.processResultArity !== 'function') return null
  if (Buffer.byteLength(text, 'utf8') > MAX_NATIVE_INPUT_BYTES) return null
  if (!limits || limits.enabled === false || limits.store_enabled !== true || !limits.store_dir) return null
  const storeKeyFile = typeof limits.store_key_file === 'string' && limits.store_key_file
    ? expandHome(limits.store_key_file)
    : join(config.home, 'store') + '.key'
  const numbers = ['max_bytes', 'head_bytes', 'tail_bytes', 'store_ttl_hours',
    'store_max_entry_bytes', 'store_max_bytes', 'store_max_entries', 'search_passes', 'search_budget_ms', 'json_items']
  if (!numbers.every(key => Number.isSafeInteger(limits[key]) && limits[key] >= 0)) return null
  // Session reads need the call index written by process-result. Commands
  // cannot be replayed and can use the native store directly.
  if (session && exec.arguments !== undefined && !['terminal', 'bash', 'pwsh'].includes(exec.name)) return null
  try {
    const arity = core.processResultArity()
    if (arity < 21) return null
    const args = [
      text,
      limits.max_bytes,
      limits.head_bytes,
      limits.tail_bytes,
      // The config command abbreviates home paths. Use the same absolute
      // location this instance passes to Python and the MCP recovery service.
      join(config.home, 'store'),
      limits.store_ttl_hours,
      exec.name ?? '',
      session,
      limits.mode,
      limits.policy_mode,
      limits.search_mode,
      limits.search_passes,
      limits.search_budget_ms,
      limits.search_overhead,
      limits.json_items,
      limits.reuse,
      limits.max_tokens,
    ]
    // Encrypted-store bindings take the quota and key file path as four
    // trailing arguments; an older binding is refused above.
    args.push(limits.store_max_entry_bytes, limits.store_max_bytes,
      limits.store_max_entries, storeKeyFile)
    const timeoutMs = Number.isFinite(Number(config.timeoutMs)) && Number(config.timeoutMs) > 0
      ? Math.min(NATIVE_TIMEOUT_MS, Number(config.timeoutMs))
      : NATIVE_TIMEOUT_MS
    const reply = await callNativeWorker(nativeCorePath, args, timeoutMs)
    // A changed reply is only a usable rewrite when it carries non-empty text;
    // an empty claim would erase the tool output, so treat it as a decline.
    return reply?.changed === true && typeof reply.text === 'string' && reply.text.length > 0
      ? reply
      : null
  } catch {
    return null
  }
}

/** Run one seam call; null means "nothing to do", never an error. */
function seam(config, args, stdin) {
  return new Promise((resolve) => {
    let child
    try {
      child = spawn(config.python, args, {
        env: seamEnvironment(config),
        stdio: ['pipe', 'pipe', 'ignore'],
      })
    } catch {
      resolve(null)
      return
    }
    const timer = setTimeout(() => {
      try {
        child.kill('SIGKILL')
      } catch {}
      resolve(null)
    }, config.timeoutMs)
    let out = ''
    child.stdout.setEncoding('utf8')
    child.stdout.on('data', (chunk) => {
      out += chunk
    })
    child.on('error', () => {
      clearTimeout(timer)
      resolve(null)
    })
    child.on('close', () => {
      clearTimeout(timer)
      try {
        resolve(JSON.parse(out))
      } catch {
        resolve(null)
      }
    })
    try {
      child.stdin.end(stdin)
    } catch {
      clearTimeout(timer)
      resolve(null)
    }
  })
}

/** Text blocks of a tool result's content, in order. */
function textBlocks(content) {
  if (!Array.isArray(content)) return []
  return content
    .map((block, index) => ({ block, index }))
    .filter(({ block }) => block && block.type === 'text' && typeof block.text === 'string')
}

export function apply(ctx, rawConfig) {
  const config = { ...DEFAULTS, ...(rawConfig ?? {}) }
  const configuredHome = typeof rawConfig?.home === 'string' ? rawConfig.home.trim() : ''
  config.home = resolve(configuredHome ? expandHome(configuredHome) : defaultHome())
  config.mode = configuredMode(rawConfig)
  // An operator can turn the compiled core on without editing the config, the
  // same way the Python switches work; an explicit config value still wins.
  if (rawConfig?.native === undefined) config.native = envFlag('SUTRA_NODE_NATIVE', false)

  const readSettings = nativeSettings(config)

  // A stable system prompt section whose text the Python seam resolves from
  // the same mode, policy and variant settings as every other host.
  if (seamEnabled(config)) {
    const systemPrompt = typeof ctx.get === 'function'
      ? ctx.get('systemPrompt')
      : ctx.systemPrompt
    if (systemPrompt && typeof systemPrompt.section === 'function') {
      let cachedPolicy
      try {
        systemPrompt.section({
          name: 'sutra:cost-policy',
          order: 995,
          text: () => {
            if (cachedPolicy === undefined) {
              const resolved = resolvePolicyText(config)
              if (resolved === null) return ''
              cachedPolicy = resolved
            }
            return cachedPolicy
          },
          interpolate: false,
        })
      } catch (error) {
        ctx.logger?.warn?.(`sutra: policy section not registered: ${String(error)}`)
      }
    }
  }

  ctx.on('tools/pre-execute', async (exec, next) => {
    // Ask the store first: a deny means the downstream chain never runs, so
    // computing its decision would be work spent on a call that cannot happen.
    try {
      const sessionId = sessionOf(exec)
      if (sessionId && exec.arguments !== undefined) {
        if (!seamEnabled(config)) return next()
        const reply = await seam(
          config,
          ['-m', 'sutra', 'pre-execute'],
          JSON.stringify({ session_id: sessionId, tool_name: exec.name, arguments: exec.arguments }),
        )
        if (reply !== null && reply.decision === 'deny' && typeof reply.id === 'string') {
          const reason = typeof reply.reason === 'string' && reply.reason
            ? reply.reason
            : `sutra: this exact ${exec.name} call already ran in this session; its result is stored as ${reply.id}. Restore it with sutra_restore ${reply.id} and continue.`
          return { kind: 'deny', reason }
        }
      }
    } catch {
      // An unreachable seam is not a reason to block a call; fall through.
    }
    return next()
  })

  ctx.on('tools/post-execute', async (exec, result, next) => {
    const decision = await next()
    try {
      if (decision.kind !== 'accept') return decision
      // A structured replacement cannot also carry a content replacement.
      if (Object.hasOwn(decision, 'value')) return decision
      const source = Array.isArray(result?.content) ? result.content : []
      const blocks = textBlocks(source)
      const big = blocks.filter(({ block }) => block.text.length >= config.minTextBytes)
      if (big.length === 0) return decision
      if (!seamEnabled(config)) return decision
      const sessionId = sessionOf(exec)
      // The compiled core answers the whole rewrite in one call. It is asked
      // only for a single text block: several blocks share one call identity
      // and the Python seam knows which of them may be recorded. The limits
      // come from the seam so both paths rewrite the same payloads the same
      // way; before that answer exists the seam keeps the stage.
      if (blocks.length === 1 && config.native && loadNativeCore()
          && Buffer.byteLength(big[0].block.text, 'utf8') <= MAX_NATIVE_INPUT_BYTES) {
        const limits = await readSettings()
        const native = limits ? await nativeProcess(config, exec, big[0].block.text, sessionId, limits) : null
        if (native !== null) {
          const content = source.slice()
          content[big[0].index] = { ...big[0].block, text: native.text }
          return { ...decision, content }
        }
      }
      const reply = await seam(
        config,
        ['-m', 'sutra', 'process-result'],
        JSON.stringify({
          tool_name: exec.name,
          session_id: sessionOf(exec),
          // The call identity always travels; the seam decides whether the
          // result it produced has a single entry worth recording.
          arguments: exec.arguments,
          texts: big.map(({ block }) => block.text),
        }),
      )
      if (reply === null || reply.changed !== true) return decision
      const content = source.slice()
      big.forEach(({ block, index }, position) => {
        const text = reply.texts?.[position]
        if (typeof text === 'string' && text !== block.text) {
          content[index] = { ...block, text }
        }
      })
      return { ...decision, content }
    } catch {
      return decision
    }
  })

  // Recovery: the marker quotes an id, so the harness needs the tool that
  // answers it. Registered for this bundle's lifetime, withdrawn on disposal.
  const mcp = typeof ctx.get === 'function' ? ctx.get('mcpManager') : ctx.mcpManager
  if (mcp !== undefined) {
    try {
      // MCP stdio has no per-call session id, so this operator process
      // is explicitly opted into unscoped recovery; the tool stage still
      // records the host session id on every entry it stores.
      mcp.register('sutra', {
        transport: 'stdio',
        command: config.python,
        args: ['-m', 'sutra.mcp'],
        env: { ...seamEnvironment(config), SUTRA_RESTORE_UNSCOPED: '1' },
        cwd: '',
        startupTimeoutMs: 20000,
      })
    } catch (error) {
      ctx.logger?.warn?.(`sutra: recovery server not registered: ${String(error)}`)
    }
  }

  // Report the wiring once, so a user can tell "installed" from "loaded".
  const probe = spawnSync(config.python, ['-m', 'sutra', 'doctor'], {
    env: { ...process.env, PYTHONPATH: config.pythonPath || '', SUTRA_HOST: hostName(), PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
    encoding: 'utf8',
    timeout: config.timeoutMs,
  })
  const ready = probe.status === 0
  ctx.logger?.info?.(`sutra: host bundle loaded (tool stage ${ready ? 'ready' : 'unproven'})`)
}
