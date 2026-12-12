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
import { existsSync } from 'node:fs'
import { createRequire } from 'node:module'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'dsh-sutra-host'

// Cordis reads `inject` as a service-name map: an object key would be taken as
// a service called "required". Only the tool service is a hard dependency, so
// the bundle starts as soon as it exists; anything else is read defensively.
export const inject = ['tools']

const DEFAULTS = {
  // Answer the rewrite with the compiled core instead of starting Python for
  // every result. Off by default: an operator turns it on after the binding is
  // built on that machine, and anything it cannot answer falls back to Python.
  native: false,
  python: 'python3',
  pythonPath: '',
  mode: 'balanced',
  home: join(homedir(), '.dsh', 'sutra'),
  timeoutMs: 4000,
  minTextBytes: 2048,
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

function loadNativeCore() {
  if (nativeCore !== undefined) return nativeCore
  nativeCore = null
  try {
    const here = dirname(fileURLToPath(import.meta.url))
    // The stored bundle and the repository checkout sit at different depths, so
    // look beside the bundle first and then in the checkout it was built from.
    const candidates = [
      join(here, 'sutra_node.node'),
      join(here, 'rust', 'sutra-node', 'sutra_node.node'),
      join(here, '..', 'rust', 'sutra-node', 'sutra_node.node'),
    ]
    for (const candidate of candidates) {
      if (existsSync(candidate)) {
        nativeCore = createRequire(import.meta.url)(candidate)
        break
      }
    }
  } catch {
    nativeCore = null
  }
  return nativeCore
}

// Keep configuration local to this plugin instance. Concurrent first calls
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
function nativeProcess(config, exec, text, session, limits) {
  const core = config.native ? loadNativeCore() : null
  if (!core || typeof core.processResult !== 'function' || typeof core.processResultArity !== 'function') return null
  if (!limits || limits.store_enabled !== true || !limits.store_dir) return null
  const numbers = ['max_bytes', 'head_bytes', 'tail_bytes', 'store_ttl_hours',
    'store_max_entry_bytes', 'store_max_bytes', 'search_passes', 'search_budget_ms', 'json_items']
  if (!numbers.every(key => Number.isSafeInteger(limits[key]) && limits[key] >= 0)) return null
  if (Buffer.byteLength(text) > Math.min(limits.store_max_entry_bytes, limits.store_max_bytes)) return null
  // Session reads need the call index written by process-result. Commands
  // cannot be replayed and can use the local native store directly.
  if (session && exec.arguments !== undefined && !['terminal', 'bash', 'pwsh'].includes(exec.name)) return null
  try {
    if (core.processResultArity() < 18) return null
    const reply = core.processResult(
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
    )
    return reply?.changed && typeof reply.text === 'string' ? reply : null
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
        env: {
          ...process.env,
          PYTHONPATH: config.pythonPath || process.env.PYTHONPATH || '',
          SUTRA_MODE: config.mode,
          SUTRA_STORE_DIR: join(config.home, 'store'),
          SUTRA_STATS_FILE: join(config.home, 'stats.jsonl'),
        },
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
  config.home = resolve(config.home)
  // An operator can turn the compiled core on without editing the config, the
  // same way the Python switches work; an explicit config value still wins.
  if (rawConfig?.native === undefined) config.native = envFlag('SUTRA_NODE_NATIVE', false)

  const readSettings = nativeSettings(config)

  ctx.on('tools/pre-execute', async (exec, next) => {
    // Ask the store first: a deny means the downstream chain never runs, so
    // computing its decision would be work spent on a call that cannot happen.
    try {
      const sessionId = sessionOf(exec)
      if (sessionId && exec.arguments !== undefined) {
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
      const sessionId = sessionOf(exec)
      // The compiled core answers the whole rewrite in one call. It is asked
      // only for a single text block: several blocks share one call identity
      // and the Python seam knows which of them may be recorded. The limits
      // come from the seam so both paths rewrite the same payloads the same
      // way; before that answer exists the seam keeps the stage.
      if (blocks.length === 1 && config.native && loadNativeCore()) {
        const limits = await readSettings()
        const native = limits ? nativeProcess(config, exec, big[0].block.text, sessionId, limits) : null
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
      mcp.register('sutra', {
        transport: 'stdio',
        command: config.python,
        args: ['-m', 'sutra.mcp'],
        env: {
          PYTHONPATH: config.pythonPath || '',
          SUTRA_MODE: config.mode,
          SUTRA_STORE_DIR: join(config.home, 'store'),
          SUTRA_STATS_FILE: join(config.home, 'stats.jsonl'),
        },
        cwd: '',
        startupTimeoutMs: 20000,
      })
    } catch (error) {
      ctx.logger?.warn?.(`sutra: recovery server not registered: ${String(error)}`)
    }
  }

  // Report the wiring once, so a user can tell "installed" from "loaded".
  const probe = spawnSync(config.python, ['-m', 'sutra', 'doctor'], {
    env: { ...process.env, PYTHONPATH: config.pythonPath || '' },
    encoding: 'utf8',
    timeout: config.timeoutMs,
  })
  const ready = probe.status === 0
  ctx.logger?.info?.(`sutra: host bundle loaded (tool stage ${ready ? 'ready' : 'unproven'})`)
}
