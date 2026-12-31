<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '../api'
import type { Conflict, ExposedParam, PortSpec, SubgraphDef } from '../types'
import { SUBGRAPH, useCatalog } from '../stores/catalog'
import { useWorkflow } from '../stores/workflow'
import PortEditor from './PortEditor.vue'

const props = defineProps<{ defId: string }>()
const catalog = useCatalog()
const workflow = useWorkflow()
const def = computed<SubgraphDef | undefined>(() => workflow.meta.subgraphs?.[props.defId])
const conflicts = ref<Conflict[] | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)
watch(() => props.defId, () => { conflicts.value = null; error.value = null })

const ALL = { inputs: true, outputs: true, event_inputs: true, event_outputs: true }
const uses = computed(() => {
  const doc = workflow.toDoc()
  const graphs = [doc.nodes, ...Object.values(doc.subgraphs ?? {}).map((d) => d.nodes)]
  return graphs.flat().filter((n) => n.type === SUBGRAPH && n.subgraph === props.defId).length
})

function setField(k: 'name' | 'description' | 'category' | 'version', v: string) { workflow.updateDef(props.defId, { [k]: v }) }

async function applyPorts(ports: PortSpec[], disconnect: boolean) {
  busy.value = true
  error.value = null
  try {
    const r = await api.subgraphInterface(workflow.toDoc(), props.defId, ports, disconnect ? 'disconnect' : 'reject')
    if (r.applied) { conflicts.value = null; workflow.applyDoc(r.workflow) }
    else conflicts.value = r.conflicts
  } catch (e: any) { error.value = e.message } finally { busy.value = false }
}

// ----- exposed parameters -----
const inner = computed(() => workflow.defNodes(props.defId).filter((n) => !workflow.isStructural(n)))
const pick = ref<{ node: string; parameter: string; name: string }>({ node: '', parameter: '', name: '' })
const pickParams = computed(() => {
  const n = inner.value.find((x) => x.id === pick.value.node)
  return n ? catalog.byId.get(n.type)?.parameters ?? [] : []
})
watch(() => pick.value.parameter, (p) => { if (p && !pick.value.name) pick.value.name = p })
function addExposed() {
  const d = def.value
  const { node, parameter, name } = pick.value
  if (!d || !node || !parameter || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) { error.value = 'Pick a node and a parameter, and give it a valid name.'; return }
  if (d.parameters.some((p) => p.name === name)) { error.value = `'${name}' is already exposed.`; return }
  const pd = pickParams.value.find((p) => p.name === parameter)
  const rec: ExposedParam = { name, node, parameter, display_name: pd?.display_name || name }
  workflow.updateDef(props.defId, { parameters: [...d.parameters, rec] })
  pick.value = { node: '', parameter: '', name: '' }
  error.value = null
}
function removeExposed(name: string) {
  const d = def.value
  if (d) workflow.updateDef(props.defId, { parameters: d.parameters.filter((p) => p.name !== name) })
}
</script>

<template>
  <div v-if="def" class="sp">
    <p v-if="def.source" class="muted small">Copy of composite {{ def.source.composite }}@{{ def.source.version }}. Edits change this workflow's copy only.</p>
    <p class="muted small">Used by {{ uses }} instance{{ uses === 1 ? '' : 's' }}; edits apply to all of them.</p>
    <label class="f">Name <input :value="def.name" @change="setField('name', ($event.target as HTMLInputElement).value)" /></label>
    <label class="f">Description <textarea :value="def.description" rows="2" @change="setField('description', ($event.target as HTMLTextAreaElement).value)" /></label>
    <div class="two">
      <label class="f">Category <input :value="def.category" @change="setField('category', ($event.target as HTMLInputElement).value)" /></label>
      <label class="f">Version <input :value="def.version" class="mono" @change="setField('version', ($event.target as HTMLInputElement).value)" /></label>
    </div>

    <h4>Interface</h4>
    <PortEditor :ports="def.interface" :allowed="ALL" :conflicts="conflicts" :busy="busy" @apply="applyPorts" @cancel="conflicts = null" />

    <h4>Exposed parameters</h4>
    <p v-if="!def.parameters.length" class="muted small">None. Exposed parameters are set on each instance and override the inner node's value.</p>
    <ul class="exp">
      <li v-for="p in def.parameters" :key="p.name">
        <span class="mono">{{ p.name }}</span> <span class="muted">= {{ p.node }}.{{ p.parameter }}</span>
        <button class="x" title="Stop exposing" @click="removeExposed(p.name)">x</button>
      </li>
    </ul>
    <div class="two">
      <select v-model="pick.node" @change="pick.parameter = ''; pick.name = ''">
        <option value="">node</option>
        <option v-for="n in inner" :key="n.id" :value="n.id">{{ n.title || n.id }}</option>
      </select>
      <select v-model="pick.parameter" :disabled="!pickParams.length">
        <option value="">parameter</option>
        <option v-for="p in pickParams" :key="p.name" :value="p.name">{{ p.display_name || p.name }}</option>
      </select>
    </div>
    <div class="two">
      <input v-model="pick.name" class="mono" placeholder="exposed name" />
      <button :disabled="!pick.node || !pick.parameter" @click="addExposed">Expose</button>
    </div>
    <p v-if="error" class="err small">{{ error }}</p>
  </div>
  <p v-else class="err">Subgraph definition '{{ defId }}' is missing.</p>
</template>

<style scoped>
h4 { margin: 14px 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
.f { display: flex; flex-direction: column; gap: 3px; margin: 6px 0; color: var(--muted); }
.f input, .f textarea { color: var(--text); width: 100%; }
.two { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin: 4px 0; }
.small { font-size: 11px; }
.err { color: var(--error); }
.exp { list-style: none; padding: 0; margin: 4px 0; }
.exp li { display: flex; gap: 6px; align-items: center; padding: 2px 0; }
.x { margin-left: auto; padding: 0 6px; font-size: 11px; }
</style>
