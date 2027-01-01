import { defineStore } from 'pinia'
import { ref } from 'vue'
import { EXPANDED_KEY, VISIBILITY_KEY, emptyHidden, parseHidden, setHidden } from '../editor/palette'
import type { Hidden } from '../editor/palette'

function read(storage: () => Storage, key: string): string | null {
  try { return storage().getItem(key) } catch { return null }
}
function write(storage: () => Storage, key: string, value: string | null) {
  try { if (value === null) storage().removeItem(key); else storage().setItem(key, value) } catch { /* storage unavailable */ }
}

/** Palette visibility (kept across sessions) and open categories (kept for the browser session). */
export const usePalette = defineStore('palette', () => {
  const hidden = ref<Hidden>(parseHidden(read(() => localStorage, VISIBILITY_KEY)))
  const expanded = ref<Set<string>>(new Set(parseList(read(() => sessionStorage, EXPANDED_KEY))))
  const customizing = ref(false)

  function parseList(text: string | null): string[] {
    try { const v = JSON.parse(text ?? '[]'); return Array.isArray(v) ? v.filter((x) => typeof x === 'string') : [] } catch { return [] }
  }

  function update(h: Hidden) {
    hidden.value = h
    write(() => localStorage, VISIBILITY_KEY, JSON.stringify(h))
  }
  function setVisible(kind: keyof Hidden, value: string, visible: boolean) {
    update({ ...hidden.value, [kind]: setHidden(hidden.value[kind], value, !visible) })
  }
  function restoreDefaults() {
    hidden.value = emptyHidden()
    write(() => localStorage, VISIBILITY_KEY, null)
  }

  function setExpanded(paths: Iterable<string>) {
    expanded.value = new Set(paths)
    write(() => sessionStorage, EXPANDED_KEY, JSON.stringify([...expanded.value]))
  }
  function toggle(path: string) {
    const s = new Set(expanded.value)
    if (s.has(path)) s.delete(path)
    else s.add(path)
    setExpanded(s)
  }

  return { hidden, expanded, customizing, setVisible, restoreDefaults, setExpanded, toggle }
})
