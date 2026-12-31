import type { NodeDef, Report, TypeInfo, WorkflowDoc } from './types'

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const err = new Error(typeof data.detail === 'string' ? data.detail : `${r.status} ${r.statusText}`) as Error & { data?: any }
    err.data = data
    throw err
  }
  return data as T
}

export const api = {
  nodes: () => req<NodeDef[]>('GET', '/api/nodes'),
  types: () => req<{ types: TypeInfo[]; compatibility: unknown[] }>('GET', '/api/types'),
  extensions: () => req<any[]>('GET', '/api/extensions'),
  workflows: () => req<{ name: string; id?: string; title?: string; error?: string }[]>('GET', '/api/workflows'),
  workflow: (name: string) => req<{ workflow: WorkflowDoc; validation: Report }>('GET', `/api/workflows/${encodeURIComponent(name)}`),
  save: (name: string, wf: WorkflowDoc) => req<{ saved: string; validation: Report }>('PUT', `/api/workflows/${encodeURIComponent(name)}`, wf),
  validate: (wf: WorkflowDoc) => req<Report>('POST', '/api/validate', wf),
  checkConnection: (b: { source_type: string; source_port: string; target_type: string; target_port: string }) =>
    req<{ ok: boolean; reason: string | null }>('POST', '/api/check-connection', b),
  startRun: (wf: WorkflowDoc, options: Record<string, unknown>) => req<{ run_id: string; mode: string }>('POST', '/api/runs', { workflow: wf, options }),
  run: (id: string) => req<any>('GET', `/api/runs/${id}`),
  cancel: (id: string) => req<{ ok: boolean }>('POST', `/api/runs/${id}/cancel`),
  sendEvent: (id: string, node: string, port = '@exec', payload: unknown = null) =>
    req<{ ok: boolean }>('POST', `/api/runs/${id}/event`, { node, port, payload }),
  setParameter: (id: string, node: string, name: string, value: unknown) =>
    req<{ ok: boolean }>('POST', `/api/runs/${id}/parameter`, { node, name, value }),
}

export function connectEvents(onEvent: (e: any) => void, onStatus: (connected: boolean) => void): () => void {
  let ws: WebSocket | null = null
  let stopped = false
  let retry = 500
  const open = () => {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    ws = new WebSocket(`${proto}://${location.host}/api/ws`)
    ws.onopen = () => { retry = 500; onStatus(true) }
    ws.onmessage = (m) => { try { onEvent(JSON.parse(m.data)) } catch { /* ignore malformed */ } }
    ws.onclose = () => {
      onStatus(false)
      if (!stopped) setTimeout(open, (retry = Math.min(retry * 2, 8000)))
    }
  }
  open()
  return () => { stopped = true; ws?.close() }
}
