import type { CompatibleNode, CompositeInfo, InterfaceChange, NodeDef, PortSpec, Report, TypeInfo, WorkflowDoc } from './types'

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const msg = typeof data.detail === 'string' ? data.detail
      : typeof data.detail?.message === 'string' ? data.detail.message : `${r.status} ${r.statusText}`
    const err = new Error(msg) as Error & { data?: any }
    err.data = data
    throw err
  }
  return data as T
}

export const api = {
  health: () => req<{ ok: boolean; version: string }>('GET', '/api/health'),
  nodes: () => req<NodeDef[]>('GET', '/api/nodes'),
  types: () => req<{ types: TypeInfo[]; compatibility: unknown[] }>('GET', '/api/types'),
  extensions: () => req<any>('GET', '/api/extensions'),
  planExtension: (src: { kind?: string; location: string; ref?: string; subdir?: string; editable?: boolean }) =>
    req<any>('POST', '/api/extensions/plan', src),
  discardPlan: (token: string) => req<any>('DELETE', `/api/extensions/plan/${token}`),
  installExtension: (token: string) => req<any>('POST', '/api/extensions/install', { token, approve: true }),
  installExtensionDeps: (id: string) =>
    req<any>('POST', `/api/extensions/${encodeURIComponent(id)}/install-deps`, { approve: true }),
  job: (id: string) => req<any>('GET', `/api/extensions/jobs/${id}`),
  extensionAction: (id: string, action: string, cascade = false) =>
    req<any>('POST', `/api/extensions/${encodeURIComponent(id)}/${action}${cascade ? '?cascade=true' : ''}`),
  retryExtensions: () => req<any>('POST', '/api/extensions/retry'),
  lock: () => req<any>('GET', '/api/extensions/lock'),
  removablePackages: () => req<any>('GET', '/api/packages/removable'),
  removePackages: (names: string[]) => req<any>('POST', '/api/packages/remove', { names, approve: true }),
  workflows: () => req<{ name: string; id?: string; title?: string; error?: string }[]>('GET', '/api/workflows'),
  workflow: (name: string) => req<{ workflow: WorkflowDoc; validation: Report }>('GET', `/api/workflows/${encodeURIComponent(name)}`),
  save: (name: string, wf: WorkflowDoc) => req<{ saved: string; validation: Report }>('PUT', `/api/workflows/${encodeURIComponent(name)}`, wf),
  validate: (wf: WorkflowDoc) => req<Report>('POST', '/api/validate', wf),
  checkConnection: (b: { source_type: string; source_port: string; target_type: string; target_port: string
    source_interface?: PortSpec[] | null; target_interface?: PortSpec[] | null }) =>
    req<{ ok: boolean; reason: string | null }>('POST', '/api/check-connection', b),
  compatibleNodes: (b: { type: string; port: string; side: 'out' | 'in'; interface?: PortSpec[] | null }) =>
    req<{ nodes: CompatibleNode[] }>('POST', '/api/compatible-nodes', b),
  editInterface: (wf: WorkflowDoc, node: string, iface: PortSpec[], onConflict = 'reject', container: string | null = null) =>
    req<InterfaceChange>('POST', '/api/interface', { workflow: wf, node, interface: iface, on_conflict: onConflict, container }),
  template: (type: string, iface: PortSpec[] | null) =>
    req<{ parameters: Record<string, unknown> | null }>('POST', `/api/nodes/${encodeURIComponent(type)}/template`, { interface: iface }),
  trustCheck: (wf: WorkflowDoc) => req<{ untrusted: { id: string; type: string; title?: string; parameters: Record<string, unknown> }[] }>('POST', '/api/trust/check', wf),
  trust: (wf: WorkflowDoc, nodes?: string[]) => req<{ trusted: string[] }>('POST', '/api/trust', { workflow: wf, nodes }),
  convert: (wf: WorkflowDoc, nodes: string[], name: string, container: string | null) =>
    req<{ workflow: WorkflowDoc; subgraph: string; node: string }>('POST', '/api/subgraphs/convert', { workflow: wf, nodes, name, container }),
  expand: (wf: WorkflowDoc, node: string, container: string | null) =>
    req<{ workflow: WorkflowDoc }>('POST', '/api/subgraphs/expand', { workflow: wf, node, container }),
  subgraphInterface: (wf: WorkflowDoc, subgraph: string, iface: PortSpec[], onConflict = 'reject') =>
    req<InterfaceChange>('POST', '/api/subgraphs/interface', { workflow: wf, subgraph, interface: iface, on_conflict: onConflict }),
  composites: () => req<CompositeInfo[]>('GET', '/api/composites'),
  saveComposite: (wf: WorkflowDoc, subgraph: string, id: string, version: string, overwrite = false) =>
    req<CompositeInfo>('POST', '/api/composites', { workflow: wf, subgraph, id, version, overwrite }),
  deleteComposite: (id: string, version: string) =>
    req<{ deleted: string }>('DELETE', `/api/composites/${encodeURIComponent(id)}/${encodeURIComponent(version)}`),
  instantiate: (wf: WorkflowDoc, id: string, version: string | null, container: string | null, position: [number, number]) =>
    req<{ workflow: WorkflowDoc; subgraph: string; node: string }>('POST', `/api/composites/${encodeURIComponent(id)}/instantiate`, { workflow: wf, version, container, position }),
  startRun: (wf: WorkflowDoc, options: Record<string, unknown>) => req<{ run_id: string; mode: string }>('POST', '/api/runs', { workflow: wf, options }),
  run: (id: string) => req<any>('GET', `/api/runs/${id}`),
  cancel: (id: string) => req<{ ok: boolean }>('POST', `/api/runs/${id}/cancel`),
  sendEvent: (id: string, node: string, port = '@exec', payload: unknown = null) =>
    req<{ ok: boolean }>('POST', `/api/runs/${id}/event`, { node, port, payload }),
  setParameter: (id: string, node: string, name: string, value: unknown) =>
    req<{ ok: boolean }>('POST', `/api/runs/${id}/parameter`, { node, name, value }),
  setAutoRun: (id: string, node: string, enabled: boolean) =>
    req<{ ok: boolean }>('POST', `/api/runs/${id}/auto_run`, { node, enabled }),
}

export const restartServer = () => req<{ ok: boolean }>('POST', '/api/restart')

/** Wait until the server has gone down and come back up, so the page can reload onto the new code. */
export async function waitForRestart(timeoutMs = 60000): Promise<boolean> {
  const end = Date.now() + timeoutMs
  let wentDown = false
  await new Promise((r) => setTimeout(r, 500))
  while (Date.now() < end) {
    try {
      const r = await fetch('/api/health', { cache: 'no-store' })
      if (r.ok && wentDown) return true
    } catch { wentDown = true }
    await new Promise((r) => setTimeout(r, 400))
  }
  return false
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
