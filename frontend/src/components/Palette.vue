<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { useCatalog } from '../stores/catalog'
import { usePalette } from '../stores/palette'
import { flatten, paletteView } from '../editor/palette'
import type { CompositeInfo } from '../types'

const emit = defineEmits<{ add: [type: string]; composite: [c: CompositeInfo] }>()
const COMPOSITES = '__composites'
const composites = ref<CompositeInfo[]>([])
const compError = ref<string | null>(null)
async function refresh() {
  try { composites.value = await api.composites(); compError.value = null } catch (e: any) { compError.value = e.message }
}
onMounted(refresh)
defineExpose({ refresh })
const comps = computed(() => {
  const needle = q.value.trim().toLowerCase()
  return composites.value.filter((c) => !needle || `${c.name} ${c.id} ${c.description} ${c.category}`.toLowerCase().includes(needle))
})
async function removeComposite(c: CompositeInfo) {
  if (!confirm(`Delete composite ${c.id}@${c.version}? Workflows that already use it keep their copy.`)) return
  try { await api.deleteComposite(c.id, c.version); await refresh() } catch (e: any) { compError.value = e.message }
}
function onDragComposite(e: DragEvent, c: CompositeInfo) {
  e.dataTransfer?.setData('application/quanta-composite', JSON.stringify(c))
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy'
}
const catalog = useCatalog()
const palette = usePalette()
const q = ref('')
const searching = computed(() => !!q.value.trim())

const view = computed(() => paletteView(catalog.paletteNodes, palette.hidden, q.value))
const rows = computed(() => flatten(view.value.tree, palette.expanded, searching.value))
const compsOpen = computed(() => searching.value || palette.expanded.has(COMPOSITES))

function onDragStart(e: DragEvent, type: string) {
  e.dataTransfer?.setData('application/quanta-node', type)
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy'
}
</script>

<template>
  <div class="palette">
    <input v-model="q" class="search" placeholder="Search nodes" />
    <p v-if="catalog.error" class="err pad">{{ catalog.error }}</p>
    <template v-for="r in rows" :key="r.kind === 'category' ? `c:${r.path}` : `n:${r.node.identifier}`">
      <div v-if="r.kind === 'category'" class="gname" :style="{ paddingLeft: `${2 + r.depth * 12}px` }" @click="palette.toggle(r.path)">
        <span class="caret">{{ r.open ? '-' : '+' }}</span>{{ r.name }}<span class="count">{{ r.count }}</span>
      </div>
      <div
        v-else class="item" draggable="true" :style="{ paddingLeft: `${2 + r.depth * 12}px` }"
        :title="`${r.node.identifier}\n${r.node.description}`"
        @dragstart="onDragStart($event, r.node.identifier)" @dblclick="emit('add', r.node.identifier)"
      >
        <span>{{ r.node.display_name }}</span>
        <button class="add" title="Add to canvas" @click="emit('add', r.node.identifier)">+</button>
      </div>
    </template>
    <div v-if="comps.length || compError" class="group">
      <div class="gname" @click="palette.toggle(COMPOSITES)">
        <span class="caret">{{ compsOpen ? '-' : '+' }}</span>Composites<span class="count">{{ comps.length }}</span>
      </div>
      <p v-if="compError" class="err pad">{{ compError }}</p>
      <template v-if="compsOpen">
        <div
          v-for="c in comps" :key="`${c.id}@${c.version}`" class="item" draggable="true"
          :title="`${c.id}@${c.version}${c.category ? ` (${c.category})` : ''}\n${c.description}`"
          @dragstart="onDragComposite($event, c)" @dblclick="emit('composite', c)"
        >
          <span>{{ c.name || c.id }} <span class="muted ver">{{ c.version }}</span></span>
          <span>
            <button class="add" title="Delete composite" @click.stop="removeComposite(c)">x</button>
            <button class="add" title="Add to canvas" @click="emit('composite', c)">+</button>
          </span>
        </div>
      </template>
    </div>
    <p v-if="!rows.length && !comps.length && !catalog.error" class="muted pad">No nodes match.</p>
    <a v-if="view.hidden" class="hidden-hint" title="Customize the palette" @click="palette.customizing = true">{{ view.hidden }} hidden</a>
  </div>
</template>

<style scoped>
.palette { padding: 8px; }
.search { width: 100%; margin-bottom: 8px; }
.pad { padding: 4px; }
.group { margin-top: 6px; }
.gname { font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); cursor: pointer; padding: 4px 2px; user-select: none; }
.ver { font-size: 10px; }
.caret { display: inline-block; width: 12px; }
.count { margin-left: 6px; opacity: .6; text-transform: none; }
.hidden-hint { display: block; margin-top: 8px; font-size: 11px; color: var(--muted); cursor: pointer; }
.hidden-hint:hover { color: var(--accent); }
.item { display: flex; align-items: center; justify-content: space-between; padding: 3px 6px 3px 14px; border-radius: 4px; cursor: grab; }
.item:hover { background: var(--panel-2); }
.add { padding: 0 6px; font-size: 12px; line-height: 16px; visibility: hidden; }
.item:hover .add { visibility: visible; }
</style>
