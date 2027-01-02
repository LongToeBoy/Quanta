<script setup lang="ts">
import { computed } from 'vue'
import type { NodeInstance } from '../types'
import { quickParams } from '../exposed'
import { useWorkflow } from '../stores/workflow'
import { useRuntime } from '../stores/runtime'

const props = defineProps<{ inst: NodeInstance; isSub: boolean; runKey: string }>()
const workflow = useWorkflow()
const runtime = useRuntime()
const items = computed(() => quickParams(props.inst, props.isSub).filter((x) => ['int', 'float', 'bool', 'str'].includes(x.def.type) || x.def.choices?.length))

function current(x: { name: string; def: { default: unknown } }) {
  const v = props.inst.parameters?.[x.name]
  return v === undefined ? x.def.default : v
}
function commit(x: { name: string; def: any }, raw: unknown) {
  const t = x.def.type
  let v: unknown = raw
  if (t === 'int') v = raw === '' ? undefined : parseInt(String(raw), 10)
  else if (t === 'float') v = raw === '' ? undefined : parseFloat(String(raw))
  else if (x.def.choices?.length) v = x.def.choices.find((c: unknown) => String(c) === raw) ?? raw
  if (v === undefined || (typeof v === 'number' && Number.isNaN(v))) { workflow.resetParam(props.inst.id, x.name); return }
  workflow.setParam(props.inst.id, x.name, v)
  if (!props.isSub && runtime.status === 'running' && x.def.runtime_mutable) runtime.setParameter(props.runKey, x.name, v)
}
</script>

<template>
  <div v-if="items.length" class="qp nodrag nowheel">
    <label v-for="x in items" :key="x.name" class="qp-row" :title="x.def.description">
      <span v-if="x.label" class="qp-label">{{ x.label }}</span>
      <input v-if="x.def.type === 'bool'" type="checkbox" :checked="!!current(x)" @change="commit(x, ($event.target as HTMLInputElement).checked)" />
      <select v-else-if="x.def.choices?.length" :value="String(current(x))" @change="commit(x, ($event.target as HTMLSelectElement).value)">
        <option v-for="c in x.def.choices" :key="String(c)" :value="String(c)">{{ c }}</option>
      </select>
      <input v-else-if="x.def.type === 'int' || x.def.type === 'float'" type="number" :value="current(x) as number | undefined"
        :step="x.def.step ?? (x.def.type === 'int' ? 1 : 'any')" @change="commit(x, ($event.target as HTMLInputElement).value)" @keydown.stop />
      <input v-else :value="String(current(x) ?? '')" @change="commit(x, ($event.target as HTMLInputElement).value)" @keydown.stop />
    </label>
  </div>
</template>

<style scoped>
.qp { padding: 3px 8px 5px; display: flex; flex-direction: column; gap: 3px; }
.qp-row { display: flex; align-items: center; gap: 6px; color: var(--muted); }
.qp-label { flex: 0 0 auto; max-width: 90px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qp input:not([type=checkbox]), .qp select { flex: 1; min-width: 0; width: 100%; color: var(--text); padding: 1px 4px; }
</style>
