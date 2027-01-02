<script setup lang="ts">
import { computed, markRaw, onMounted, onUnmounted, ref } from 'vue'
import { VueFlow, useVueFlow } from '@vue-flow/core'
import type { Connection, EdgeChange, NodeChange, NodeDragEvent, NodeMouseEvent } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import QuantaNode from './components/QuantaNode.vue'
import QuantaGroup from './components/QuantaGroup.vue'
import Palette from './components/Palette.vue'
import Inspector from './components/Inspector.vue'
import Toolbar from './components/Toolbar.vue'
import Extensions from './components/Extensions.vue'
import Dashboard from './components/Dashboard.vue'
import MenuBar from './components/MenuBar.vue'
import PaletteSettings from './components/PaletteSettings.vue'
import HelpDialog from './components/HelpDialog.vue'
import ConnectMenu from './components/ConnectMenu.vue'
import { usePalette } from './stores/palette'
import { allPaths, buildTree } from './editor/palette'
import { clipBounds, parseClip, pastePosition } from './editor/clipboard'
import type { Clip } from './editor/clipboard'
import type { Menu } from './editor/menu'
import { INVALID, bezierPath, dropTarget, nearestWithin, opensMenu, placeNode, planRewire, rewireEdge } from './editor/connect'
import type { Point, PortRef, RewireDrop, Side } from './editor/connect'
import { useDashboard } from './stores/dashboard'
import { api, restartServer, waitForRestart } from './api'
import { useCatalog } from './stores/catalog'
import { GROUP_PREFIX, useWorkflow } from './stores/workflow'
import { SUBGRAPH } from './stores/catalog'
import type { CompatibleNode, CompositeInfo } from './types'
import { useRuntime } from './stores/runtime'

const catalog = useCatalog()
const workflow = useWorkflow()
const runtime = useRuntime()
const {
  screenToFlowCoordinate, fitView, setCenter, findNode, getNodes, getEdges, getSelectedNodes, getSelectedEdges,
  addSelectedNodes, removeSelectedNodes, removeSelectedEdges, zoomIn, zoomOut, findEdge, nodesConnectable, connectionRadius,
} = useVueFlow()
const paletteState = usePalette()
const toolbar = ref<InstanceType<typeof Toolbar> | null>(null)
const help = ref<'shortcuts' | 'about' | null>(null)
const nodeTypes = { quanta: markRaw(QuantaNode), qgroup: markRaw(QuantaGroup) } as any
const toast = ref<string | null>(null)
const canvas = ref<HTMLElement | null>(null)
const showLog = ref(false)
const showExtensions = ref(false)
const palette = ref<InstanceType<typeof Palette> | null>(null)
const dash = useDashboard()
/** Editor or dashboard. Both stay mounted (v-show), so switching never touches the run. */
const view = ref<'editor' | 'dashboard'>(localStorage.getItem('quanta.view') === 'dashboard' ? 'dashboard' : 'editor')
function setView(v: 'editor' | 'dashboard') {
  if (v === 'dashboard' && workflow.path.length) workflow.exitTo(0)
  view.value = v
  localStorage.setItem('quanta.view', v)
}
function editNode(node: string) {
  setView('editor')
  if (!node.includes('/')) setTimeout(() => focusNode(node), 50)
}
let toastTimer: ReturnType<typeof setTimeout> | undefined

function flash(msg: string) {
  toast.value = msg
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (toast.value = null), 4000)
}

async function restartApp() {
  const msg = workflow.dirty
    ? 'Restart QUANTA? You have unsaved changes, and any running workflow will stop.'
    : 'Restart QUANTA? Any running workflow will stop.'
  if (!window.confirm(msg)) return
  try {
    await restartServer()
  } catch (e) {
    flash(e instanceof Error ? e.message : String(e))
    return
  }
  flash('Restarting QUANTA...')
  if (await waitForRestart()) location.reload()
  else flash('The server did not come back within a minute. Check the terminal.')
}

onMounted(async () => {
  runtime.start()
  await catalog.load()
  const last = localStorage.getItem('quanta.lastWorkflow')
  if (last) {
    try { await workflow.open(last); setTimeout(() => fitView({ padding: 0.2 }), 50); return } catch { /* fall through */ }
  }
  workflow.newWorkflow()
})

/** Fast client-side check while dragging. The backend makes the final decision in onConnect. */
function isValidConnection(c: Connection): boolean {
  if (!c.sourceHandle || !c.targetHandle || c.source === c.target) return false
  const sk = workflow.portKind(c.source, c.sourceHandle, 'out')
  const tk = workflow.portKind(c.target, c.targetHandle, 'in')
  return sk !== null && sk === tk
}

async function onConnect(c: Connection) {
  connectedInDrag = true
  if (!c.sourceHandle || !c.targetHandle) return
  const s = workflow.instance(c.source), t = workflow.instance(c.target)
  if (!s || !t) return
  try {
    const r = await api.checkConnection({ source_type: s.type, source_port: c.sourceHandle, target_type: t.type, target_port: c.targetHandle,
      source_interface: workflow.interfaceFor(s), target_interface: workflow.interfaceFor(t) })
    if (!r.ok) { flash(r.reason ?? 'These ports cannot be connected.'); return }
  } catch (e: any) { flash(e.message); return }
  workflow.connect({ node: c.source, port: c.sourceHandle }, { node: c.target, port: c.targetHandle })
}

// ----- a port dragged to empty canvas opens a menu of compatible nodes -----
type DragFrom = PortRef & { side: Side }
const connectMenu = ref<{ x: number; y: number; at: Point; from: DragFrom; nodes: CompatibleNode[] | null; error: string | null } | null>(null)
let dragFrom: DragFrom | null = null
let connectedInDrag = false
let menuSeq = 0

function eventPoint(e: MouseEvent | TouchEvent): Point {
  const t = 'changedTouches' in e ? e.changedTouches[0] : undefined
  return t ? { x: t.clientX, y: t.clientY } : { x: (e as MouseEvent).clientX, y: (e as MouseEvent).clientY }
}
function onConnectStart(p: { nodeId?: string; handleId: string | null; handleType?: 'source' | 'target' }) {
  connectedInDrag = false
  dragFrom = p.nodeId && p.handleId && p.handleType ? { node: p.nodeId, port: p.handleId, side: p.handleType === 'source' ? 'out' : 'in' } : null
}
function onConnectEnd(e?: MouseEvent | TouchEvent) {
  const from = dragFrom
  dragFrom = null
  if (!from || !e || !nodesConnectable.value) return
  const p = eventPoint(e)
  if (opensMenu(dropTarget(document.elementFromPoint(p.x, p.y)), connectedInDrag)) void openConnectMenu(from, p)
}
async function openConnectMenu(from: DragFrom, p: Point) {
  const inst = workflow.instance(from.node)
  if (!inst) return
  const mine = ++menuSeq
  connectMenu.value = { x: p.x, y: p.y, at: screenToFlowCoordinate(p), from, nodes: null, error: null }
  try {
    const r = await api.compatibleNodes({ type: inst.type, port: from.port, side: from.side, interface: workflow.interfaceFor(inst) })
    if (mine === menuSeq && connectMenu.value) connectMenu.value.nodes = r.nodes
  } catch (e: any) {
    if (mine === menuSeq && connectMenu.value) connectMenu.value.error = e.message
  }
}
function closeConnectMenu() { menuSeq++; connectMenu.value = null }

/** The node is created only after the backend accepts the connection. */
async function createFromMenu(type: string, port: string) {
  const m = connectMenu.value
  closeConnectMenu()
  const inst = m && workflow.instance(m.from.node)
  if (!m || !inst) return
  const fixed = { type: inst.type, port: m.from.port, iface: workflow.interfaceFor(inst) }
  const made = { type, port, iface: null }
  const [s, t] = m.from.side === 'out' ? [fixed, made] : [made, fixed]
  try {
    const r = await api.checkConnection({ source_type: s.type, source_port: s.port, target_type: t.type, target_port: t.port,
      source_interface: s.iface, target_interface: t.iface })
    if (!r.ok) { flash(r.reason ?? INVALID); return }
  } catch (e: any) { flash(e.message); return }
  if (!workflow.instance(m.from.node)) return
  workflow.createConnectedNode(type, placeNode(m.from.side, m.at), { node: m.from.node, port: m.from.port }, m.from.side, port)
}

// ----- dragging from an occupied data input moves that connection's target end -----
const rewiring = ref<{ edge: string; source: PortRef; target: PortRef; from: Point; to: Point; color: string } | null>(null)
/** Hidden while it is being dragged or checked; shown again unless it is rewired or disconnected. */
let pendingEdge: string | null = null

function setEdgeHidden(id: string, hidden: boolean) {
  const e = findEdge(id)
  if (!e) return
  if (hidden) e.hidden = true
  else delete e.hidden
}
function restoreEdge(id: string) { setEdgeHidden(id, false); pendingEdge = null }
function handleEl(node: string, port: string, type: 'source' | 'target') {
  return canvas.value?.querySelector<HTMLElement>(`.vue-flow__handle.${type}[data-nodeid="${CSS.escape(node)}"][data-handleid="${CSS.escape(port)}"]`) ?? null
}
const centreOf = (r: DOMRect): Point => ({ x: r.left + r.width / 2, y: r.top + r.height / 2 })

function onCanvasMouseDown(e: MouseEvent) {
  if (e.button !== 0 || rewiring.value || pendingEdge || !nodesConnectable.value) return
  const h = (e.target as Element | null)?.closest?.<HTMLElement>('.vue-flow__handle.target')
  const node = h?.dataset.nodeid, port = h?.dataset.handleid
  if (!node || !port) return
  const edge = rewireEdge(workflow.edges, node, port, workflow.portKind(node, port, 'in'))
  if (!edge) return
  // keep Vue Flow from starting a second connection into this input
  e.preventDefault()
  e.stopPropagation()
  const source = { node: edge.source, port: edge.sourceHandle ?? '' }
  const src = handleEl(source.node, source.port, 'source')
  pendingEdge = edge.id
  setEdgeHidden(edge.id, true)
  rewiring.value = {
    edge: edge.id, source, target: { node, port }, to: { x: e.clientX, y: e.clientY },
    from: src ? centreOf(src.getBoundingClientRect()) : { x: e.clientX, y: e.clientY },
    color: catalog.color(workflow.portType(source.node, source.port, 'out')),
  }
  window.addEventListener('mousemove', onRewireMove)
  window.addEventListener('mouseup', onRewireUp)
  window.addEventListener('keydown', onRewireKey, true)
  window.addEventListener('blur', cancelRewire)
}
function endRewireDrag() {
  window.removeEventListener('mousemove', onRewireMove)
  window.removeEventListener('mouseup', onRewireUp)
  window.removeEventListener('keydown', onRewireKey, true)
  window.removeEventListener('blur', cancelRewire)
  rewiring.value = null
}
function onRewireMove(e: MouseEvent) { if (rewiring.value) rewiring.value.to = { x: e.clientX, y: e.clientY } }
function onRewireKey(e: KeyboardEvent) {
  if (e.key !== 'Escape') return
  e.preventDefault()
  e.stopImmediatePropagation()
  cancelRewire()
}
function cancelRewire() {
  const r = rewiring.value
  if (!r) return
  endRewireDrag()
  restoreEdge(r.edge)
}
function rewireDrop(source: PortRef, e: MouseEvent): RewireDrop {
  const at = { x: e.clientX, y: e.clientY }
  const el = document.elementFromPoint(at.x, at.y)
  const kind = dropTarget(el)
  let h = kind === 'handle' ? el!.closest<HTMLElement>('.vue-flow__handle') : null
  if (kind === 'empty' || kind === 'node') {
    const handles = [...(canvas.value?.querySelectorAll<HTMLElement>('.vue-flow__handle.target') ?? [])]
      .map((el) => ({ el, ...centreOf(el.getBoundingClientRect()) }))
    h = nearestWithin(handles, at, connectionRadius.value || 20)?.el ?? null
  }
  if (!h) return kind === 'handle' ? { kind: 'outside' } : { kind }
  const port = { node: h.dataset.nodeid ?? '', port: h.dataset.handleid ?? '' }
  const handle = h.classList.contains('target') ? 'target' : 'source'
  const valid = handle === 'target' && isValidConnection({ source: source.node, sourceHandle: source.port, target: port.node, targetHandle: port.port })
  return { kind: 'handle', handle, at: port, valid }
}
async function onRewireUp(e: MouseEvent) {
  const r = rewiring.value
  if (!r) return
  endRewireDrag()
  const plan = planRewire(r.target, rewireDrop(r.source, e))
  if (plan.action === 'restore') { restoreEdge(r.edge); if (plan.reason) flash(plan.reason); return }
  if (plan.action === 'disconnect') { pendingEdge = null; workflow.disconnect(r.edge); return }
  const s = workflow.instance(r.source.node), t = workflow.instance(plan.target.node)
  let reason: string | null = s && t ? null : INVALID
  if (s && t) {
    try {
      const c = await api.checkConnection({ source_type: s.type, source_port: r.source.port, target_type: t.type, target_port: plan.target.port,
        source_interface: workflow.interfaceFor(s), target_interface: workflow.interfaceFor(t) })
      if (!c.ok) reason = c.reason ?? INVALID
    } catch (err: any) { reason = err.message }
  }
  if (reason) { restoreEdge(r.edge); flash(reason); return }
  pendingEdge = null
  workflow.rewire(r.edge, plan.target)
}
onUnmounted(cancelRewire)

function onNodesChange(changes: NodeChange[]) {
  for (const ch of changes) if (ch.type === 'remove' && workflow.selected === ch.id) workflow.selected = null
}
function onEdgesChange(_: EdgeChange[]) { /* v-model already applied the change */ }

function addAt(type: string, pos?: { x: number; y: number }) {
  let p = pos
  if (!p) {
    const r = canvas.value?.getBoundingClientRect()
    p = r ? screenToFlowCoordinate({ x: r.left + r.width / 2 - 80, y: r.top + r.height / 2 - 40 }) : { x: 0, y: 0 }
    const jitter = (workflow.nodes.length % 5) * 24
    p = { x: p.x + jitter, y: p.y + jitter }
  }
  workflow.addNode(type, { x: Math.round(p.x), y: Math.round(p.y) })
}

function onDrop(e: DragEvent) {
  const pos = screenToFlowCoordinate({ x: e.clientX, y: e.clientY })
  const comp = e.dataTransfer?.getData('application/quanta-composite')
  if (comp) { addComposite(JSON.parse(comp), pos); return }
  const type = e.dataTransfer?.getData('application/quanta-node')
  if (!type) return
  addAt(type, pos)
}

function centre() {
  const r = canvas.value?.getBoundingClientRect()
  return r ? screenToFlowCoordinate({ x: r.left + r.width / 2 - 80, y: r.top + r.height / 2 - 40 }) : { x: 0, y: 0 }
}

async function addComposite(c: CompositeInfo, pos?: { x: number; y: number }) {
  const p = pos ?? centre()
  try {
    const r = await api.instantiate(workflow.toDoc(), c.id, c.version, workflow.container, [Math.round(p.x), Math.round(p.y)])
    workflow.applyDoc(r.workflow)
    workflow.selected = r.node
  } catch (e: any) { flash(e.message) }
}

// ----- context menu: subgraphs and groups -----
interface MenuItem { label: string; run: () => void | Promise<void>; disabled?: boolean }
const menu = ref<{ x: number; y: number; items: MenuItem[] } | null>(null)

function selectionIds(clicked?: string): string[] {
  const sel = getSelectedNodes.value.filter((n) => n.type === 'quanta').map((n) => n.id)
  if (clicked && !clicked.startsWith(GROUP_PREFIX) && !sel.includes(clicked)) return [clicked]
  return sel
}

function openMenu(ev: MouseEvent, clicked?: string) {
  ev.preventDefault()
  const ids = selectionIds(clicked)
  const items: MenuItem[] = []
  const one = ids.length === 1 ? workflow.instance(ids[0]) : undefined
  if (clicked?.startsWith(GROUP_PREFIX)) {
    items.push({ label: 'Ungroup', run: () => workflow.removeGroup(clicked) })
    items.push({ label: 'Select members', run: () => selectGroupMembers(clicked) })
  }
  if (one?.type === SUBGRAPH) {
    items.push({ label: 'Open subgraph', run: () => workflow.enter(one.id) })
    items.push({ label: 'Expand subgraph', run: () => expand(one.id) })
    items.push({ label: 'Save as composite...', run: () => saveComposite(one.subgraph ?? '') })
  }
  if (one && one.type !== SUBGRAPH && !workflow.isStructural(one)) {
    const key = workflow.flatId(one.id)
    for (const o of dash.offers(catalog.byId.get(one.type))) {
      items.push({ label: `Pin ${o.label} to dashboard`, disabled: dash.pinned(key, o.kind, o.parameter), run: () => { dash.pin(key, o.kind, o.parameter) } })
    }
  }
  if (ids.length) {
    items.push({ label: `Convert to Subgraph (${ids.length})`, run: () => convert(ids) })
    items.push({ label: `Group (${ids.length})`, run: () => groupNodes(ids) })
  }
  if (workflow.container && !ids.length && !clicked) {
    items.push({ label: 'Save this subgraph as composite...', run: () => saveComposite(workflow.container!) })
    items.push({ label: 'Back to parent', run: () => workflow.exitTo(workflow.path.length - 1) })
  }
  if (!items.length) return
  menu.value = { x: ev.clientX, y: ev.clientY, items }
}
function runItem(i: MenuItem) { menu.value = null; void i.run() }

function selectGroupMembers(flowId: string) {
  const g = workflow.group(flowId)
  if (!g) return
  removeSelectedNodes(getSelectedNodes.value)
  addSelectedNodes(g.nodes.map((id) => findNode(id)).filter((n) => !!n) as any)
}

async function convert(ids: string[]) {
  const name = prompt('Subgraph name', 'Subgraph')
  if (!name) return
  try {
    const r = await api.convert(workflow.toDoc(), ids, name, workflow.container)
    workflow.applyDoc(r.workflow)
    workflow.selected = r.node
    flash(`Converted ${ids.length} node(s) into '${name}'. Double-click it to open.`)
  } catch (e: any) { flash(e.message) }
}

async function expand(id: string) {
  try {
    const r = await api.expand(workflow.toDoc(), id, workflow.container)
    workflow.applyDoc(r.workflow)
  } catch (e: any) { flash(e.message) }
}

async function saveComposite(defId: string) {
  const d = workflow.meta.subgraphs?.[defId]
  if (!d) return
  const id = prompt('Composite id (letters, digits, dash, underscore)', d.source?.composite ?? defId.replace(/^sg_/, '').replace(/[@:].*$/, ''))
  if (!id) return
  const version = prompt('Version', d.version || '1.0.0')
  if (!version) return
  const doc = workflow.toDoc()
  try {
    await api.saveComposite(doc, defId, id, version)
  } catch (e: any) {
    if (!/exists/i.test(e.message) || !confirm(`${id}@${version} already exists. Overwrite it?`)) { flash(e.message); return }
    try { await api.saveComposite(doc, defId, id, version, true) } catch (e2: any) { flash(e2.message); return }
  }
  flash(`Saved composite ${id}@${version}. It is in the palette under Composites.`)
  palette.value?.refresh()
}

function groupNodes(ids: string[]) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  for (const id of ids) {
    const n = findNode(id)
    if (!n) continue
    x0 = Math.min(x0, n.position.x); y0 = Math.min(y0, n.position.y)
    x1 = Math.max(x1, n.position.x + (n.dimensions?.width || 160)); y1 = Math.max(y1, n.position.y + (n.dimensions?.height || 80))
  }
  if (!Number.isFinite(x0)) return
  const pad = 20
  const name = prompt('Group name', 'Group') ?? 'Group'
  workflow.addGroup(ids, { x: Math.round(x0 - pad), y: Math.round(y0 - pad - 20), width: Math.round(x1 - x0 + 2 * pad), height: Math.round(y1 - y0 + 2 * pad + 20) }, name)
}

// moving a group moves its members (unless they are being dragged already)
let dragStart: { groups: Map<string, { x: number; y: number }>; members: Map<string, Map<string, { x: number; y: number }>> } | null = null
function onDragStart(e: NodeDragEvent) {
  const dragged = new Set(e.nodes.map((n) => n.id))
  const groups = new Map<string, { x: number; y: number }>()
  const members = new Map<string, Map<string, { x: number; y: number }>>()
  for (const n of e.nodes) {
    const g = n.type === 'qgroup' ? workflow.group(n.id) : undefined
    if (!g) continue
    groups.set(n.id, { ...n.position })
    const m = new Map<string, { x: number; y: number }>()
    for (const id of g.nodes) {
      const f = findNode(id)
      if (f && !dragged.has(id)) m.set(id, { ...f.position })
    }
    members.set(n.id, m)
  }
  dragStart = groups.size ? { groups, members } : null
}
function onDrag(e: NodeDragEvent) {
  if (!dragStart) return
  for (const n of e.nodes) {
    const p0 = dragStart.groups.get(n.id)
    if (p0) workflow.moveMembers(dragStart.members.get(n.id)!, n.position.x - p0.x, n.position.y - p0.y)
  }
}
function onDragStop() { dragStart = null }
function onDoubleClick(e: NodeMouseEvent) { if (e.node.type === 'quanta') workflow.enter(e.node.id) }

function focusNode(id: string) {
  workflow.selected = id
  const n = findNode(id)
  if (n) setCenter(n.position.x + 80, n.position.y + 40, { zoom: 1.2, duration: 300 })
}

function onLoaded() {
  if (workflow.fileName) localStorage.setItem('quanta.lastWorkflow', workflow.fileName)
  setTimeout(() => fitView({ padding: 0.2 }), 50)
}

// ----- clipboard -----
/** Pastes since the last copy, so repeated pastes step away from the original; a cut pastes back in place first. */
const clip = ref<{ data: Clip; text: string; source: string; pastes: number } | null>(null)
const graphKey = () => `${workflow.fileName}|${workflow.meta.id}|${workflow.container ?? ''}`

function selectedParts() {
  const sel = getSelectedNodes.value
  return {
    nodes: sel.filter((n) => n.type === 'quanta').map((n) => n.id),
    groups: sel.filter((n) => n.type === 'qgroup').map((n) => n.id),
    edges: getSelectedEdges.value.map((e) => e.id),
  }
}
const hasSelection = computed(() => getSelectedNodes.value.length > 0 || getSelectedEdges.value.length > 0)

/** Copies the selection into the app clipboard; returns its text for the system clipboard. */
function copySelected(cut = false): string | null {
  const sel = selectedParts()
  const data = workflow.copy(sel.nodes, sel.groups)
  if (!data) return null
  const text = JSON.stringify(data)
  clip.value = { data, text, source: graphKey(), pastes: cut ? -1 : 0 }
  if (cut) workflow.removeItems(data.nodes.map((n) => n.id), sel.edges, data.groups.map((g) => GROUP_PREFIX + g.id))
  return text
}

function pasteClipboard(text?: string | null) {
  const other = parseClip(text)
  if (other && text !== clip.value?.text) clip.value = { data: other, text: text!, source: '', pastes: 0 }
  const c = clip.value
  if (!c) { flash('Nothing to paste. Select nodes and copy them first.'); return }
  c.pastes++
  const r = canvas.value?.getBoundingClientRect()
  const mid = r ? screenToFlowCoordinate({ x: r.left + r.width / 2, y: r.top + r.height / 2 }) : { x: 0, y: 0 }
  removeSelectedNodes(getSelectedNodes.value)
  removeSelectedEdges(getSelectedEdges.value)
  const ids = workflow.paste(c.data, pastePosition(clipBounds(c.data), c.pastes, c.source === graphKey(), mid))
  workflow.selected = ids.length === 1 ? ids[0] : null
}

function deleteSelected() {
  const sel = selectedParts()
  workflow.removeItems(sel.nodes, sel.edges, sel.groups)
}
// addSelectedNodes and addSelectedEdges each clear the other kind, so both are flagged directly
function selectAll() {
  for (const n of getNodes.value) n.selected = true
  for (const e of getEdges.value) e.selected = true
}

function writeSystemClipboard(text: string) {
  try { void navigator.clipboard?.writeText(text).catch(() => {}) } catch { /* no clipboard access */ }
}
async function readSystemClipboard(): Promise<string | null> {
  try { return (await navigator.clipboard?.readText()) ?? null } catch { return null }
}
function menuCopy(cut = false) { const t = copySelected(cut); if (t) writeSystemClipboard(t) }
async function menuPaste() { pasteClipboard(await readSystemClipboard()) }

const dialogOpen = () => showExtensions.value || paletteState.customizing || !!help.value
function editable(t: EventTarget | null) {
  const el = t as HTMLElement | null
  return !!el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName))
}
/** Canvas shortcuts apply outside text fields and dialogs, in the editor, and never over a text selection. */
function canvasShortcut(e: Event, needsNoText = false) {
  if (view.value !== 'editor' || dialogOpen() || editable(e.target)) return false
  return !needsNoText || !window.getSelection()?.toString()
}
function onCopy(e: ClipboardEvent, cut = false) {
  if (!canvasShortcut(e, true)) return
  const text = copySelected(cut)
  if (!text) return
  e.preventDefault()
  e.clipboardData?.setData('text/plain', text)
}
function onPaste(e: ClipboardEvent) {
  if (!canvasShortcut(e)) return
  const text = e.clipboardData?.getData('text/plain') ?? null
  if (!parseClip(text) && !clip.value) return
  e.preventDefault()
  pasteClipboard(text)
}
function onKeydown(e: KeyboardEvent) {
  if (!(e.ctrlKey || e.metaKey) || e.altKey) return
  const k = e.key.toLowerCase()
  if (k === 's' && !dialogOpen()) { e.preventDefault(); void toolbar.value?.save() }
  else if (k === 'a' && !e.shiftKey && canvasShortcut(e)) { e.preventDefault(); selectAll() }
}
const onCut = (e: ClipboardEvent) => onCopy(e, true)
onMounted(() => {
  document.addEventListener('copy', onCopy as EventListener)
  document.addEventListener('cut', onCut as EventListener)
  document.addEventListener('paste', onPaste as EventListener)
  window.addEventListener('keydown', onKeydown)
})
onUnmounted(() => {
  document.removeEventListener('copy', onCopy as EventListener)
  document.removeEventListener('cut', onCut as EventListener)
  document.removeEventListener('paste', onPaste as EventListener)
  window.removeEventListener('keydown', onKeydown)
})

// ----- menu bar -----
const mod = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl+'
const GUIDE = 'https://github.com/LongToeBoy/QUANTA/blob/main/docs/USER_GUIDE.md'
const menus = computed<Menu[]>(() => {
  const editor = view.value === 'editor'
  const files = toolbar.value?.files ?? []
  return [
    { label: 'File', items: [
      { label: 'New', run: () => toolbar.value?.newWf() },
      { label: 'Open', items: files.length
        ? files.map((f) => ({ label: f.error ? `${f.name} (broken)` : f.name, disabled: !!f.error, checked: f.name === workflow.fileName, run: () => toolbar.value?.open(f.name) }))
        : [{ label: 'No saved workflows', disabled: true }] },
      { separator: true },
      { label: workflow.dirty ? 'Save*' : 'Save', shortcut: `${mod}S`, run: () => toolbar.value?.save() },
      { label: 'Save as...', run: () => toolbar.value?.saveAs() },
      { separator: true },
      { label: 'Extensions...', run: () => { showExtensions.value = true } },
      { separator: true },
      { label: 'Restart QUANTA', run: restartApp },
    ] },
    { label: 'Edit', items: [
      { label: 'Cut', shortcut: `${mod}X`, disabled: !editor || !hasSelection.value, run: () => menuCopy(true) },
      { label: 'Copy', shortcut: `${mod}C`, disabled: !editor || !hasSelection.value, run: () => menuCopy() },
      { label: 'Paste', shortcut: `${mod}V`, disabled: !editor, run: menuPaste },
      { label: 'Delete', shortcut: 'Del', disabled: !editor || !hasSelection.value, run: deleteSelected },
      { separator: true },
      { label: 'Select all', shortcut: `${mod}A`, disabled: !editor, run: selectAll },
    ] },
    { label: 'View', items: [
      { label: 'Editor', checked: editor, run: () => setView('editor') },
      { label: 'Dashboard', checked: !editor, run: () => setView('dashboard') },
      { separator: true },
      { label: 'Fit view', disabled: !editor, run: () => { fitView({ padding: 0.2, duration: 200 }) } },
      { label: 'Zoom in', disabled: !editor, run: () => { zoomIn({ duration: 150 }) } },
      { label: 'Zoom out', disabled: !editor, run: () => { zoomOut({ duration: 150 }) } },
      { separator: true },
      { label: 'Log', checked: showLog.value, run: () => { showLog.value = !showLog.value } },
      { label: 'Node Palette', items: [
        { label: 'Customize...', run: () => { paletteState.customizing = true } },
        { label: 'Expand all categories', run: () => paletteState.setExpanded([...allPaths(buildTree(catalog.paletteNodes)), '__composites']) },
        { label: 'Collapse all categories', run: () => paletteState.setExpanded([]) },
        { separator: true },
        { label: 'Restore default palette visibility', run: () => paletteState.restoreDefaults() },
      ] },
    ] },
    { label: 'Help', items: [
      { label: 'User guide', run: () => { window.open(GUIDE, '_blank', 'noopener') } },
      { label: 'Keyboard shortcuts', run: () => { help.value = 'shortcuts' } },
      { separator: true },
      { label: 'About QUANTA', run: () => { help.value = 'about' } },
    ] },
  ]
})
function onMenuOpened(i: number) { if (menus.value[i]?.label === 'File') void toolbar.value?.refresh() }

const recentLogs = computed(() => runtime.logs.slice(-200).reverse())
const lastLog = computed(() => runtime.logs[runtime.logs.length - 1])
</script>

<template>
  <div class="app" :class="{ dashboard: view === 'dashboard' }">
    <header>
      <div class="menu-row"><strong class="brand">QUANTA</strong><MenuBar :menus="menus" @opened="onMenuOpened" /></div>
      <Toolbar ref="toolbar" :view="view" @view="setView" @loaded="onLoaded" @issues="workflow.selected = null" @extensions="showExtensions = true" />
    </header>
    <main v-if="view === 'dashboard'" class="dash-area"><Dashboard @edit="editNode" /></main>
    <aside v-show="view === 'editor'" class="side left"><Palette ref="palette" @add="addAt" @composite="addComposite" /></aside>
    <main v-show="view === 'editor'" ref="canvas" class="canvas" @dragover.prevent @drop.prevent="onDrop" @click="menu = null" @mousedown.capture="onCanvasMouseDown">
      <nav v-if="workflow.path.length" class="crumbs">
        <a @click="workflow.exitTo(0)">{{ workflow.meta.name || 'Workflow' }}</a>
        <template v-for="(c, i) in workflow.path" :key="i">
          <span class="muted">/</span>
          <a v-if="i < workflow.path.length - 1" @click="workflow.exitTo(i + 1)">{{ c.title }}</a>
          <strong v-else>{{ c.title }}</strong>
        </template>
        <span class="muted hint">editing subgraph definition '{{ workflow.container }}'</span>
      </nav>
      <VueFlow
        v-model:nodes="workflow.nodes"
        v-model:edges="workflow.edges"
        :node-types="nodeTypes"
        :is-valid-connection="isValidConnection"
        :delete-key-code="['Delete', 'Backspace']"
        :default-edge-options="{ type: 'default' }"
        :snap-to-grid="true"
        :selection-key-code="['Control', 'Meta']"
        :multi-selection-key-code="['Control', 'Meta']"
        :snap-grid="[10, 10]"
        :min-zoom="0.1"
        @connect="onConnect"
        @connect-start="onConnectStart"
        @connect-end="onConnectEnd"
        @nodes-change="onNodesChange"
        @edges-change="onEdgesChange"
        @node-click="({ node }) => (workflow.selected = node.id)"
        @pane-click="workflow.selected = null; menu = null"
        @node-double-click="onDoubleClick"
        @node-drag-start="onDragStart"
        @node-drag="onDrag"
        @node-drag-stop="onDragStop"
        @node-context-menu="({ event, node }) => openMenu(event as MouseEvent, node.id)"
        @selection-context-menu="({ event }) => openMenu(event as MouseEvent)"
        @pane-context-menu="(event) => openMenu(event as MouseEvent)"
      >
        <Background pattern-color="#2b2f39" :gap="20" />
        <Controls />
        <MiniMap pannable zoomable :node-color="() => '#3a3f4b'" mask-color="#15171ccc" />
      </VueFlow>
      <div v-if="toast" class="toast" @click="toast = null">{{ toast }}</div>
      <div v-if="menu" class="ctx" :style="{ left: `${menu.x}px`, top: `${menu.y}px` }" @click.stop>
        <button v-for="(i, k) in menu.items" :key="k" :disabled="i.disabled" @click="runItem(i)">{{ i.label }}</button>
      </div>
      <ConnectMenu v-if="connectMenu" :x="connectMenu.x" :y="connectMenu.y" :nodes="connectMenu.nodes" :error="connectMenu.error"
        @select="createFromMenu" @close="closeConnectMenu" />
      <svg v-if="rewiring" class="rewire"><path :d="bezierPath(rewiring.from, rewiring.to)" :stroke="rewiring.color" /></svg>
      <div v-if="!workflow.nodes.length && !workflow.path.length" class="empty muted">Drag a node from the left, or double-click one, to start.</div>
    </main>
    <aside v-show="view === 'editor'" class="side right"><Inspector @focus="focusNode" /></aside>
    <footer class="log" :class="{ open: showLog }">
      <div class="log-bar" @click="showLog = !showLog">
        <span>{{ showLog ? 'Hide log' : 'Log' }} ({{ runtime.logs.length }})</span>
        <span v-if="!showLog && lastLog" class="muted mono last" :class="lastLog.level">{{ lastLog.node ? `${lastLog.node}: ` : '' }}{{ lastLog.message }}</span>
      </div>
      <div v-if="showLog" class="log-body mono">
        <div v-for="(l, i) in recentLogs" :key="i" :class="l.level">
          <span class="muted">{{ new Date(l.time).toLocaleTimeString() }}</span>
          <span v-if="l.node" class="node"> {{ l.node }}</span> {{ l.message }}
        </div>
      </div>
    </footer>
    <Extensions v-if="showExtensions" @close="showExtensions = false" />
    <PaletteSettings v-if="paletteState.customizing" @close="paletteState.customizing = false" />
    <HelpDialog v-if="help" :kind="help" :mod="mod" @close="help = null" />
  </div>
</template>

<style scoped>
.menu-row { display: flex; align-items: center; gap: 4px; padding: 2px 10px; background: var(--panel); border-bottom: 1px solid var(--border); }
.brand { letter-spacing: .12em; margin-right: 8px; font-size: 12px; }
.dash-area { grid-column: 1 / 4; min-height: 0; min-width: 0; overflow: hidden; background: var(--bg); }
.crumbs { position: absolute; top: 8px; left: 8px; z-index: 5; display: flex; gap: 6px; align-items: center;
  background: var(--panel); border: 1px solid var(--border); border-radius: 6px; padding: 4px 10px; }
.crumbs a { color: var(--accent); cursor: pointer; }
.crumbs .hint { margin-left: 8px; font-size: 11px; }
.ctx { position: fixed; z-index: 50; display: flex; flex-direction: column; min-width: 200px; background: var(--panel);
  border: 1px solid var(--border); border-radius: 6px; padding: 4px; box-shadow: 0 4px 14px #0008; }
.ctx button { text-align: left; border: none; background: transparent; padding: 5px 10px; }
.ctx button:hover { background: var(--panel-2); }
.rewire { position: fixed; inset: 0; width: 100vw; height: 100vh; z-index: 40; pointer-events: none; }
.rewire path { fill: none; stroke-width: 2; stroke-dasharray: 5 4; }
.empty { position: absolute; top: 45%; width: 100%; text-align: center; pointer-events: none; }
.log { background: var(--panel); border-top: 1px solid var(--border); }
.log-bar { display: flex; gap: 12px; padding: 4px 10px; cursor: pointer; user-select: none; }
.last { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.log-body { height: 160px; overflow: auto; padding: 2px 10px 6px; }
.log-body .error, .last.error { color: var(--error); }
.log-body .warning, .last.warning { color: var(--warn); }
.node { color: var(--accent); }
</style>
