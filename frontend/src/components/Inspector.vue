<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ParamDef } from '../types'
import { CONTROL_IN, useCatalog } from '../stores/catalog'
import { useWorkflow } from '../stores/workflow'
import { useRuntime } from '../stores/runtime'

const emit = defineEmits<{ focus: [id: string] }>()
const catalog = useCatalog()
const workflow = useWorkflow()
const runtime = useRuntime()

const inst = computed(() => workflow.instance(workflow.selected))
const def = computed(() => (inst.value ? catalog.byId.get(inst.value.type) : undefined))
const issues = computed(() => (inst.value ? workflow.issuesByNode.get(inst.value.id) ?? [] : workflow.report.issues))
const st = computed(() => (inst.value ? runtime.stats[inst.value.id] : undefined))
const pub = computed(() => (inst.value ? runtime.published[inst.value.id] : undefined))
const running = computed(() => runtime.status === 'running')
const triggerPorts = computed(() => [...CONTROL_IN, ...(def.value?.event_inputs ?? []).map((p) => p.name)])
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

function setParam(p: ParamDef, raw: unknown) {
  if (!inst.value) return
  let v: unknown = raw
  if (p.type === 'int') v = raw === '' ? undefined : parseInt(String(raw), 10)
  else if (p.type === 'float') v = raw === '' ? undefined : parseFloat(String(raw))
  else if (p.type === 'choice' && p.choices) v = p.choices.find((c) => String(c) === raw) ?? raw
  if (v === undefined || (typeof v === 'number' && Number.isNaN(v))) { workflow.resetParam(inst.value.id, p.name); return }
  workflow.setParam(inst.value.id, p.name, v)
  if (running.value && p.runtime_mutable) runtime.setParameter(inst.value.id, p.name, v)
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
    <!-- workflow -->
    <template v-if="!inst">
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
      <p class="muted mono small">{{ inst.id }} : {{ inst.type }}{{ def ? ` v${def.version}` : '' }}</p>
      <p v-if="def?.description" class="desc">{{ def.description }}</p>
      <p v-if="!def" class="err">This node type is not installed. It is kept in the workflow as a placeholder.</p>
      <label class="f">Title <input :value="inst.title ?? ''" :placeholder="def?.display_name" @input="inst.title = ($event.target as HTMLInputElement).value || undefined" /></label>
      <label class="row"><input type="checkbox" :checked="!!inst.disabled" @change="inst.disabled = ($event.target as HTMLInputElement).checked || undefined" /> Disabled</label>

      <ul v-if="issues.length" class="issues">
        <li v-for="(i, k) in issues" :key="k" :class="i.severity"><span class="code mono">{{ i.code }}</span> {{ i.message }}</li>
      </ul>

      <template v-if="def?.parameters.length">
        <h4>Parameters</h4>
        <div v-for="p in def.parameters" :key="p.name" class="f param" :title="p.description">
          <span class="pname">{{ p.display_name || p.name }}<span v-if="p.unit" class="muted"> ({{ p.unit }})</span>
            <span v-if="p.runtime_mutable" class="live" title="Can be changed while the workflow runs">live</span>
            <button v-if="isSet(p)" class="reset" title="Reset to default" @click="workflow.resetParam(inst.id, p.name)">reset</button>
          </span>
          <input v-if="p.type === 'bool'" type="checkbox" :checked="!!value(p)" @change="setParam(p, ($event.target as HTMLInputElement).checked)" />
          <select v-else-if="p.choices?.length" :value="String(value(p))" @change="setParam(p, ($event.target as HTMLSelectElement).value)">
            <option v-for="c in p.choices" :key="String(c)" :value="String(c)">{{ c }}</option>
          </select>
          <input v-else-if="p.type === 'int' || p.type === 'float'" type="number" :value="value(p) as number | undefined"
            :min="p.minimum ?? undefined" :max="p.maximum ?? undefined" :step="p.step ?? (p.type === 'int' ? 1 : 'any')"
            @change="setParam(p, ($event.target as HTMLInputElement).value)" />
          <input v-else :value="String(value(p) ?? '')" @change="setParam(p, ($event.target as HTMLInputElement).value)" />
        </div>
      </template>

      <details v-if="def" class="timing" :open="Object.keys(inst.timing ?? {}).length > 0">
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

      <template v-if="running">
        <h4>Trigger</h4>
        <div class="row">
          <select v-model="triggerPort">
            <option v-for="p in triggerPorts" :key="p" :value="p">{{ p }}</option>
          </select>
          <button class="primary" @click="runtime.sendEvent(inst.id, triggerPort)">Send event</button>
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

      <template v-if="runtime.displays[inst.id]">
        <h4>Output</h4>
        <pre class="out mono">{{ displayText(runtime.displays[inst.id]) }}</pre>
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
</style>
