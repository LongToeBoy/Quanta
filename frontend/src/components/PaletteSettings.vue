<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useCatalog } from '../stores/catalog'
import { usePalette } from '../stores/palette'
import { buildTree, categoryHidden, categoryPath, flatten, isDefault, isHidden, matches } from '../editor/palette'

const emit = defineEmits<{ close: [] }>()
const catalog = useCatalog()
const palette = usePalette()
const q = ref('')
const open = ref<Set<string>>(new Set())

const tree = computed(() => buildTree(catalog.paletteNodes.filter((n) => matches(n, q.value))))
const rows = computed(() => flatten(tree.value, open.value, !!q.value.trim()))
const extensions = computed(() => {
  const m = new Map<string, number>()
  for (const n of catalog.paletteNodes) if (n.extension) m.set(n.extension, (m.get(n.extension) ?? 0) + 1)
  return [...m.entries()].sort(([a], [b]) => a.localeCompare(b))
})
const shown = computed(() => catalog.paletteNodes.filter((n) => !isHidden(n, palette.hidden)).length)

function toggleOpen(path: string) {
  const s = new Set(open.value)
  if (s.has(path)) s.delete(path)
  else s.add(path)
  open.value = s
}
function parentHidden(path: string) {
  return path.includes('/') && categoryHidden(path.slice(0, path.lastIndexOf('/')), palette.hidden)
}
function checked(e: Event) { return (e.target as HTMLInputElement).checked }
function onKey(e: KeyboardEvent) { if (e.key === 'Escape') emit('close') }
onMounted(() => window.addEventListener('keydown', onKey))
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="backdrop" @click.self="emit('close')">
    <div class="dlg" role="dialog" aria-label="Node palette">
      <div class="head">
        <strong>Node palette</strong>
        <span class="muted">{{ shown }} of {{ catalog.paletteNodes.length }} node types shown</span>
        <span class="grow" />
        <button title="Close" @click="emit('close')">x</button>
      </div>
      <div class="cols">
        <section>
          <h4>Categories and node types</h4>
          <input v-model="q" class="search" placeholder="Filter" />
          <div class="tree">
            <template v-for="r in rows" :key="r.kind === 'category' ? `c:${r.path}` : `n:${r.node.identifier}`">
              <div v-if="r.kind === 'category'" class="row cat" :style="{ paddingLeft: `${r.depth * 16}px` }">
                <span class="caret" @click="toggleOpen(r.path)">{{ r.open ? '-' : '+' }}</span>
                <label>
                  <input type="checkbox" :checked="!palette.hidden.categories.includes(r.path)" :disabled="parentHidden(r.path)"
                    @change="palette.setVisible('categories', r.path, checked($event))" />
                  {{ r.name }} <span class="muted">{{ r.count }}</span>
                </label>
              </div>
              <div v-else class="row" :style="{ paddingLeft: `${r.depth * 16 + 14}px` }">
                <label :title="`${r.node.identifier}${r.node.extension ? ` (${r.node.extension})` : ''}`">
                  <input type="checkbox" :checked="!palette.hidden.nodes.includes(r.node.identifier)"
                    :disabled="categoryHidden(categoryPath(r.node.category), palette.hidden) || (!!r.node.extension && palette.hidden.extensions.includes(r.node.extension))"
                    @change="palette.setVisible('nodes', r.node.identifier, checked($event))" />
                  {{ r.node.display_name }}
                </label>
              </div>
            </template>
            <p v-if="!rows.length" class="muted">No node types match.</p>
          </div>
        </section>
        <section>
          <h4>Extensions</h4>
          <div class="tree">
            <div v-for="[id, count] in extensions" :key="id" class="row">
              <label>
                <input type="checkbox" :checked="!palette.hidden.extensions.includes(id)" @change="palette.setVisible('extensions', id, checked($event))" />
                <span class="mono">{{ id }}</span> <span class="muted">{{ count }}</span>
              </label>
            </div>
          </div>
        </section>
      </div>
      <div class="foot">
        <button :disabled="isDefault(palette.hidden)" @click="palette.restoreDefaults()">Restore default palette visibility</button>
        <span class="grow" />
        <button class="primary" @click="emit('close')">Done</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; background: #0009; z-index: 100; display: flex; align-items: center; justify-content: center; }
.dlg { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px; width: min(860px, 94vw); height: min(680px, 88vh); display: flex; flex-direction: column; gap: 8px; }
.head, .foot { display: flex; align-items: center; gap: 10px; }
.grow { flex: 1; }
.cols { flex: 1; min-height: 0; display: grid; grid-template-columns: 3fr 2fr; gap: 14px; }
section { display: flex; flex-direction: column; min-height: 0; }
h4 { margin: 4px 0 6px; font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }
.search { margin-bottom: 6px; }
.tree { flex: 1; overflow: auto; border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; background: var(--bg); }
.row { display: flex; align-items: center; gap: 2px; padding: 1px 0; }
.row label { display: flex; align-items: center; gap: 6px; cursor: pointer; }
.cat label { font-weight: 600; }
.caret { display: inline-block; width: 14px; text-align: center; cursor: pointer; color: var(--muted); user-select: none; }
</style>
