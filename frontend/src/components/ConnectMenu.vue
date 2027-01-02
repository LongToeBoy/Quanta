<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useCatalog } from '../stores/catalog'
import { usePalette } from '../stores/palette'
import { choose, clampMenu, menuRows, moveActive, searchCandidates } from '../editor/connect'
import type { CompatiblePort, CompatibleNode } from '../types'

const props = defineProps<{ x: number; y: number; nodes: CompatibleNode[] | null; error: string | null }>()
const emit = defineEmits<{ select: [type: string, port: string]; close: [] }>()
const catalog = useCatalog()
const palette = usePalette()
const root = ref<HTMLElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const q = ref('')
const active = ref(0)
const pos = ref({ x: props.x, y: props.y })

const rows = computed(() => menuRows(searchCandidates(props.nodes ?? [], palette.hidden, q.value)))
watch(q, () => { active.value = 0 })

function portLabel(p: CompatiblePort) {
  const t = p.kind === 'event' ? 'event' : (p.type && catalog.typeById.get(p.type)?.display_name) || p.type || 'any'
  return `${p.port}: ${t}`
}

function pick(i: number) {
  const c = choose(rows.value, i)
  if (c.kind === 'connect') emit('select', c.type, c.port)
  else if (c.kind === 'pick') { active.value = c.index; scrollActive() }
}
function scrollActive() {
  void nextTick(() => root.value?.querySelector('.row.active')?.scrollIntoView({ block: 'nearest' }))
}
function onKey(e: KeyboardEvent) {
  const k = e.key
  if (k === 'ArrowDown' || k === 'ArrowUp') active.value = moveActive(rows.value.length, active.value, k === 'ArrowDown' ? 1 : -1)
  else if (k === 'Enter') pick(active.value)
  else if (k === 'Escape') emit('close')
  else return
  e.preventDefault()
  e.stopPropagation()
  scrollActive()
}

function place() {
  const el = root.value
  if (el) pos.value = clampMenu({ x: props.x, y: props.y }, el.offsetWidth, el.offsetHeight, window.innerWidth, window.innerHeight)
}
watch(rows, () => void nextTick(place))

function onOutside(e: PointerEvent) {
  if (root.value && !root.value.contains(e.target as Node)) emit('close')
}
onMounted(() => {
  place()
  input.value?.focus()
  document.addEventListener('pointerdown', onOutside, true)
})
onUnmounted(() => {
  document.removeEventListener('pointerdown', onOutside, true)
})
</script>

<template>
  <div ref="root" class="connect-menu" :style="{ left: `${pos.x}px`, top: `${pos.y}px` }" @keydown="onKey">
    <input ref="input" v-model="q" class="search" placeholder="Search nodes" />
    <div class="list">
      <p v-if="error" class="err pad">{{ error }}</p>
      <p v-else-if="!nodes" class="muted pad">Loading...</p>
      <p v-else-if="!rows.length" class="muted pad">No compatible nodes</p>
      <div
        v-for="(r, i) in rows" :key="r.key" class="row" :class="{ active: i === active, sub: r.sub, head: !r.port }"
        @pointerenter="active = i" @click="pick(i)"
      >
        <template v-if="r.sub && r.port"><span class="mono">{{ portLabel(r.port) }}</span></template>
        <template v-else>
          <span class="name">{{ r.node.display_name }}</span>
          <span v-if="r.port" class="mono muted">{{ portLabel(r.port) }}</span>
          <span class="muted cat">{{ r.node.category || r.node.owner }}</span>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.connect-menu { position: fixed; z-index: 60; width: 300px; background: var(--panel); border: 1px solid var(--border);
  border-radius: 6px; padding: 4px; box-shadow: 0 4px 14px #0008; display: flex; flex-direction: column; }
.search { width: 100%; margin-bottom: 4px; }
.list { max-height: 280px; overflow: auto; }
.pad { margin: 0; padding: 5px 8px; }
.row { display: flex; align-items: baseline; gap: 8px; padding: 4px 8px; border-radius: 4px; cursor: pointer; white-space: nowrap; }
.row.active { background: var(--panel-2); }
.row.sub { padding-left: 22px; }
.row.head .name { color: var(--muted); }
.name { overflow: hidden; text-overflow: ellipsis; }
.cat { margin-left: auto; font-size: 11px; overflow: hidden; text-overflow: ellipsis; }
</style>
