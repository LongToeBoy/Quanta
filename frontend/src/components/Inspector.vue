<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Conflict, ParamDef, PortSpec } from '../types'
import { api } from '../api'
import { CONTROL_IN, SUBGRAPH, useCatalog } from '../stores/catalog'
import { useWorkflow } from '../stores/workflow'
import { useRuntime } from '../stores/runtime'
import ParamField from './ParamField.vue'
import PortEditor from './PortEditor.vue'
import SubgraphPanel from './SubgraphPanel.vue'
import VizView from './VizView.vue'
import { useDashboard } from '../stores/dashboard'

const emit = defineEmits<{ focus: [id: string] }>()
const catalog = useCatalog()
const workflow = useWorkflow()
const runtime = useRuntime()

const inst = computed(() => workflow.instance(workflow.selected))
const def = computed(() => (inst.value ? catalog.byId.get(inst.value.type) : undefined))
const issues = computed(() => (inst.value ? workflow.issuesByNode.get(inst.value.id) ?? [] : workflow.report.issues))
const key = computed(() => (inst.value ? workflow.flatId(inst.value.id) : ''))
const st = computed(() => (inst.value ? runtime.stats[key.value] : undefined))
const pub = computed(() => (inst.value ? runtime.published[key.value] : undefined))
const grp = computed(() => workflow.group(workflow.selected))
const isSub = computed(() => inst.value?.type === SUBGRAPH)
const subDef = computed(() => (isSub.value ? workflow.meta.subgraphs?.[inst.value!.subgraph ?? ''] : undefined))
const structural = computed(() => workflow.isStructural(inst.value))
const dash = useDashboard()
const pins = computed(() => (inst.value && !structural.value ? dash.offers(def.value) : []))

// ----- dynamic interface (e.g. Python Code) -----
const dynamic = computed(() => !structural.value && !!def.value?.dynamic_interface && Object.values(def.value.dynamic_interface).some(Boolean))
const currentPorts = computed<PortSpec[]>(() => inst.value?.interface ?? def.value?.default_interface ?? [])
const conflicts = ref<Conflict[] | null>(null)
const ifaceBusy = ref(false)
const ifaceError = ref<string | null>(null)
watch(() => workflow.selected, () => { conflicts.value = null; ifaceError.value = null })
async function applyPorts(ports: PortSpec[], disconnect: boolean) {
  if (!inst.value) return
  const id = inst.value.id
  ifaceBusy.value = true
  ifaceError.value = null
  try {
    const r = await api.editInterface(workflow.toDoc(), id, ports, disconnect ? 'disconnect' : 'reject', workflow.container)
    if (r.applied) {
      conflicts.value = null
      workflow.applyDoc(r.workflow)
      workflow.selected = id
    } else conflicts.value = r.conflicts
  } catch (e: any) { ifaceError.value = e.message } finally { ifaceBusy.value = false }
}
async function useTemplate() {
  if (!inst.value || !def.value) return
  const id = inst.value.id
  try {
    const r = await api.template(def.value.identifier, inst.value.interface ?? null)
    if (!r.parameters) return
    const overwrites = Object.keys(r.parameters).filter((k) => inst.value!.parameters[k] !== undefined)
    if (overwrites.length && !confirm(`Replace ${overwrites.join(', ')} with a template for the current ports?`)) return
    for (const [k, v] of Object.entries(r.parameters)) workflow.setParam(id, k, v)
  } catch (e: any) { ifaceError.value = e.message }
}

// ----- subgraph instance: exposed parameters -----
const exposed = computed(() => {
  const d = subDef.value
  if (!d) return []
  const inner = workflow.defNodes(inst.value!.subgraph!)
  return d.parameters.map((x) => {
    const n = (inner.length ? inner : d.nodes).find((m) => m.id === x.node)
    const pd = n ? catalog.byId.get(n.type)?.parameters.find((q) => q.name === x.parameter) : undefined
    const base: ParamDef = pd ?? { name: x.parameter, display_name: x.parameter, type: 'str', default: undefined, description: '' }
    const innerValue = n?.parameters?.[x.parameter]
    return { name: x.name, label: x.display_name || x.name, def: { ...base, default: innerValue ?? base.default, description: x.description || base.description } }
  })
})
const running = computed(() => runtime.status === 'running')
const triggerPorts = computed(() => [...CONTROL_IN, ...(inst.value ? workflow.portsOf(inst.value).event_inputs : []).map((p) => p.name)])
const triggerPort = ref('@exec')
watch(() => workflow.selected, () => { triggerPort.value = '@exec' })

const settingsTiming = computed(() => (workflow.meta.settings?.timing ?? {}) as Record<string, any>)
function setWorkflowMode(v: string) {
  const settings = { ...(workflow.meta.settings ?? {}) }
  const timing = { ...(settings.timing ?? {}) }
  if (v) timing.mode = v
  else delete timing.mode
  if (Object.keys(timing).length) settings.timing = timing
  else delete settings.timing
  workflow.meta.settings = settings
}

function value(p: ParamDef) {
  const v = inst.value?.parameters?.[p.name]
  return v === undefined ? p.default : v
}
function isSet(p: ParamDef) { return inst.value?.parameters?.[p.name] !== undefined }

function setParam(p: ParamDef, v: unknown) {
  if (!inst.value) return
  workflow.setParam(inst.value.id, p.name, v)
  if (running.value && p.runtime_mutable) runtime.setParameter(key.value, p.name, v)
}

function timing(key: string) { return (inst.value?.timing ?? {})[key] as any }
function setTiming(key: string, raw: string, numeric = false) {
  if (!inst.value) return
  workflow.setTiming(inst.value.id, key, numeric ? (raw === '' ? undefined : parseInt(raw, 10) || undefined) : raw || undefined)
}
const autoDefault = computed(() => {
  const f = def.value?.flags
  if (!f) return ''
  if (f.source) return 'source'
  if (f.auto) return f.auto
  if (def.value!.event_inputs.length) return 'never'
  return def.value!.inputs.length ? 'all_new' : 'once'
})
const busyDefault = 'queue'

function fmt(v: unknown, digits = 3) {
  if (v == null) return '-'
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : v.toFixed(digits)
  return String(v)
}
function ms(v: number | null | undefined) { return v == null ? '-' : `${(v * 1000).toFixed(1)} ms` }
function metaText(m: any) {
  if (!m || typeof m !== 'object') return String(m)
  const parts = [`seq ${m.seq}`]
  if (m.domain != null) parts.push(`${m.domain}`)
  if (m.tick != null) parts.push(`tick ${m.tick}`)
  if (m.time != null) parts.push(`t ${fmt(m.time)}`)
  return parts.join(', ')
}
function portText(v: any) {
  if (!v || typeof v !== 'object') return String(v)
  const pv = v.preview?.text ?? (v.preview ? JSON.stringify(v.preview) : v.python_type ?? '')
  return v.meta ? `${pv}  [${metaText(v.meta)}]` : pv
}
function displayText(d: { kind: string; data: any }) {
  if (d.kind === 'text') return String(d.data?.text ?? '')
  try { return JSON.stringify(d.data, null, 2) } catch { return String(d.data) }
}
</script>

<template>
  <div class="insp">
    <!-- visual group -->
    <template v-if="grp">
      <h3>Group</h3>
      <p class="muted small">Groups only arrange the canvas; they do not change how the workflow runs.</p>
      <label class="f">Name <input :value="grp.name" @input="workflow.updateGroup(workflow.selected!, { name: ($event.target as HTMLInputElement).value })" /></label>
      <label class="f">Color <input type="color" :value="grp.color" @input="workflow.updateGroup(workflow.selected!, { color: ($event.target as HTMLInputElement).value })" /></label>
      <p class="muted small">{{ grp.nodes.length }} node(s). Drag the header to move them together; drag the corner to resize.</p>
      <div class="actions"><button @click="workflow.removeGroup(workflow.selected!)">Ungroup</button></div>
    </template>

    <!-- open subgraph definition -->
    <template v-else-if="!inst && workflow.container">
      <h3>Subgraph: {{ workflow.containerDef?.name }}</h3>
      <p class="muted mono small">{{ workflow.container }}</p>
      <div class="row"><button @click="workflow.exitTo(workflow.path.length - 1)">Back to parent</button></div>
      <SubgraphPanel :def-id="workflow.container" />
      <h4>Validation</h4>
      <p v-if="!workflow.issuesByNode.size" class="muted">No issues inside this subgraph.</p>
      <ul class="issues">
        <template v-for="[n, list] in workflow.issuesByNode" :key="n">
          <li v-for="(i, k) in list" :key="k" :class="i.severity" @click="emit('focus', n)">
            <span class="code mono">{{ i.code }}</span> {{ i.message }} <span class="muted"> ({{ n }})</span>
          </li>
        </template>
      </ul>
    </template>

    <!-- workflow -->
    <template v-else-if="!inst">
      <h3>Workflow</h3>
      <label class="f">Name <input v-model="workflow.meta.name" /></label>
      <label class="f">Id <input v-model="workflow.meta.id" class="mono" /></label>
      <label class="f">Description <textarea v-model="workflow.meta.description" rows="3" /></label>
      <label class="f">Run mode
        <select :value="settingsTiming.mode ?? ''" @change="setWorkflowMode(($event.target as HTMLSelectElement).value)">
          <option value="">auto: deterministic unless a realtime source is present</option>
          <option value="deterministic">deterministic</option>
          <option value="realtime">realtime</option>
        </select>
      </label>
      <h4>Validation</h4>
      <p v-if="!issues.length" class="muted">No issues.</p>
      <ul class="issues">
        <li v-for="(i, k) in issues" :key="k" :class="i.severity" @click="i.node && emit('focus', i.node)">
          <span class="code mono">{{ i.code }}</span> {{ i.message }}
          <span v-if="i.node" class="muted"> ({{ i.node }})</span>
        </li>
      </ul>
      <p class="muted small">Select a node to edit it. Extensions run unsandboxed Python with your permissions; only load extensions you trust.</p>
    </template>

    <!-- node -->
    <template v-else>
      <h3>{{ inst.title || def?.display_name || inst.type }}</h3>
      <p class="muted mono small">{{ inst.id }} : {{ isSub ? `subgraph ${inst.subgraph}` : inst.type }}{{ def && !structural ? ` v${def.version}` : '' }}</p>
      <p v-if="def?.description" class="desc">{{ def.description }}</p>
      <p v-if="!def && !isSub" class="err">This node type is not installed. It is kept in the workflow as a placeholder.</p>
      <label class="f">Title <input :value="inst.title ?? ''" :placeholder="def?.display_name" @input="inst.title = ($event.target as HTMLInputElement).value || undefined" /></label>
      <label class="row"><input type="checkbox" :checked="!!inst.disabled" @change="inst.disabled = ($event.target as HTMLInputElement).checked || undefined" /> Disabled</label>

      <ul v-if="issues.length" class="issues">
        <li v-for="(i, k) in issues" :key="k" :class="i.severity"><span class="code mono">{{ i.code }}</span> {{ i.message }}</li>
      </ul>

      <template v-if="isSub">
        <div class="row">
          <button class="primary" @click="workflow.enter(inst.id)">Open subgraph</button>
        </div>
        <template v-if="exposed.length">
          <h4>Parameters</h4>
          <ParamField v-for="x in exposed" :key="x.name" :param="x.def" :label="x.label"
            :value="inst.parameters[x.name] === undefined ? x.def.default : inst.parameters[x.name]" :is-set="inst.parameters[x.name] !== undefined"
            @set="(v) => workflow.setParam(inst!.id, x.name, v)" @reset="workflow.resetParam(inst!.id, x.name)" />
        </template>
        <h4>Definition</h4>
        <SubgraphPanel :def-id="inst.subgraph ?? ''" />
      </template>

      <template v-if="def?.parameters.length && !structural">
        <h4>Parameters</h4>
        <template v-for="p in def.parameters" :key="p.name">
          <p v-if="p.control === 'code' && def.flags.executes_code" class="warn small">Runs as Python with your permissions; it is not sandboxed.</p>
          <ParamField :param="p" :value="value(p)" :is-set="isSet(p)"
            @set="(v) => setParam(p, v)" @reset="workflow.resetParam(inst!.id, p.name)" />
        </template>
      </template>

      <template v-if="dynamic">
        <h4>Ports</h4>
        <PortEditor :ports="currentPorts" :allowed="def!.dynamic_interface!" :conflicts="conflicts" :busy="ifaceBusy || running"
          @apply="applyPorts" @cancel="conflicts = null" />
        <p v-if="running" class="muted small">Stop the run to change ports.</p>
        <div v-if="def!.has_template" class="row"><button title="Fill the code with a skeleton matching the current ports" @click="useTemplate">Generate template</button></div>
        <p v-if="ifaceError" class="err small">{{ ifaceError }}</p>
      </template>

      <details v-if="def && !structural" class="timing" :open="Object.keys(inst.timing ?? {}).length > 0">
        <summary>Timing</summary>
        <label class="f">Automatic execution
          <select :value="timing('auto') ?? ''" @change="setTiming('auto', ($event.target as HTMLSelectElement).value)">
            <option value="">node default ({{ autoDefault }})</option>
            <option value="all_new">all_new: every required input updated</option>
            <option value="any_new">any_new: any input updated</option>
            <option value="once">once: at run start</option>
            <option value="never">never: only on trigger</option>
          </select>
        </label>
        <p class="muted small">A connected @exec always takes over from automatic execution.</p>
        <label class="f">When busy
          <select :value="timing('busy') ?? ''" @change="setTiming('busy', ($event.target as HTMLSelectElement).value)">
            <option value="">default ({{ busyDefault }})</option>
            <option value="queue">queue: bounded queue, backpressure when full</option>
            <option value="drop">drop: ignore triggers while busy</option>
            <option value="latest">latest: keep only the newest pending trigger</option>
            <option value="parallel" :disabled="!def.flags.concurrent_safe">parallel{{ def.flags.concurrent_safe ? '' : ' (node is not concurrent-safe)' }}</option>
          </select>
        </label>
        <label v-if="(timing('busy') ?? 'queue') === 'queue'" class="f">Queue size
          <input type="number" min="1" :value="timing('queue_size') ?? ''" placeholder="16" @change="setTiming('queue_size', ($event.target as HTMLInputElement).value, true)" />
        </label>
        <label v-if="timing('busy') === 'parallel'" class="f">Max parallel
          <input type="number" min="1" :value="timing('max_parallel') ?? ''" placeholder="1" @change="setTiming('max_parallel', ($event.target as HTMLInputElement).value, true)" />
        </label>
        <p class="flags small muted">
          <span v-for="k in ['stateful', 'deterministic', 'concurrent_safe', 'state_boundary', 'source', 'side_effects']" :key="k" :class="{ on: def.flags[k] }">{{ k }}</span>
          <span v-if="def.flags.time_domain" class="on">time: {{ def.flags.time_domain }}</span>
        </p>
      </details>

      <template v-if="running && !structural">
        <h4>Trigger</h4>
        <div class="row">
          <select v-model="triggerPort">
            <option v-for="p in triggerPorts" :key="p" :value="p">{{ p }}</option>
          </select>
          <button class="primary" @click="runtime.sendEvent(key, triggerPort)">Send event</button>
        </div>
      </template>

      <details v-if="st" class="rt" open>
        <summary>Runtime</summary>
        <table class="stats mono">
          <tbody>
            <tr><td>state</td><td>{{ st.state }}</td></tr>
            <tr v-if="st.reason"><td>reason</td><td>{{ st.reason }}</td></tr>
            <tr><td>executions</td><td>{{ st.executions }}<span v-if="st.failures" class="err"> ({{ st.failures }} failed)</span></td></tr>
            <tr><td>rate</td><td>{{ st.rate == null ? '-' : `${fmt(st.rate, 2)}/s` }}</td></tr>
            <tr><td>duration</td><td>{{ ms(st.last_duration) }} last, {{ fmt(st.total_duration, 3) }} s total</td></tr>
            <tr><td>latency</td><td>{{ ms(st.latency) }}</td></tr>
            <tr><td>queue</td><td>{{ st.queue_depth }} now, {{ st.queue_max }} max</td></tr>
            <tr :class="{ warn: st.dropped }"><td>dropped</td><td>{{ st.dropped }}</td></tr>
            <tr :class="{ warn: st.not_ready }"><td>not ready</td><td>{{ st.not_ready }}</td></tr>
            <tr><td>superseded</td><td>{{ st.superseded }}</td></tr>
            <tr :class="{ warn: st.domain_crossings }"><td>domain crossings</td><td>{{ st.domain_crossings }}</td></tr>
            <tr v-for="(v, k) in st.counters" :key="k"><td>{{ k }}</td><td>{{ v }}</td></tr>
            <tr v-if="pub"><td>last publish</td><td>{{ metaText(pub) }}</td></tr>
          </tbody>
        </table>
        <template v-if="Object.keys(st.inputs ?? {}).length">
          <h5>Latched inputs</h5>
          <table class="stats mono">
            <tbody><tr v-for="(m, k) in st.inputs" :key="k" :title="m?.python_type"><td>{{ k }}</td><td>{{ portText(m) }}</td></tr></tbody>
          </table>
        </template>
        <template v-if="Object.keys(st.outputs ?? {}).length">
          <h5>Outputs</h5>
          <table class="stats mono">
            <tbody><tr v-for="(m, k) in st.outputs" :key="k" :title="m?.python_type"><td>{{ k }}</td><td>{{ portText(m) }}</td></tr></tbody>
          </table>
        </template>
        <pre v-if="st.traceback" class="tb mono">{{ st.traceback }}</pre>
      </details>

      <template v-if="runtime.displays[key]">
        <h4>Output</h4>
        <VizView v-if="runtime.displays[key].kind !== 'text' && typeof runtime.displays[key].data === 'object'" class="out-viz" :display="runtime.displays[key]" compact />
        <pre v-else class="out mono">{{ displayText(runtime.displays[key]) }}</pre>
      </template>

      <template v-if="pins.length">
        <h4>Dashboard</h4>
        <div class="pins">
          <button v-for="o in pins" :key="o.kind + (o.parameter ?? '')" :disabled="dash.pinned(key, o.kind, o.parameter)"
            @click="dash.pin(key, o.kind, o.parameter)">{{ dash.pinned(key, o.kind, o.parameter) ? `Pinned ${o.label}` : `Pin ${o.label}` }}</button>
        </div>
      </template>

      <div class="actions"><button class="danger" @click="workflow.removeNode(inst.id)">Delete node</button></div>
    </template>
  </div>
</template>

<style scoped>
.insp { padding: 10px 12px; }
h3 { margin: 0 0 2px; font-size: 15px; }
h4 { margin: 14px 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
h5 { margin: 8px 0 4px; font-size: 11px; color: var(--muted); }
.small { font-size: 11px; }
.desc { margin: 6px 0; }
.pins { display: flex; flex-wrap: wrap; gap: 4px; }
.out-viz { margin: 4px 0; }
.f { display: flex; flex-direction: column; gap: 3px; margin: 6px 0; color: var(--muted); }
.f input:not([type=checkbox]), .f select, .f textarea { color: var(--text); width: 100%; }
.f input[type=checkbox] { align-self: flex-start; }
.row { display: flex; align-items: center; gap: 6px; margin: 6px 0; }
.param .pname { display: flex; align-items: center; gap: 6px; }
.live { font-size: 10px; color: var(--ok); border: 1px solid var(--ok); border-radius: 3px; padding: 0 3px; }
.reset { margin-left: auto; font-size: 10px; padding: 0 5px; }
.issues { list-style: none; padding: 0; margin: 4px 0; }
.issues li { padding: 4px 6px; border-left: 3px solid var(--warn); margin-bottom: 4px; background: var(--panel-2); cursor: default; }
.issues li.error { border-left-color: var(--error); }
.issues li .code { color: var(--muted); }
.timing, .rt { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 4px; }
.flags span { margin-right: 6px; text-decoration: line-through; opacity: .6; }
.flags span.on { text-decoration: none; opacity: 1; color: var(--control); }
.stats { width: 100%; border-collapse: collapse; }
.stats td { padding: 2px 4px; border-bottom: 1px solid var(--border); vertical-align: top; }
.stats td:first-child { color: var(--muted); width: 45%; }
.stats tr.warn td:last-child { color: var(--warn); }
.tb, .out { background: var(--bg); padding: 6px; border-radius: 4px; max-height: 240px; overflow: auto; white-space: pre-wrap; }
.tb { color: var(--error); }
.actions { margin-top: 16px; }
.warn { color: var(--warn); }
.err { color: var(--error); }
</style>
