import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import type { Ref } from 'vue'
import type { Edge, Node } from '@vue-flow/core'
import { api } from '../api'
import type { ConnectionDoc, Issue, NodeInstance, Report, WorkflowDoc, WorkflowMeta } from '../types'
import { useCatalog } from './catalog'

export type FlowNode = Node<{ inst: NodeInstance }>
export type FlowEdge = Edge<{ conn: ConnectionDoc }>
type Meta = WorkflowMeta

function blankMeta(): Meta {
  return {
    format: 'quanta.workflow', schema_version: 1, id: 'untitled', name: 'Untitled', description: '',
    settings: {}, requirements: { extensions: {} },
  }
}

export const useWorkflow = defineStore('workflow', () => {
  const catalog = useCatalog()
  const fileName = ref<string>('')
  const meta = ref<Meta>(blankMeta())
  const nodes = ref([]) as Ref<FlowNode[]>
  const edges = ref([]) as Ref<FlowEdge[]>
  const selected = ref<string | null>(null)
  const report = ref<Report>({ ok: true, issues: [] })
  const validating = ref(false)
  const dirty = ref(false)
  let loading = false

  function edgeClass(source: string, sourcePort: string): string {
    const n = nodes.value.find((x) => x.id === source)
    if (!n) return ''
    const kind = catalog.portKind(n.data!.inst.type, sourcePort, 'out')
    if (kind === 'event') return sourcePort.startsWith('@') ? 'control' : 'event'
    return 'data'
  }

  function edgeStyle(source: string, sourcePort: string) {
    const n = nodes.value.find((x) => x.id === source)
    const t = n && catalog.portType(n.data!.inst.type, sourcePort, 'out')
    return t ? { stroke: catalog.color(t), strokeWidth: 2 } : undefined
  }

  function toFlowNode(inst: NodeInstance): FlowNode {
    return { id: inst.id, type: 'quanta', position: { ...(inst.position ?? { x: 0, y: 0 }) }, data: { inst } }
  }

  function toFlowEdge(c: ConnectionDoc): FlowEdge {
    const id = c.id || `${c.source.node}.${c.source.port}->${c.target.node}.${c.target.port}`
    return {
      id, source: c.source.node, target: c.target.node, sourceHandle: c.source.port, targetHandle: c.target.port,
      data: { conn: { ...c, id } }, class: edgeClass(c.source.node, c.source.port),
      style: edgeStyle(c.source.node, c.source.port),
    }
  }

  function load(doc: WorkflowDoc, name = '') {
    loading = true
    const { nodes: ns, connections, ...rest } = doc
    meta.value = { ...blankMeta(), ...rest }
    nodes.value = (ns ?? []).map(toFlowNode)
    edges.value = (connections ?? []).map(toFlowEdge)
    fileName.value = name
    selected.value = null
    report.value = { ok: true, issues: [] }
    queueMicrotask(() => { loading = false; dirty.value = false })
    validateSoon(0)
  }

  function newWorkflow() {
    load({ ...blankMeta(), nodes: [], connections: [] }, '')
  }

  /** The document as it will be saved or run. Unknown fields on nodes and connections are kept. */
  function toDoc(): WorkflowDoc {
    return {
      ...meta.value,
      nodes: nodes.value.map((n) => ({
        ...n.data!.inst,
        position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      })),
      connections: edges.value.map((e) => ({
        ...(e.data?.conn ?? {}),
        id: e.id,
        source: { node: e.source, port: e.sourceHandle ?? '' },
        target: { node: e.target, port: e.targetHandle ?? '' },
      })),
    } as WorkflowDoc
  }

  function uniqueId(base: string): string {
    const taken = new Set(nodes.value.map((n) => n.id))
    if (!taken.has(base)) return base
    let i = 2
    while (taken.has(`${base}${i}`)) i++
    return `${base}${i}`
  }

  function addNode(type: string, position: { x: number; y: number }): string {
    const def = catalog.byId.get(type)
    const base = type.split('.').pop() || 'node'
    const inst: NodeInstance = { id: uniqueId(base), type, version: def?.version, position, parameters: {} }
    nodes.value = [...nodes.value, toFlowNode(inst)]
    selected.value = inst.id
    return inst.id
  }

  function removeNode(id: string) {
    nodes.value = nodes.value.filter((n) => n.id !== id)
    edges.value = edges.value.filter((e) => e.source !== id && e.target !== id)
    if (selected.value === id) selected.value = null
  }

  function addConnection(c: ConnectionDoc) {
    const e = toFlowEdge(c)
    if (edges.value.some((x) => x.id === e.id)) return
    edges.value = [...edges.value, e]
  }

  function instance(id: string | null): NodeInstance | undefined {
    return id ? nodes.value.find((n) => n.id === id)?.data?.inst : undefined
  }

  function setParam(id: string, name: string, value: unknown) {
    const inst = instance(id)
    if (!inst) return
    inst.parameters = { ...inst.parameters, [name]: value }
  }

  function resetParam(id: string, name: string) {
    const inst = instance(id)
    if (!inst) return
    const { [name]: _drop, ...rest } = inst.parameters
    inst.parameters = rest
  }

  function setTiming(id: string, key: string, value: unknown) {
    const inst = instance(id)
    if (!inst) return
    const t = { ...(inst.timing ?? {}) }
    if (value === undefined || value === '' || value === null) delete t[key]
    else t[key] = value
    if (Object.keys(t).length) inst.timing = t
    else delete inst.timing
  }

  function connectedPorts(id: string): Set<string> {
    const s = new Set<string>()
    for (const e of edges.value) {
      if (e.source === id && e.sourceHandle) s.add(`out:${e.sourceHandle}`)
      if (e.target === id && e.targetHandle) s.add(`in:${e.targetHandle}`)
    }
    return s
  }

  // ----- validation (the backend is authoritative) -----
  let timer: ReturnType<typeof setTimeout> | undefined
  let seq = 0
  function validateSoon(delay = 350) {
    clearTimeout(timer)
    timer = setTimeout(validateNow, delay)
  }
  async function validateNow() {
    const mine = ++seq
    validating.value = true
    try {
      const r = await api.validate(toDoc())
      if (mine === seq) report.value = r
    } catch (e: any) {
      if (mine === seq) report.value = { ok: false, issues: [{ severity: 'error', code: 'validation_failed', message: e.message }] }
    } finally {
      if (mine === seq) validating.value = false
    }
  }

  const logical = computed(() => JSON.stringify({
    meta: meta.value,
    nodes: nodes.value.map((n) => n.data?.inst),
    edges: edges.value.map((e) => [e.id, e.source, e.sourceHandle, e.target, e.targetHandle]),
  }))
  watch(logical, () => { if (!loading) { dirty.value = true; validateSoon() } })
  watch(() => nodes.value.map((n) => `${n.id}:${Math.round(n.position.x)},${Math.round(n.position.y)}`).join('|'),
    () => { if (!loading) dirty.value = true })
  // edge colors depend on the catalog, which may load after the workflow
  watch(() => catalog.nodes, () => {
    edges.value = edges.value.map((e) => ({ ...e, class: edgeClass(e.source, e.sourceHandle ?? ''), style: edgeStyle(e.source, e.sourceHandle ?? '') }))
  })

  const issuesByNode = computed(() => {
    const m = new Map<string, Issue[]>()
    for (const i of report.value.issues) {
      if (!i.node) continue
      if (!m.has(i.node)) m.set(i.node, [])
      m.get(i.node)!.push(i)
    }
    return m
  })
  const badConnections = computed(() => new Set(report.value.issues.filter((i) => i.connection && i.severity === 'error').map((i) => i.connection!)))
  watch(badConnections, (bad) => {
    for (const e of edges.value) {
      const base = (typeof e.class === 'string' ? e.class : '').replace(/\binvalid\b/g, '').trim()
      const next = bad.has(e.id) ? `${base} invalid` : base
      if (next !== e.class) e.class = next
    }
  })

  async function save(name: string) {
    const r = await api.save(name, toDoc())
    fileName.value = name
    report.value = r.validation
    dirty.value = false
    return r
  }

  async function open(name: string) {
    const r = await api.workflow(name)
    load(r.workflow, name)
    report.value = r.validation
  }

  return {
    fileName, meta, nodes, edges, selected, report, validating, dirty, issuesByNode,
    load, newWorkflow, toDoc, addNode, removeNode, addConnection, instance, setParam, resetParam, setTiming,
    connectedPorts, validateNow, validateSoon, save, open,
  }
})
