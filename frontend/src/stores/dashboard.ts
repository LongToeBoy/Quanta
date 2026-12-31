/**
 * The dashboard layout lives in the workflow (`ui.dashboard`), so it is saved, versioned and
 * shared with the workflow and never affects execution:
 *
 *   ui.dashboard = { columns: 12, row_height: 56, items: [
 *     { id, node, kind: 'display' | 'control' | 'parameter', parameter?, label?, x, y, w, h } ] }
 *
 * `node` is the node's runtime id (nested nodes use the flattened `sub/inner` id), x/y/w/h are
 * grid cells. Items whose node no longer exists are shown as missing, not dropped.
 */
import type { NodeDef, NodeInstance } from '../types'
import { SUBGRAPH, useCatalog } from './catalog'
import { useWorkflow } from './workflow'

export type ItemKind = 'display' | 'control' | 'parameter'
export interface DashItem { id: string; node: string; kind: ItemKind; parameter?: string; label?: string; x: number; y: number; w: number; h: number }
export interface DashLayout { columns: number; row_height: number; items: DashItem[] }

const BIG = new Set(['quanta.visualization.line', 'quanta.visualization.multi', 'quanta.visualization.scope', 'quanta.visualization.xy',
  'quanta.visualization.scatter', 'quanta.visualization.spectrum', 'quanta.visualization.histogram', 'quanta.visualization.heatmap',
  'quanta.visualization.image', 'quanta.visualization.table', 'quanta.visualization.candles'])

export function useDashboard() {
  const workflow = useWorkflow()
  const catalog = useCatalog()

  function layout(): DashLayout {
    const d = workflow.meta.ui?.dashboard
    return {
      columns: Number(d?.columns) > 0 ? Number(d.columns) : 12,
      row_height: Number(d?.row_height) > 0 ? Number(d.row_height) : 56,
      items: Array.isArray(d?.items) ? d.items : [],
    }
  }
  function save(next: DashLayout) {
    workflow.meta = { ...workflow.meta, ui: { ...(workflow.meta.ui ?? {}), dashboard: next } }
  }
  function update(id: string, patch: Partial<DashItem>) {
    const l = layout()
    save({ ...l, items: l.items.map((i) => (i.id === id ? { ...i, ...patch } : i)) })
  }
  function remove(id: string) {
    const l = layout()
    save({ ...l, items: l.items.filter((i) => i.id !== id) })
  }

  /** The node instance for a runtime id (root nodes, or `sub/inner` through subgraph definitions). */
  function resolve(node: string): { inst: NodeInstance; def?: NodeDef; editId: string | null } | undefined {
    const parts = node.split('/')
    let list: NodeInstance[] = workflow.path.length ? workflow.root.nodes : workflow.nodes.map((n: any) => n.data?.inst).filter(Boolean)
    let inst: NodeInstance | undefined
    for (let i = 0; i < parts.length; i++) {
      inst = list.find((n) => n.id === parts[i])
      if (!inst) return undefined
      if (i < parts.length - 1) {
        if (inst.type !== SUBGRAPH) return undefined
        list = workflow.meta.subgraphs?.[inst.subgraph ?? '']?.nodes ?? []
      }
    }
    if (!inst) return undefined
    const editable = parts.length === 1 && !workflow.path.length
    return { inst, def: catalog.byId.get(inst.type), editId: editable ? inst.id : null }
  }

  function size(kind: ItemKind, def?: NodeDef): { w: number; h: number } {
    if (kind === 'parameter') return { w: 3, h: 1 }
    if (kind === 'control') {
      const k = def?.widget?.kind
      return k === 'knob' || k === 'radio' ? { w: 2, h: 2 } : { w: 3, h: 1 }
    }
    if (def && BIG.has(def.identifier)) return { w: 6, h: 4 }
    if (def?.identifier === 'quanta.visualization.gauge') return { w: 3, h: 3 }
    return { w: 3, h: 2 }
  }

  function pinned(node: string, kind: ItemKind, parameter?: string) {
    return layout().items.some((i) => i.node === node && i.kind === kind && (i.parameter ?? '') === (parameter ?? ''))
  }

  /** Add an item below the existing ones (or the first gap on the last row). Returns false if already pinned. */
  function pin(node: string, kind: ItemKind, parameter?: string): boolean {
    if (pinned(node, kind, parameter)) return false
    const l = layout()
    const { w, h } = size(kind, resolve(node)?.def)
    const bottom = l.items.reduce((m, i) => Math.max(m, i.y + i.h), 0)
    let x = 0, y = bottom
    const lastRow = l.items.filter((i) => i.y + i.h === bottom)
    const right = lastRow.reduce((m, i) => Math.max(m, i.x + i.w), 0)
    if (lastRow.length && right + w <= l.columns) {
      const top = Math.min(...lastRow.map((i) => i.y))
      if (!l.items.some((i) => i.x + i.w > right && i.y < top + h && i.y + i.h > top)) { x = right; y = top }
    }
    const id = `d_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`
    save({ ...l, items: [...l.items, { id, node, kind, ...(parameter ? { parameter } : {}), x, y, w: Math.min(w, l.columns), h }] })
    return true
  }

  /** What a node can contribute: its display, its widget, its runtime-mutable parameters. */
  function offers(def: NodeDef | undefined): { kind: ItemKind; parameter?: string; label: string }[] {
    if (!def) return [{ kind: 'display', label: 'display' }]
    const out: { kind: ItemKind; parameter?: string; label: string }[] = []
    if (def.widget) out.push({ kind: 'control', label: 'control' })
    else out.push({ kind: 'display', label: 'display' })
    for (const p of def.parameters) {
      if (p.runtime_mutable && !(def.widget && def.widget.parameter === p.name)) out.push({ kind: 'parameter', parameter: p.name, label: `parameter ${p.display_name || p.name}` })
    }
    return out
  }

  return { layout, save, update, remove, resolve, pin, pinned, offers }
}
