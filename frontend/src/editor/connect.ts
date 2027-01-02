import type { CompatibleNode, CompatiblePort, PortKind } from '../types'
import { isHidden } from './palette.ts'
import type { Hidden } from './palette.ts'

/** 'out': the dragged port is an output; 'in': it is an input. */
export type Side = 'in' | 'out'
export interface PortRef { node: string; port: string }
export interface Point { x: number; y: number }

// ----- candidates menu -----

export function visibleCandidates(nodes: CompatibleNode[], hidden: Hidden): CompatibleNode[] {
  return nodes.filter((n) => !isHidden({ identifier: n.type, display_name: n.display_name, description: '', category: n.category, extension: n.owner }, hidden))
}

/** Lower is better; null when the node does not match every word of the query. */
function rank(n: CompatibleNode, words: string[], whole: string): number | null {
  const name = n.display_name.toLowerCase()
  const hay = `${name} ${n.type} ${n.category} ${n.owner}`.toLowerCase()
  if (!words.every((w) => hay.includes(w))) return null
  if (!whole) return 0
  if (name.startsWith(whole)) return 0
  if (name.includes(whole)) return 1
  return 2
}

/** Visible candidates matching `query` (name, type id, category, extension), best matches first. */
export function searchCandidates(nodes: CompatibleNode[], hidden: Hidden, query: string): CompatibleNode[] {
  const whole = query.trim().toLowerCase()
  const words = whole.split(/\s+/).filter(Boolean)
  return visibleCandidates(nodes, hidden)
    .map((n) => ({ n, r: rank(n, words, whole) }))
    .filter((x): x is { n: CompatibleNode; r: number } => x.r !== null)
    .sort((a, b) => a.r - b.r || a.n.display_name.localeCompare(b.n.display_name) || a.n.type.localeCompare(b.n.type))
    .map((x) => x.n)
}

/** A node with one compatible port is one row; a node with several gets a header row and one sub-row per port. */
export interface MenuRow { key: string; node: CompatibleNode; port: CompatiblePort | null; sub: boolean }

export function menuRows(nodes: CompatibleNode[]): MenuRow[] {
  const rows: MenuRow[] = []
  for (const node of nodes) {
    if (node.ports.length === 1) { rows.push({ key: node.type, node, port: node.ports[0], sub: false }); continue }
    rows.push({ key: node.type, node, port: null, sub: false })
    for (const port of node.ports) rows.push({ key: `${node.type}:${port.port}`, node, port, sub: true })
  }
  return rows
}

export type Choice =
  | { kind: 'connect'; type: string; port: string }
  | { kind: 'pick'; index: number }
  | { kind: 'none' }

/** What selecting row `index` does: connect a definite port, or move to the first port sub-row (never picks one). */
export function choose(rows: MenuRow[], index: number): Choice {
  const r = rows[index]
  if (!r) return { kind: 'none' }
  if (r.port) return { kind: 'connect', type: r.node.type, port: r.port.port }
  return rows[index + 1]?.sub ? { kind: 'pick', index: index + 1 } : { kind: 'none' }
}

export function moveActive(count: number, from: number, dir: 1 | -1): number {
  if (!count) return -1
  if (from < 0) return dir === 1 ? 0 : count - 1
  return (((from + dir) % count) + count) % count
}

/** Top-left of a `w` x `h` box opened at (x, y), kept inside a `vw` x `vh` viewport. */
export function clampMenu(p: Point, w: number, h: number, vw: number, vh: number, margin = 4): Point {
  return {
    x: Math.max(margin, Math.min(p.x, vw - w - margin)),
    y: Math.max(margin, Math.min(p.y, vh - h - margin)),
  }
}

/** Position of a node created from the menu: right of the drop point when it receives, left of it when it feeds. */
export function placeNode(side: Side, at: Point, width = 160): Point {
  return { x: Math.round(side === 'out' ? at.x : at.x - width), y: Math.round(at.y - 20) }
}

/** The new connection between the dragged port and the chosen port of the created node. */
export function connectionFor(side: Side, fixed: PortRef, created: PortRef): { source: PortRef; target: PortRef } {
  return side === 'out' ? { source: fixed, target: created } : { source: created, target: fixed }
}

// ----- drops -----

export interface ElementLike { closest(selector: string): unknown }
export type DropTarget = 'empty' | 'handle' | 'node' | 'outside'

/** What lies under a released pointer. Only the bare canvas (pane, background, edges) counts as empty. */
export function dropTarget(el: ElementLike | null | undefined): DropTarget {
  if (!el || !el.closest('.vue-flow')) return 'outside'
  if (el.closest('.vue-flow__handle')) return 'handle'
  if (el.closest('.vue-flow__node, .vue-flow__nodesselection')) return 'node'
  if (el.closest('.vue-flow__panel')) return 'outside'
  return 'empty'
}

/** A drag from a port opens the menu only when it made no connection and ended on empty canvas. */
export function opensMenu(target: DropTarget, connected: boolean): boolean {
  return !connected && target === 'empty'
}

export function nearestWithin<T extends Point>(points: T[], at: Point, radius: number): T | null {
  let best: T | null = null
  let bestD = radius * radius
  for (const p of points) {
    const d = (p.x - at.x) ** 2 + (p.y - at.y) ** 2
    if (d <= bestD) { best = p; bestD = d }
  }
  return best
}

export function bezierPath(a: Point, b: Point): string {
  const c = Math.max(40, Math.abs(b.x - a.x) / 2)
  return `M${a.x},${a.y} C${a.x + c},${a.y} ${b.x - c},${b.y} ${b.x},${b.y}`
}

// ----- rewiring an occupied data input -----

export interface EdgeLike { id: string; source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null }

/** The edge a drag from input `port` of `node` picks up, or null when the drag is a normal new connection. */
export function rewireEdge<E extends EdgeLike>(edges: E[], node: string, port: string, kind: PortKind | null): E | null {
  if (kind !== 'data') return null
  return edges.find((e) => e.target === node && e.targetHandle === port) ?? null
}

export type RewireDrop =
  | { kind: 'cancel' }
  | { kind: 'outside' }
  | { kind: 'node' }
  | { kind: 'empty' }
  | { kind: 'handle'; handle: 'source' | 'target'; at: PortRef; valid: boolean }

export type RewirePlan =
  | { action: 'restore'; reason?: string }
  | { action: 'disconnect' }
  | { action: 'check'; target: PortRef }

export const INVALID = 'These ports cannot be connected.'

/** `check` means: ask the backend, then rewire to `target` on success or restore on failure. */
export function planRewire(original: PortRef, drop: RewireDrop): RewirePlan {
  switch (drop.kind) {
    case 'empty': return { action: 'disconnect' }
    case 'handle':
      if (drop.handle !== 'target' || (drop.at.node === original.node && drop.at.port === original.port)) return { action: 'restore' }
      return drop.valid ? { action: 'check', target: drop.at } : { action: 'restore', reason: INVALID }
    default: return { action: 'restore' }
  }
}

// ----- edge list transformations (the workflow store applies these) -----

/** Adds `edge`; a data input keeps one connection, so the one it replaces is dropped. Event inputs fan in. */
export function withConnection<E extends EdgeLike>(edges: E[], edge: E, targetKind: PortKind | null): E[] {
  if (edges.some((e) => e.id === edge.id)) return edges
  const kept = targetKind === 'data' ? edges.filter((e) => !(e.target === edge.target && e.targetHandle === edge.targetHandle)) : edges
  return [...kept, edge]
}

export function withoutEdge<E extends EdgeLike>(edges: E[], id: string): E[] {
  return edges.filter((e) => e.id !== id)
}

export function rewired<E extends EdgeLike>(edges: E[], oldId: string, edge: E, targetKind: PortKind | null): E[] {
  return withConnection(withoutEdge(edges, oldId), edge, targetKind)
}
