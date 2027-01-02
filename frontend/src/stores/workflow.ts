import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import type { Ref } from 'vue'
import type { Edge, Node } from '@vue-flow/core'
import { api } from '../api'
import type {
  Category, ConnectionDoc, GroupDoc, Issue, NodeInstance, PortDef, PortKind, PortSpec, Report, SubgraphDef,
  WorkflowDoc, WorkflowMeta,
} from '../types'
import { CONTROL_IN, CONTROL_OUT, GROUP_INPUT, GROUP_OUTPUT, SUBGRAPH, useCatalog } from './catalog'
import { copySelection, pasteClip } from '../editor/clipboard'
import type { Clip } from '../editor/clipboard'
import { connectionFor, rewired, withConnection, withoutEdge } from '../editor/connect'
import type { PortRef, Side } from '../editor/connect'

export type FlowNode = Node<{ inst?: NodeInstance; group?: GroupDoc }>
export type FlowEdge = Edge<{ conn: ConnectionDoc }>
export type Ports = Record<Category, PortDef[]>
type Meta = WorkflowMeta
/** One level of subgraph navigation: the definition shown and the instance it was entered through. */
export interface Crumb { def: string; inst: string; title: string }

export const GROUP_PREFIX = 'group:'
const GROUP_COLORS = ['#4f6d8f', '#6d8f4f', '#8f6d4f', '#7b4f8f', '#4f8f86', '#8f4f5e']

function blankMeta(): Meta {
  return {
    format: 'quanta.workflow', schema_version: 1, id: 'untitled', name: 'Untitled', description: '',
    settings: {}, requirements: { extensions: {} },
  }
}

function specToDef(p: PortSpec): PortDef {
  return {
    name: p.name, display_name: p.display_name || p.name, description: p.description ?? '', optional: p.optional,
    type: p.kind === 'event' ? undefined : (p.type || 'core.any'),
  }
}

/** Every node is off by default: a node without the switch set is loaded as off; the editor always holds and saves a boolean. */
function withAutoRun(n: NodeInstance): NodeInstance {
  return typeof n.auto_run === 'boolean' ? n : { ...n, auto_run: false }
}

function emptyPorts(): Ports { return { inputs: [], outputs: [], event_inputs: [], event_outputs: [] } }

/** Interface ports of `iface` split by category, with directions swapped when `flip` (group nodes). */
function portsFromInterface(iface: PortSpec[], flip = false): Ports {
  const out = emptyPorts()
  for (const p of iface) {
    const dir = flip ? (p.direction === 'in' ? 'out' : 'in') : p.direction
    const cat = `${p.kind === 'event' ? 'event_' : ''}${dir === 'in' ? 'inputs' : 'outputs'}` as Category
    out[cat].push(specToDef(p))
  }
  return out
}

function withGroups(ui: Record<string, any> | undefined, groups: GroupDoc[]): Record<string, any> | undefined {
  const { groups: _old, ...rest } = ui ?? {}
  if (groups.length) return { ...rest, groups }
  return Object.keys(rest).length || ui ? rest : undefined
}

export const useWorkflow = defineStore('workflow', () => {
  const catalog = useCatalog()
  const fileName = ref<string>('')
  /** Everything but the open graph: settings, subgraph definitions, root ui. */
  const meta = ref<Meta>(blankMeta())
  /** The root graph while a subgraph is open (otherwise the canvas holds it). */
  const root = ref<{ nodes: NodeInstance[]; connections: ConnectionDoc[] }>({ nodes: [], connections: [] })
  const path = ref<Crumb[]>([])
  const nodes = ref([]) as Ref<FlowNode[]>
  const edges = ref([]) as Ref<FlowEdge[]>
  const selected = ref<string | null>(null)
  const report = ref<Report>({ ok: true, issues: [] })
  const validating = ref(false)
  const dirty = ref(false)
  let loading = false

  const container = computed(() => path.value.length ? path.value[path.value.length - 1].def : null)
  const containerDef = computed<SubgraphDef | undefined>(() => container.value ? meta.value.subgraphs?.[container.value] : undefined)
  /** Flattened-id prefix of the open graph, e.g. "outer/inner/" ("" at the root). */
  const prefix = computed(() => path.value.map((c) => `${c.inst}/`).join(''))
  const flowNodes = computed(() => nodes.value.filter((n) => n.type === 'quanta'))
  const groupNodes = computed(() => nodes.value.filter((n) => n.type === 'qgroup'))

  // ----- ports (interface aware) -----
  function portsOf(inst: NodeInstance): Ports {
    if (inst.type === SUBGRAPH) return portsFromInterface(meta.value.subgraphs?.[inst.subgraph ?? '']?.interface ?? [])
    if (inst.type === GROUP_INPUT || inst.type === GROUP_OUTPUT) {
      const want = inst.type === GROUP_INPUT ? 'in' : 'out'
      return portsFromInterface((containerDef.value?.interface ?? []).filter((p) => p.direction === want), true)
    }
    const def = catalog.byId.get(inst.type)
    if (!def) return emptyPorts()
    const out: Ports = { inputs: def.inputs, outputs: def.outputs, event_inputs: def.event_inputs, event_outputs: def.event_outputs }
    const dyn = def.dynamic_interface
    const iface = inst.interface ?? def.default_interface
    if (dyn && iface) {
      const mine = portsFromInterface(iface)
      for (const c of Object.keys(out) as Category[]) if (dyn[c]) out[c] = mine[c]
    }
    return out
  }
  function isStructural(inst?: NodeInstance) { return !!inst && [SUBGRAPH, GROUP_INPUT, GROUP_OUTPUT].includes(inst.type) }

  /** Interface records to send with a connection check (null for fixed nodes). */
  function interfaceFor(inst: NodeInstance): PortSpec[] | null {
    if (inst.type === SUBGRAPH) return meta.value.subgraphs?.[inst.subgraph ?? '']?.interface ?? []
    if (inst.type === GROUP_INPUT || inst.type === GROUP_OUTPUT) {
      const want = inst.type === GROUP_INPUT ? 'in' : 'out'
      return (containerDef.value?.interface ?? []).filter((p) => p.direction === want)
        .map((p) => ({ ...p, direction: want === 'in' ? 'out' : 'in' }))
    }
    return inst.interface ?? null
  }

  /** 'data' or 'event' (control ports are event ports), or null when the port does not exist. */
  function portKind(id: string, port: string, side: 'in' | 'out'): PortKind | null {
    const inst = instance(id)
    if (!inst) return null
    if ((side === 'in' ? CONTROL_IN : CONTROL_OUT).includes(port)) return isStructural(inst) ? null : 'event'
    const p = portsOf(inst)
    if ((side === 'in' ? p.inputs : p.outputs).some((x) => x.name === port)) return 'data'
    if ((side === 'in' ? p.event_inputs : p.event_outputs).some((x) => x.name === port)) return 'event'
    return null
  }
  function portType(id: string, port: string, side: 'in' | 'out'): string | undefined {
    const inst = instance(id)
    if (!inst) return undefined
    const p = portsOf(inst)
    return (side === 'in' ? p.inputs : p.outputs).find((x) => x.name === port)?.type
  }

  function edgeClass(source: string, sourcePort: string): string {
    const kind = portKind(source, sourcePort, 'out')
    if (kind === 'event') return sourcePort.startsWith('@') ? 'control' : 'event'
    return 'data'
  }
  function edgeStyle(source: string, sourcePort: string) {
    const t = portType(source, sourcePort, 'out')
    return t ? { stroke: catalog.color(t), strokeWidth: 2 } : undefined
  }
  function restyleEdges() {
    edges.value = edges.value.map((e) => ({ ...e, class: edgeClass(e.source, e.sourceHandle ?? ''), style: edgeStyle(e.source, e.sourceHandle ?? '') }))
  }

  function toFlowNode(inst: NodeInstance): FlowNode {
    return { id: inst.id, type: 'quanta', position: { ...(inst.position ?? { x: 0, y: 0 }) }, data: { inst } }
  }
  function toGroupNode(g: GroupDoc): FlowNode {
    return {
      id: GROUP_PREFIX + g.id, type: 'qgroup', position: { x: g.x ?? 0, y: g.y ?? 0 }, zIndex: -1,
      data: { group: { ...g, width: g.width || 300, height: g.height || 200 } },
      style: { width: `${g.width || 300}px`, height: `${g.height || 200}px` },
    }
  }
  function toFlowEdge(c: ConnectionDoc): FlowEdge {
    const id = c.id || `${c.source.node}.${c.source.port}->${c.target.node}.${c.target.port}`
    return {
      id, source: c.source.node, target: c.target.node, sourceHandle: c.source.port, targetHandle: c.target.port,
      data: { conn: { ...c, id } }, class: edgeClass(c.source.node, c.source.port),
      style: edgeStyle(c.source.node, c.source.port),
    }
  }

  /** The open graph as stored in the document. */
  function currentGraph() {
    const ids = new Set(flowNodes.value.map((n) => n.id))
    return {
      nodes: flowNodes.value.map((n) => ({
        ...n.data!.inst!,
        position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      })),
      connections: edges.value.map((e) => ({
        ...(e.data?.conn ?? {}),
        id: e.id,
        source: { node: e.source, port: e.sourceHandle ?? '' },
        target: { node: e.target, port: e.targetHandle ?? '' },
      })),
      groups: groupNodes.value.map((n) => ({
        ...n.data!.group!, x: Math.round(n.position.x), y: Math.round(n.position.y),
        nodes: n.data!.group!.nodes.filter((id) => ids.has(id)),
      })),
    }
  }

  /** The document as it will be saved or run. Unknown fields on nodes and connections are kept. */
  function toDoc(): WorkflowDoc {
    const cur = currentGraph()
    if (!container.value) {
      const ui = withGroups(meta.value.ui, cur.groups)
      const { ui: _u, ...rest } = meta.value
      return { ...rest, ...(ui ? { ui } : {}), nodes: cur.nodes, connections: cur.connections } as WorkflowDoc
    }
    const d = meta.value.subgraphs![container.value]
    const ui = withGroups(d.ui, cur.groups) ?? {}
    return {
      ...meta.value,
      subgraphs: { ...meta.value.subgraphs, [container.value]: { ...d, nodes: cur.nodes, connections: cur.connections, ui } },
      nodes: root.value.nodes, connections: root.value.connections,
    } as WorkflowDoc
  }

  function storeDoc(doc: WorkflowDoc) {
    const { nodes: ns, connections, ...rest } = doc
    const subgraphs = rest.subgraphs && Object.fromEntries(Object.entries(rest.subgraphs)
      .map(([k, d]) => [k, { ...d, nodes: (d.nodes ?? []).map(withAutoRun) }]))
    meta.value = { ...blankMeta(), ...rest, ...(subgraphs ? { subgraphs } : {}) }
    root.value = { nodes: (ns ?? []).map(withAutoRun), connections: connections ?? [] }
  }

  /** Put the graph at the end of `path` on the canvas. */
  function show() {
    const d = containerDef.value
    const g = d ? { nodes: d.nodes, connections: d.connections, ui: d.ui } : { ...root.value, ui: meta.value.ui }
    const groups: GroupDoc[] = Array.isArray(g.ui?.groups) ? g.ui!.groups : []
    nodes.value = [...groups.map(toGroupNode), ...(g.nodes ?? []).map(toFlowNode)]
    edges.value = (g.connections ?? []).map(toFlowEdge)
    selected.value = null
  }

  function quietly(fn: () => void) {
    loading = true
    const wasDirty = dirty.value
    fn()
    queueMicrotask(() => { loading = false; dirty.value = wasDirty })
  }

  function load(doc: WorkflowDoc, name = '') {
    loading = true
    storeDoc(doc)
    path.value = []
    show()
    fileName.value = name
    report.value = { ok: true, issues: [] }
    queueMicrotask(() => { loading = false; dirty.value = false })
    validateSoon(0)
  }

  /** Replace the document with one returned by the server (convert, expand, interface edits, instantiate). */
  function applyDoc(doc: WorkflowDoc) {
    storeDoc(doc)
    while (path.value.length && !containerDef.value) path.value = path.value.slice(0, -1)
    show()
    restyleEdges()
    dirty.value = true
    validateSoon(0)
  }

  function newWorkflow() {
    load({ ...blankMeta(), nodes: [], connections: [] }, '')
  }

  // ----- subgraph navigation -----
  function enter(id: string) {
    const inst = instance(id)
    const def = inst?.type === SUBGRAPH ? meta.value.subgraphs?.[inst.subgraph ?? ''] : undefined
    if (!inst || !def) return
    quietly(() => {
      storeDoc(toDoc())
      path.value = [...path.value, { def: inst.subgraph!, inst: inst.id, title: inst.title || def.name || inst.id }]
      show()
    })
  }
  function exitTo(level: number) {
    if (level >= path.value.length) return
    quietly(() => {
      storeDoc(toDoc())
      path.value = path.value.slice(0, level)
      show()
    })
  }

  /** The nodes of a definition, reading the canvas when it is the open one. */
  function defNodes(defId: string): NodeInstance[] {
    if (defId === container.value) return currentGraph().nodes
    return meta.value.subgraphs?.[defId]?.nodes ?? []
  }
  function updateDef(defId: string, patch: Partial<SubgraphDef>) {
    const d = meta.value.subgraphs?.[defId]
    if (!d) return
    meta.value = { ...meta.value, subgraphs: { ...meta.value.subgraphs, [defId]: { ...d, ...patch } } }
  }

  // ----- editing -----
  function uniqueId(base: string): string {
    const taken = new Set(nodes.value.map((n) => n.id))
    if (!taken.has(base)) return base
    let i = 2
    while (taken.has(`${base}${i}`)) i++
    return `${base}${i}`
  }

  function newInstance(type: string, position: { x: number; y: number }): NodeInstance {
    const base = type.split('.').pop() || 'node'
    return { id: uniqueId(base), type, version: catalog.byId.get(type)?.version, position, parameters: {}, auto_run: false }
  }

  function addNode(type: string, position: { x: number; y: number }): string {
    const inst = newInstance(type, position)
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

  // Compound edits below are one synchronous assignment each, so a future undo stack can record each as one step.
  const connId = () => `c_${Date.now().toString(36)}`
  const targetKind = (c: ConnectionDoc) => portKind(c.target.node, c.target.port, 'in')

  /** Adds a connection; it replaces the one a data input already has (event inputs fan in). */
  function connect(source: PortRef, target: PortRef) {
    const c: ConnectionDoc = { id: connId(), source, target }
    edges.value = withConnection(edges.value, toFlowEdge(c), targetKind(c))
  }

  /** Creates a node of `type` at `position` and connects its `port` to the dragged port `fixed` (an output when `side` is 'out'). */
  function createConnectedNode(type: string, position: { x: number; y: number }, fixed: PortRef, side: Side, port: string): string {
    const inst = newInstance(type, position)
    nodes.value = [...nodes.value, toFlowNode(inst)]
    const c: ConnectionDoc = { id: connId(), ...connectionFor(side, fixed, { node: inst.id, port }) }
    edges.value = withConnection(edges.value, toFlowEdge(c), targetKind(c))
    selected.value = inst.id
    return inst.id
  }

  /** Moves the target end of connection `id` to `target`, keeping its source. */
  function rewire(id: string, target: PortRef) {
    const old = edges.value.find((e) => e.id === id)
    if (!old) return
    const c: ConnectionDoc = { id: connId(), source: { node: old.source, port: old.sourceHandle ?? '' }, target }
    edges.value = rewired(edges.value, id, toFlowEdge(c), targetKind(c))
  }

  function disconnect(id: string) {
    edges.value = withoutEdge(edges.value, id)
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

  function setAutoRun(id: string, enabled: boolean) {
    const inst = instance(id)
    if (inst) inst.auto_run = enabled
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

  // ----- clipboard -----
  /** `groupFlowIds` are canvas ids of selected groups (with the group: prefix). */
  function copy(nodeIds: string[], groupFlowIds: string[] = []): Clip | null {
    const groupIds = groupFlowIds.map((id) => id.slice(GROUP_PREFIX.length))
    return copySelection(currentGraph(), nodeIds, groupIds, toDoc().subgraphs ?? {})
  }
  /** Adds the clip, selected, to the open graph with its top-left corner at `at`; returns the new node ids. */
  function paste(clip: Clip, at: { x: number; y: number }): string[] {
    const p = pasteClip({ ...clip, nodes: clip.nodes.map(withAutoRun) }, {
      nodeIds: flowNodes.value.map((n) => n.id), connectionIds: edges.value.map((e) => e.id),
      groupIds: groupNodes.value.map((n) => n.data!.group!.id), subgraphs: toDoc().subgraphs ?? {},
    }, at)
    if (Object.keys(p.subgraphs).length) meta.value = { ...meta.value, subgraphs: { ...meta.value.subgraphs, ...p.subgraphs } }
    const sel = <T>(x: T) => ({ ...x, selected: true })
    nodes.value = [...p.groups.map(toGroupNode), ...nodes.value, ...p.nodes.map((n) => sel(toFlowNode(n)))]
    edges.value = [...edges.value, ...p.connections.map((c) => sel(toFlowEdge(c)))]
    return p.nodes.map((n) => n.id)
  }
  function removeItems(nodeIds: string[], edgeIds: string[], groupFlowIds: string[] = []) {
    const drop = new Set([...nodeIds, ...groupFlowIds])
    const dropEdges = new Set(edgeIds)
    nodes.value = nodes.value.filter((n) => !drop.has(n.id))
    edges.value = edges.value.filter((e) => !dropEdges.has(e.id) && !drop.has(e.source) && !drop.has(e.target))
    if (selected.value && drop.has(selected.value)) selected.value = null
  }

  // ----- visual groups (ui.groups; no effect on execution) -----
  function group(id: string | null): GroupDoc | undefined {
    return id ? nodes.value.find((n) => n.id === id && n.type === 'qgroup')?.data?.group : undefined
  }
  function addGroup(members: string[], rect: { x: number; y: number; width: number; height: number }, name = 'Group'): string {
    const taken = new Set(groupNodes.value.map((n) => n.data!.group!.id))
    let i = taken.size + 1
    while (taken.has(`g${i}`)) i++
    const g: GroupDoc = { id: `g${i}`, name, color: GROUP_COLORS[(i - 1) % GROUP_COLORS.length], nodes: members, ...rect }
    nodes.value = [toGroupNode(g), ...nodes.value]
    selected.value = GROUP_PREFIX + g.id
    return g.id
  }
  function updateGroup(flowId: string, patch: Partial<GroupDoc>) {
    const n = nodes.value.find((x) => x.id === flowId)
    if (!n?.data?.group) return
    const g = { ...n.data.group, ...patch }
    n.data = { group: g }
    if (patch.width !== undefined || patch.height !== undefined) n.style = { width: `${g.width}px`, height: `${g.height}px` }
  }
  function removeGroup(flowId: string) {
    nodes.value = nodes.value.filter((n) => n.id !== flowId)
    if (selected.value === flowId) selected.value = null
  }
  /** Member positions for a group drag: the group moved by (dx, dy) since `start`. */
  function moveMembers(start: Map<string, { x: number; y: number }>, dx: number, dy: number) {
    for (const n of flowNodes.value) {
      const p = start.get(n.id)
      if (p) n.position = { x: p.x + dx, y: p.y + dy }
    }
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
    meta: meta.value, root: root.value,
    nodes: flowNodes.value.map((n) => n.data?.inst),
    groups: groupNodes.value.map((n) => n.data?.group),
    edges: edges.value.map((e) => [e.id, e.source, e.sourceHandle, e.target, e.targetHandle]),
  }))
  watch(logical, () => { if (!loading) { dirty.value = true; validateSoon() } })
  watch(() => nodes.value.map((n) => `${n.id}:${Math.round(n.position.x)},${Math.round(n.position.y)}`).join('|'),
    () => { if (!loading) dirty.value = true })
  // edge colors depend on the catalog, which may load after the workflow
  watch(() => catalog.nodes, restyleEdges)

  /** Issues for nodes of the open graph; issues deeper inside a subgraph land on its instance. */
  const issuesByNode = computed(() => {
    const m = new Map<string, Issue[]>()
    const pre = prefix.value
    for (const i of report.value.issues) {
      let key: string | undefined
      const full = i.path ?? i.node
      if (i.subgraph && !i.path) key = i.subgraph === container.value ? i.node ?? undefined : undefined
      else if (full && (!pre || full.startsWith(pre))) key = full.slice(pre.length).split('/')[0]
      if (!key) continue
      if (!m.has(key)) m.set(key, [])
      m.get(key)!.push(i)
    }
    return m
  })
  const badConnections = computed(() => new Set(container.value ? [] : report.value.issues
    .filter((i) => i.connection && i.severity === 'error' && !i.path && !i.subgraph).map((i) => i.connection!)))
  watch(badConnections, (bad) => {
    for (const e of edges.value) {
      const base = (typeof e.class === 'string' ? e.class : '').replace(/\binvalid\b/g, '').trim()
      const next = bad.has(e.id) ? `${base} invalid` : base
      if (next !== e.class) e.class = next
    }
  })

  /** Runtime key of a node of the open graph (runs see the flattened ids). */
  function flatId(id: string) { return prefix.value + id }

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
    fileName, meta, root, path, nodes, edges, selected, report, validating, dirty, issuesByNode,
    container, containerDef, prefix, flowNodes, groupNodes,
    load, applyDoc, newWorkflow, toDoc, addNode, removeNode, addConnection, connect, createConnectedNode, rewire, disconnect, instance, setParam, resetParam, setTiming, setAutoRun,
    connectedPorts, validateNow, validateSoon, save, open, enter, exitTo, defNodes, updateDef,
    portsOf, portKind, portType, interfaceFor, isStructural, flatId,
    group, addGroup, updateGroup, removeGroup, moveMembers, copy, paste, removeItems,
  }
})
