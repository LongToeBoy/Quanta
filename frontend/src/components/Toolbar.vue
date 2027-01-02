<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { useWorkflow } from '../stores/workflow'
import { useRuntime } from '../stores/runtime'
import TrustDialog from './TrustDialog.vue'
import AutoOffDialog from './AutoOffDialog.vue'
import { hasAutoNode } from '../editor/autorun'
import { useCatalog } from '../stores/catalog'

const props = defineProps<{ view: 'editor' | 'dashboard' }>()
const emit = defineEmits<{ loaded: [] ; issues: []; extensions: []; view: [v: 'editor' | 'dashboard'] }>()
const workflow = useWorkflow()
const runtime = useRuntime()
const catalog = useCatalog()
const files = ref<{ name: string; title?: string; error?: string }[]>([])
const saveName = ref('')
const mode = ref('')
const until = ref('')
const maxActivations = ref<number | null>(null)
const busy = ref(false)
const message = ref<string | null>(null)

const errors = computed(() => workflow.report.issues.filter((i) => i.severity === 'error').length)
const warnings = computed(() => workflow.report.issues.filter((i) => i.severity === 'warning').length)
const running = computed(() => runtime.status === 'running' || runtime.status === 'starting')

async function refresh() {
  try { files.value = await api.workflows() } catch (e: any) { message.value = e.message }
}
onMounted(refresh)

async function open(name: string) {
  if (!name) return
  if (workflow.dirty && !confirm('Discard unsaved changes?')) return
  try {
    await workflow.open(name)
    runtime.reset()
    saveName.value = name
    emit('loaded')
  } catch (e: any) { message.value = e.message }
}

function newWf() {
  if (workflow.dirty && !confirm('Discard unsaved changes?')) return
  workflow.newWorkflow()
  runtime.reset()
  saveName.value = ''
}

async function save() {
  if (busy.value) return
  const name = saveName.value.trim() || workflow.meta.id
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(name)) { message.value = 'Use letters, digits, dot, dash or underscore for the file name.'; return }
  busy.value = true
  try {
    await workflow.save(name)
    saveName.value = name
    message.value = `Saved ${name}.json`
    await refresh()
  } catch (e: any) { message.value = e.message } finally { busy.value = false }
}

async function saveAs() {
  const name = prompt('Save as (file name)', saveName.value.trim() || workflow.meta.id)?.trim()
  if (!name) return
  saveName.value = name
  await save()
}

async function run() {
  const options: Record<string, unknown> = {}
  if (mode.value) options.mode = mode.value
  if (until.value) options.until = until.value
  if (maxActivations.value) options.max_activations = maxActivations.value
  const doc = workflow.toDoc()
  if (!hasAutoNode(doc, (t) => !!catalog.byId.get(t)?.flags.source)) { idleFor.value = options; return }
  await start(doc, options)
}
async function start(doc: ReturnType<typeof workflow.toDoc>, options: Record<string, unknown>) {
  const err = await runtime.run(doc, options)
  if (Array.isArray(err?.untrusted) && err.untrusted.length) trustFor.value = options
}
const idleFor = ref<Record<string, unknown> | null>(null)
async function runAnyway() {
  const options = idleFor.value
  idleFor.value = null
  if (options) await start(workflow.toDoc(), options)
}
const trustFor = ref<Record<string, unknown> | null>(null)
async function trusted() {
  const options = trustFor.value
  trustFor.value = null
  if (options) await runtime.run(workflow.toDoc(), options)
}

defineExpose({ files, refresh, open, newWf, save, saveAs })

function statusText() {
  const s = runtime.status
  if (s === 'idle') return ''
  if (s === 'running' || s === 'starting') return `${s}${runtime.mode ? ` (${runtime.mode})` : ''}`
  const d = runtime.duration != null ? `, ${runtime.duration.toFixed(2)} s` : ''
  return `${s}${runtime.reason ? `: ${runtime.reason}` : ''}${runtime.status !== 'error' ? ` (${runtime.activations} activations${d})` : ''}`
}
</script>

<template>
  <div class="toolbar">
    <select :value="workflow.fileName" @change="open(($event.target as HTMLSelectElement).value)" @focus="refresh">
      <option value="">Open workflow</option>
      <option v-for="f in files" :key="f.name" :value="f.name" :disabled="!!f.error" :title="f.error || f.title">{{ f.name }}{{ f.error ? ' (broken)' : '' }}</option>
    </select>
    <button @click="newWf">New</button>
    <input v-model="saveName" class="name" placeholder="file name" @keydown.enter="save" />
    <button :disabled="busy" @click="save">Save{{ workflow.dirty ? '*' : '' }}</button>

    <span class="sep" />
    <div class="views">
      <button :class="{ on: props.view === 'editor' }" @click="emit('view', 'editor')">Editor</button>
      <button :class="{ on: props.view === 'dashboard' }" @click="emit('view', 'dashboard')">Dashboard</button>
    </div>
    <span class="sep" />
    <label>Mode
      <select v-model="mode" :disabled="running">
        <option value="">workflow default</option>
        <option value="deterministic">deterministic</option>
        <option value="realtime">realtime</option>
      </select>
    </label>
    <label>Until
      <select v-model="until" :disabled="running">
        <option value="">quiescent</option>
        <option value="cancelled">cancelled</option>
      </select>
    </label>
    <label title="Stop the run after this many activations">Max
      <input v-model.number="maxActivations" type="number" min="1" class="num" :disabled="running" placeholder="none" />
    </label>
    <button v-if="!running" class="primary" :disabled="errors > 0" :title="errors ? 'Fix the validation errors first' : 'Run'" @click="run">Run</button>
    <button v-else class="danger" @click="runtime.cancel()">Cancel</button>
    <span class="status" :class="`st-${runtime.status}`">{{ statusText() }}</span>

    <span class="grow" />
    <button @click="emit('extensions')">Extensions</button>
    <button class="issues" :class="{ bad: errors, warnish: !errors && warnings }" @click="emit('issues')">
      <template v-if="workflow.validating">checking</template>
      <template v-else-if="errors || warnings">{{ errors }} errors, {{ warnings }} warnings</template>
      <template v-else>valid</template>
    </button>
    <span class="dot" :class="{ on: runtime.connected }" :title="runtime.connected ? 'Connected to the engine' : 'Disconnected from the engine'" />
    <span v-if="message" class="msg" @click="message = null">{{ message }}</span>
    <AutoOffDialog v-if="idleFor" @close="idleFor = null" @run-anyway="runAnyway" />
    <TrustDialog v-if="trustFor" @trusted="trusted" @close="trustFor = null" />
  </div>
</template>

<style scoped>
.toolbar { display: flex; align-items: center; gap: 8px; padding: 6px 10px; background: var(--panel); border-bottom: 1px solid var(--border); flex-wrap: wrap; }
.name { width: 140px; }
.num { width: 70px; }
label { display: flex; align-items: center; gap: 4px; color: var(--muted); }
.sep { width: 1px; height: 20px; background: var(--border); }
.grow { flex: 1; }
.views { display: flex; }
.views button { border-radius: 0; }
.views button:first-child { border-radius: 4px 0 0 4px; }
.views button:last-child { border-radius: 0 4px 4px 0; margin-left: -1px; }
.views button.on { background: var(--accent); border-color: var(--accent); color: #fff; }
.status { color: var(--muted); max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.st-completed { color: var(--ok); }
.st-failed, .st-error { color: var(--error); }
.st-cancelled { color: var(--warn); }
.issues.bad { border-color: var(--error); color: var(--error); }
.issues.warnish { border-color: var(--warn); color: var(--warn); }
.dot { width: 9px; height: 9px; border-radius: 50%; background: var(--error); }
.dot.on { background: var(--ok); }
.msg { color: var(--muted); cursor: pointer; }
</style>
