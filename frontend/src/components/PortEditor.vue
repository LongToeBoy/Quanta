<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Category, Conflict, PortSpec } from '../types'
import { useCatalog } from '../stores/catalog'

const props = defineProps<{ ports: PortSpec[]; allowed: Partial<Record<Category, boolean>>; conflicts?: Conflict[] | null; busy?: boolean }>()
const emit = defineEmits<{ apply: [ports: PortSpec[], disconnect: boolean]; cancel: [] }>()
const catalog = useCatalog()
const rows = ref<PortSpec[]>([])
watch(() => props.ports, (p) => { rows.value = p.map((x) => ({ ...x })) }, { immediate: true, deep: true })
const changed = computed(() => JSON.stringify(rows.value) !== JSON.stringify(props.ports))

const CATS: { cat: Category; label: string; kind: 'data' | 'event'; direction: 'in' | 'out' }[] = [
  { cat: 'inputs', label: 'input', kind: 'data', direction: 'in' },
  { cat: 'outputs', label: 'output', kind: 'data', direction: 'out' },
  { cat: 'event_inputs', label: 'event input', kind: 'event', direction: 'in' },
  { cat: 'event_outputs', label: 'event output', kind: 'event', direction: 'out' },
]
const addable = computed(() => CATS.filter((c) => props.allowed[c.cat]))
function catOf(p: PortSpec) { return `${p.kind === 'event' ? 'event_' : ''}${p.direction === 'in' ? 'inputs' : 'outputs'}` as Category }

function add(c: (typeof CATS)[number]) {
  const taken = new Set(rows.value.map((r) => r.name))
  const base = c.direction === 'in' ? (c.kind === 'event' ? 'trigger' : 'x') : (c.kind === 'event' ? 'fired' : 'result')
  let name = base, i = 2
  while (taken.has(name)) name = `${base}${i++}`
  const ids = new Set(rows.value.map((r) => r.id))
  let id = `${c.direction}_${name}`, k = 2
  while (ids.has(id)) id = `${c.direction}_${name}_${k++}`
  rows.value.push({ id, name, kind: c.kind, direction: c.direction, ...(c.kind === 'data' ? { type: 'core.any' } : {}) })
}
function remove(i: number) { rows.value.splice(i, 1) }
function move(i: number, d: number) {
  const j = i + d
  if (j < 0 || j >= rows.value.length) return
  const r = rows.value.splice(i, 1)[0]
  rows.value.splice(j, 0, r)
}
const nameErr = computed(() => {
  const seen = new Set<string>()
  for (const r of rows.value) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(r.name)) return `'${r.name}' is not a valid port name`
    const k = `${r.direction}:${r.name}`
    if (seen.has(k)) return `two ${r.direction === 'in' ? 'inputs' : 'outputs'} are named '${r.name}'`
    seen.add(k)
  }
  return null
})
</script>

<template>
  <div class="pe">
    <table>
      <tbody>
        <tr v-for="(r, i) in rows" :key="r.id" :class="{ locked: !allowed[catOf(r)] }">
          <td class="dir" :class="r.kind" :title="r.kind === 'event' ? 'event port' : 'data port'">{{ r.direction === 'in' ? 'in' : 'out' }}{{ r.kind === 'event' ? ' ev' : '' }}</td>
          <td><input v-model="r.name" class="mono" :disabled="!allowed[catOf(r)]" /></td>
          <td>
            <select v-if="r.kind === 'data'" v-model="r.type" :disabled="!allowed[catOf(r)]">
              <option v-for="t in catalog.types" :key="t.id" :value="t.id">{{ t.display_name }}</option>
            </select>
          </td>
          <td class="tight">
            <label v-if="r.kind === 'data' && r.direction === 'in'" title="Optional input"><input v-model="r.optional" type="checkbox" />opt</label>
          </td>
          <td class="tight">
            <button title="Move up" @click="move(i, -1)">^</button>
            <button v-if="allowed[catOf(r)]" title="Remove port" @click="remove(i)">x</button>
          </td>
        </tr>
      </tbody>
    </table>
    <div class="row wrap">
      <button v-for="c in addable" :key="c.cat" @click="add(c)">+ {{ c.label }}</button>
    </div>
    <p v-if="nameErr" class="err small">{{ nameErr }}</p>
    <div v-if="conflicts?.length" class="conf">
      <p class="small">These connections no longer fit the new ports:</p>
      <ul><li v-for="c in conflicts" :key="c.connection" class="small mono">{{ c.connection }}: {{ c.message }}</li></ul>
      <div class="row">
        <button class="danger" :disabled="busy" @click="emit('apply', rows, true)">Apply and disconnect {{ conflicts.length }}</button>
        <button @click="emit('cancel')">Keep editing</button>
      </div>
    </div>
    <div v-else class="row">
      <button class="primary" :disabled="!changed || !!nameErr || busy" @click="emit('apply', rows, false)">Apply ports</button>
      <button :disabled="!changed" @click="rows = props.ports.map((x) => ({ ...x }))">Revert</button>
    </div>
  </div>
</template>

<style scoped>
table { width: 100%; border-collapse: collapse; }
td { padding: 2px; }
td input:not([type=checkbox]), td select { width: 100%; }
.tight { width: 1%; white-space: nowrap; }
.dir { font-size: 10px; color: var(--muted); white-space: nowrap; }
.dir.event { color: var(--event); }
.locked { opacity: .6; }
.row { display: flex; gap: 6px; margin: 6px 0; align-items: center; }
.wrap { flex-wrap: wrap; }
.small { font-size: 11px; }
.err { color: var(--error); }
.conf { border-left: 3px solid var(--warn); padding-left: 6px; }
.conf ul { margin: 4px 0; padding-left: 14px; }
label { display: flex; align-items: center; gap: 2px; font-size: 10px; color: var(--muted); }
</style>
