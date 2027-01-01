export interface MenuEntry {
  label?: string
  separator?: boolean
  shortcut?: string
  disabled?: boolean
  /** Set (true or false) for toggles; shown as a check mark. */
  checked?: boolean
  run?: () => void | Promise<void>
  items?: MenuEntry[]
}
export interface Menu { label: string; items: MenuEntry[] }

export const usable = (e: MenuEntry | undefined) => !!e && !e.separator && !e.disabled

/** Index of the next usable entry after `from` in direction `dir`, wrapping; -1 if there is none. */
export function step(items: MenuEntry[], from: number, dir: 1 | -1): number {
  const n = items.length
  for (let k = 1; k <= n; k++) {
    const i = (((from + dir * k) % n) + n) % n
    if (usable(items[i])) return i
  }
  return -1
}

export const first = (items: MenuEntry[]) => step(items, -1, 1)
export const last = (items: MenuEntry[]) => step(items, items.length, -1)
