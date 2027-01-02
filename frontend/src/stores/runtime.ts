import { defineStore } from 'pinia'
import { reactive, ref } from 'vue'
import { api, connectEvents } from '../api'
import type { NodeStats, WorkflowDoc } from '../types'
import { useWorkflow } from './workflow'

export type RunStatus = 'idle' | 'starting' | 'running' | 'completed' | 'failed' | 'cancelled' | 'error'
export interface LogLine { time: number; node?: string; level: string; message: string }
const MAX_LOG = 500

export const useRuntime = defineStore('runtime', () => {
  const workflow = useWorkflow()
  const connected = ref(false)
  const runId = ref<string | null>(null)
  const status = ref<RunStatus>('idle')
  const mode = ref<string | null>(null)
  const reason = ref<string | null>(null)
  const activations = ref(0)
  const duration = ref<number | null>(null)
  const states = reactive<Record<string, { state: string; error?: string; reason?: string }>>({})
  const stats = reactive<Record<string, NodeStats>>({})
  const displays = reactive<Record<string, { kind: string; data: any }>>({})
  const progress = reactive<Record<string, { fraction: number | null; message?: string }>>({})
  /** Automatic-execution switches changed during the run (absent: as in the workflow the run started with). */
  const autoRun = reactive<Record<string, boolean>>({})
  const published = reactive<Record<string, { seq: number; time: number | null; tick: number | null; domain: string | null; at: number }>>({})
  const logs = ref<LogLine[]>([])
  let buffered: any[] = []
  let stop: (() => void) | null = null

  function log(level: string, message: string, node?: string) {
    logs.value.push({ time: Date.now(), level, message, node })
    if (logs.value.length > MAX_LOG) logs.value.splice(0, logs.value.length - MAX_LOG)
  }

  function reset() {
    if (status.value === 'running' || status.value === 'starting') return
    status.value = 'idle'
    runId.value = null
    for (const o of [states, stats, displays, progress, published, autoRun]) for (const k of Object.keys(o)) delete (o as any)[k]
    activations.value = 0
    duration.value = null
    reason.value = null
  }

  function apply(e: any) {
    switch (e.type) {
      case 'run_started':
        mode.value = e.mode
        status.value = 'running'
        log('info', `run started (${e.mode}${e.until ? `, until ${e.until}` : ''})`)
        break
      case 'node_state':
        states[e.node] = { state: e.state, error: e.error, reason: e.reason }
        if (stats[e.node]) stats[e.node].state = e.state
        if (e.state === 'failed') log('error', e.error ?? 'failed', e.node)
        break
      case 'node_stats':
        for (const [k, v] of Object.entries(e.stats as Record<string, NodeStats>)) stats[k] = v
        break
      case 'node_display':
        displays[e.node] = { kind: e.kind, data: e.data }
        break
      case 'node_progress':
        progress[e.node] = { fraction: e.fraction, message: e.message }
        break
      case 'node_publish':
        published[e.node] = { seq: e.seq, time: e.time, tick: e.tick, domain: e.domain, at: Date.now() }
        break
      case 'node_auto':
        autoRun[e.node] = !!e.auto_run
        break
      case 'node_log':
        log(e.level ?? 'info', e.message, e.node)
        break
      case 'run_finished':
        status.value = e.status
        reason.value = e.reason ?? null
        activations.value = e.activations ?? 0
        duration.value = e.duration ?? null
        log(e.status === 'completed' ? 'info' : 'warning',
          `run ${e.status}${e.reason ? `: ${e.reason}` : ''} (${e.activations} activations, ${(e.duration ?? 0).toFixed(2)} s)`)
        break
    }
  }

  const extensionListeners = new Set<(e: any) => void>()
  /** Subscribe to extension manager events (installation progress); returns the unsubscribe. */
  function onExtensionEvent(fn: (e: any) => void) {
    extensionListeners.add(fn)
    return () => extensionListeners.delete(fn)
  }

  function onEvent(e: any) {
    if (!e || e.type === 'hello') return
    if (e.type === 'extension_job') { extensionListeners.forEach((fn) => fn(e)); return }
    if (status.value === 'starting') { buffered.push(e); return }
    if (runId.value && e.run_id === runId.value) apply(e)
  }

  function start() {
    if (!stop) stop = connectEvents(onEvent, (c) => { connected.value = c })
  }

  /** Start a run. Returns the server's error body when the run was refused (e.g. `untrusted` code nodes). */
  async function run(doc: WorkflowDoc, options: Record<string, unknown>): Promise<any | null> {
    reset()
    if (active()) return null
    status.value = 'starting'
    buffered = []
    try {
      const r = await api.startRun(doc, options)
      runId.value = r.run_id
      mode.value = r.mode
      status.value = 'running'
      const mine = buffered.filter((e) => e.run_id === r.run_id)
      buffered = []
      mine.forEach(apply)
      return null
    } catch (e: any) {
      status.value = 'error'
      reason.value = e.message
      buffered = []
      if (e.data?.validation) workflow.report = e.data.validation
      log('error', `run not started: ${e.message}`)
      return e.data ?? { detail: e.message }
    }
  }

  const active = () => status.value === 'running' || status.value === 'starting'

  async function cancel() {
    if (runId.value && active()) await api.cancel(runId.value)
  }

  async function sendEvent(node: string, port: string, payload?: unknown) {
    if (!runId.value || !active()) return
    try { await api.sendEvent(runId.value, node, port, payload) } catch (e: any) { log('error', e.message, node) }
  }

  async function setParameter(node: string, name: string, value: unknown) {
    if (!runId.value || !active()) return
    try { await api.setParameter(runId.value, node, name, value) } catch (e: any) { log('error', e.message, node) }
  }

  async function setAutoRun(node: string, enabled: boolean) {
    if (!runId.value || !active()) return
    const before = autoRun[node]
    autoRun[node] = enabled
    try { await api.setAutoRun(runId.value, node, enabled) } catch (e: any) {
      if (before === undefined) delete autoRun[node]
      else autoRun[node] = before
      log('error', e.message, node)
    }
  }

  return { onExtensionEvent,
    connected, runId, status, mode, reason, activations, duration, states, stats, displays, progress, published, autoRun, logs,
    start, run, cancel, sendEvent, setParameter, setAutoRun, active, log, reset,
  }
})
