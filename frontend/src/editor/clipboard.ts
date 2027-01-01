import type { ConnectionDoc, GroupDoc, NodeInstance, SubgraphDef } from '../types'
import { GROUP_INPUT, GROUP_OUTPUT, SUBGRAPH } from '../stores/catalog'

export const CLIP_FORMAT = 'quanta.clipboard'
export const PASTE_STEP = 30
const NODE_W = 160, NODE_H = 80

export interface Clip {
  format: typeof CLIP_FORMAT; version: 1
  nodes: NodeInstance[]; connections: ConnectionDoc[]; groups: GroupDoc[]
  /** Definitions used by copied subgraph instances, nested ones included. */
  subgraphs: Record<string, SubgraphDef>
}
export interface Graph { nodes: NodeInstance[]; connections: ConnectionDoc[]; groups: GroupDoc[] }
export interface Target { nodeIds: Iterable<string>; connectionIds: Iterable<string>; groupIds: Iterable<string>; subgraphs: Record<string, SubgraphDef> }
export interface Pasted extends Graph {
  /** Definitions the target lacks, to be added to the workflow. */
  subgraphs: Record<string, SubgraphDef>
  ids: Record<string, string>
}
export interface Rect { x: number; y: number; width: number; height: number }
type Point = { x: number; y: number }

const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v))

/** `base` if free, else base with its trailing number replaced by the first free one (add, add2, add3). */
export function uniqueId(base: string, taken: Set<string>): string {
  if (!taken.has(base)) return base
  const stem = base.replace(/\d+$/, '') || base
  let i = 2
  while (taken.has(`${stem}${i}`)) i++
  return `${stem}${i}`
}

/** For ids that can end in a version or a port name (name@1.0.0, a.out->b.in2): appends _2, _3. */
function withSuffix(base: string, taken: Set<string>): string {
  if (!taken.has(base)) return base
  let i = 2
  while (taken.has(`${base}_${i}`)) i++
  return `${base}_${i}`
}

function stable(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(stable).join(',')}]`
  if (v && typeof v === 'object') {
    return `{${Object.keys(v).sort().filter((k) => (v as any)[k] !== undefined)
      .map((k) => `${JSON.stringify(k)}:${stable((v as any)[k])}`).join(',')}}`
  }
  return JSON.stringify(v ?? null)
}

const refs = (nodes: NodeInstance[] | undefined) =>
  (nodes ?? []).filter((n) => n.type === SUBGRAPH && n.subgraph).map((n) => n.subgraph!)

/**
 * The selected nodes, the connections with both ends among them, the groups whose members are all
 * copied, and the subgraph definitions they need. Selecting a group copies its members.
 * Group Input and Group Output belong to their subgraph and are never copied.
 */
export function copySelection(graph: Graph, nodeIds: Iterable<string>, groupIds: Iterable<string> = [],
  subgraphs: Record<string, SubgraphDef> = {}): Clip | null {
  const want = new Set(nodeIds)
  const selectedGroups = new Set(groupIds)
  for (const g of graph.groups) if (selectedGroups.has(g.id)) for (const id of g.nodes) want.add(id)
  const nodes = graph.nodes.filter((n) => want.has(n.id) && n.type !== GROUP_INPUT && n.type !== GROUP_OUTPUT)
  if (!nodes.length) return null
  const kept = new Set(nodes.map((n) => n.id))
  const existing = new Set(graph.nodes.map((n) => n.id))
  const connections = graph.connections.filter((c) => kept.has(c.source.node) && kept.has(c.target.node))
  const groups = graph.groups.filter((g) => {
    const members = g.nodes.filter((id) => existing.has(id))
    return members.length > 0 && members.every((id) => kept.has(id))
  }).map((g) => ({ ...g, nodes: g.nodes.filter((id) => kept.has(id)) }))
  const defs: Record<string, SubgraphDef> = {}
  const visit = (ids: string[]) => {
    for (const id of ids) {
      if (defs[id] || !subgraphs[id]) continue
      defs[id] = subgraphs[id]
      visit(refs(subgraphs[id].nodes))
    }
  }
  visit(refs(nodes))
  return clone({ format: CLIP_FORMAT, version: 1, nodes, connections, groups, subgraphs: defs })
}

export function parseClip(text: string | null | undefined): Clip | null {
  if (!text || !text.includes(CLIP_FORMAT)) return null
  try {
    const c = JSON.parse(text)
    if (c?.format !== CLIP_FORMAT || !Array.isArray(c.nodes) || !c.nodes.length || !Array.isArray(c.connections)) return null
    return { format: CLIP_FORMAT, version: 1, nodes: c.nodes, connections: c.connections,
      groups: Array.isArray(c.groups) ? c.groups : [], subgraphs: c.subgraphs && typeof c.subgraphs === 'object' ? c.subgraphs : {} }
  } catch { return null }
}

export function clipBounds(clip: Clip): Rect {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  for (const n of clip.nodes) {
    const p = n.position ?? { x: 0, y: 0 }
    x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x + NODE_W); y1 = Math.max(y1, p.y + NODE_H)
  }
  for (const g of clip.groups) {
    x0 = Math.min(x0, g.x); y0 = Math.min(y0, g.y); x1 = Math.max(x1, g.x + g.width); y1 = Math.max(y1, g.y + g.height)
  }
  return { x: x0, y: y0, width: x1 - x0, height: y1 - y0 }
}

/**
 * Top-left corner for the `count`-th paste (1 = first, 0 = in place). Into the graph it was copied
 * from, each paste moves one step further from the original; elsewhere the first paste is centred
 * on `centre`.
 */
export function pastePosition(bounds: Rect, count: number, sameGraph: boolean, centre: Point): Point {
  const snap = (v: number) => Math.round(v / 10) * 10
  if (sameGraph) return { x: snap(bounds.x + PASTE_STEP * count), y: snap(bounds.y + PASTE_STEP * count) }
  const step = PASTE_STEP * Math.max(0, count - 1)
  return { x: snap(centre.x - bounds.width / 2 + step), y: snap(centre.y - bounds.height / 2 + step) }
}

/**
 * Definitions: an identical one already in the target is reused, a missing one is added under its
 * id, and a different one with the same id is added under a new id. Definitions are settled
 * innermost first, so a renamed nested definition makes its parents differ too.
 */
function mergeSubgraphs(clipDefs: Record<string, SubgraphDef>, target: Record<string, SubgraphDef>) {
  const map: Record<string, string> = {}
  const added: Record<string, SubgraphDef> = {}
  const taken = new Set(Object.keys(target))
  const remap = (d: SubgraphDef): SubgraphDef => ({
    ...d, nodes: (d.nodes ?? []).map((n) => n.type === SUBGRAPH && n.subgraph && map[n.subgraph] ? { ...n, subgraph: map[n.subgraph] } : n),
  })
  const pending = new Set(Object.keys(clipDefs))
  while (pending.size) {
    const ready = [...pending].filter((id) => refs(clipDefs[id].nodes).every((r) => !pending.has(r) || r === id))
    const batch = ready.length ? ready : [pending.values().next().value as string]
    for (const id of batch) {
      pending.delete(id)
      const d = remap(clipDefs[id])
      if (target[id] && stable(target[id]) === stable(d)) { map[id] = id; continue }
      const nid = withSuffix(id, taken)
      taken.add(nid)
      map[id] = nid
      added[nid] = { ...d, id: nid }
    }
  }
  for (const [nid, d] of Object.entries(added)) added[nid] = remap(d)
  return { map, added }
}

/** The clip with fresh ids for the target graph, moved so its top-left corner is at `at`. */
export function pasteClip(clip: Clip, target: Target, at: Point): Pasted {
  const c = clone(clip)
  const b = clipBounds(c)
  const dx = at.x - b.x, dy = at.y - b.y
  const { map: defMap, added } = mergeSubgraphs(c.subgraphs, target.subgraphs)

  const takenNodes = new Set(target.nodeIds)
  const ids: Record<string, string> = {}
  const nodes = c.nodes.map((n) => {
    const id = uniqueId(n.id, takenNodes)
    takenNodes.add(id)
    ids[n.id] = id
    const p = n.position ?? { x: 0, y: 0 }
    const out: NodeInstance = { ...n, id, position: { x: Math.round(p.x + dx), y: Math.round(p.y + dy) } }
    if (out.type === SUBGRAPH && out.subgraph && defMap[out.subgraph]) out.subgraph = defMap[out.subgraph]
    return out
  })

  const takenConns = new Set(target.connectionIds)
  const connections = c.connections.filter((x) => ids[x.source.node] && ids[x.target.node]).map((x) => {
    const source = { ...x.source, node: ids[x.source.node] }, targetEnd = { ...x.target, node: ids[x.target.node] }
    const unchanged = x.id && ids[x.source.node] === x.source.node && ids[x.target.node] === x.target.node
    const id = withSuffix(unchanged ? x.id! : `${source.node}.${source.port}->${targetEnd.node}.${targetEnd.port}`, takenConns)
    takenConns.add(id)
    return { ...x, id, source, target: targetEnd }
  })

  const takenGroups = new Set(target.groupIds)
  const groups = c.groups.map((g) => {
    const id = uniqueId(g.id, takenGroups)
    takenGroups.add(id)
    return { ...g, id, x: Math.round(g.x + dx), y: Math.round(g.y + dy), nodes: g.nodes.map((n) => ids[n]).filter(Boolean) }
  })

  return { nodes, connections, groups, subgraphs: added, ids }
}
