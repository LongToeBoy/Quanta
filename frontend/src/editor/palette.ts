export const VISIBILITY_KEY = 'quanta.palette.visibility'
export const EXPANDED_KEY = 'quanta.palette.expanded'
export const SEP = '/'

/** What the palette hides. Nothing here affects extensions or workflows. */
export interface Hidden { categories: string[]; extensions: string[]; nodes: string[] }
export interface PaletteNode { identifier: string; display_name: string; description: string; category: string; extension?: string }
export interface CategoryTree<T> { name: string; path: string; items: T[]; children: CategoryTree<T>[]; count: number }
export type Row<T> =
  | { kind: 'category'; path: string; name: string; depth: number; open: boolean; count: number }
  | { kind: 'node'; node: T; depth: number }

export function emptyHidden(): Hidden { return { categories: [], extensions: [], nodes: [] } }

export function parseHidden(text: string | null | undefined): Hidden {
  const h = emptyHidden()
  if (!text) return h
  try {
    const v = JSON.parse(text)
    for (const k of Object.keys(h) as (keyof Hidden)[]) {
      if (Array.isArray(v?.[k])) h[k] = [...new Set(v[k].filter((x: unknown) => typeof x === 'string'))] as string[]
    }
  } catch { /* unreadable settings fall back to showing everything */ }
  return h
}

export function isDefault(h: Hidden): boolean { return !h.categories.length && !h.extensions.length && !h.nodes.length }

/** "Logic / Events" -> "Logic/Events"; an empty category is "Other". */
export function categoryPath(category: string | undefined | null): string {
  const parts = (category ?? '').split(SEP).map((p) => p.trim()).filter(Boolean)
  return parts.length ? parts.join(SEP) : 'Other'
}

/** The path and its ancestors, outermost first. */
export function ancestors(path: string): string[] {
  const parts = path.split(SEP)
  return parts.map((_, i) => parts.slice(0, i + 1).join(SEP))
}

export function categoryHidden(path: string, h: Hidden): boolean {
  return ancestors(path).some((p) => h.categories.includes(p))
}

export function isHidden(n: PaletteNode, h: Hidden): boolean {
  return h.nodes.includes(n.identifier) || (!!n.extension && h.extensions.includes(n.extension)) || categoryHidden(categoryPath(n.category), h)
}

export function matches(n: PaletteNode, query: string): boolean {
  const q = query.trim().toLowerCase()
  return !q || `${n.display_name} ${n.identifier} ${n.description} ${n.category}`.toLowerCase().includes(q)
}

export function setHidden(list: string[], value: string, hidden: boolean): string[] {
  const rest = list.filter((x) => x !== value)
  return hidden ? [...rest, value] : rest
}

export function buildTree<T extends PaletteNode>(nodes: T[]): CategoryTree<T>[] {
  const roots: CategoryTree<T>[] = []
  const byPath = new Map<string, CategoryTree<T>>()
  const get = (path: string): CategoryTree<T> => {
    let t = byPath.get(path)
    if (t) return t
    const parts = path.split(SEP)
    t = { name: parts[parts.length - 1], path, items: [], children: [], count: 0 }
    byPath.set(path, t)
    if (parts.length > 1) get(parts.slice(0, -1).join(SEP)).children.push(t)
    else roots.push(t)
    return t
  }
  for (const n of nodes) {
    const path = categoryPath(n.category)
    get(path).items.push(n)
    for (const p of ancestors(path)) get(p).count++
  }
  const sort = (ts: CategoryTree<T>[]) => {
    ts.sort((a, b) => a.name.localeCompare(b.name))
    for (const t of ts) { t.items.sort((a, b) => a.display_name.localeCompare(b.display_name)); sort(t.children) }
  }
  sort(roots)
  return roots
}

export function allPaths<T>(tree: CategoryTree<T>[]): string[] {
  return tree.flatMap((t) => [t.path, ...allPaths(t.children)])
}

/** Visible rows, sub-categories before nodes. With `expandAll` (while searching) every category is open. */
export function flatten<T>(tree: CategoryTree<T>[], expanded: Set<string>, expandAll = false, depth = 0): Row<T>[] {
  const rows: Row<T>[] = []
  for (const t of tree) {
    const open = expandAll || expanded.has(t.path)
    rows.push({ kind: 'category', path: t.path, name: t.name, depth, open, count: t.count })
    if (!open) continue
    rows.push(...flatten(t.children, expanded, expandAll, depth + 1))
    for (const node of t.items) rows.push({ kind: 'node', node, depth: depth + 1 })
  }
  return rows
}

/** The palette contents for a query: visible matching nodes as a tree, and how many nodes are hidden. */
export function paletteView<T extends PaletteNode>(nodes: T[], h: Hidden, query: string) {
  const shown = nodes.filter((n) => !isHidden(n, h))
  return { tree: buildTree(shown.filter((n) => matches(n, query))), hidden: nodes.length - shown.length }
}
