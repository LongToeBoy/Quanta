<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Handle, Position, useVueFlow } from '@vue-flow/core'
import type { NodeProps } from '@vue-flow/core'
import type { NodeInstance } from '../types'
import { CONTROL_IN, CONTROL_OUT, SUBGRAPH, useCatalog } from '../stores/catalog'
import { useWorkflow } from '../stores/workflow'
import { useRuntime } from '../stores/runtime'
import VizView from './VizView.vue'
import ControlWidget from './ControlWidget.vue'
import QuickParams from './QuickParams.vue'

const props = defineProps<NodeProps<{ inst: NodeInstance }>>()
const catalog = useCatalog()
const workflow = useWorkflow()
const runtime = useRuntime()
const { updateNodeInternals } = useVueFlow()

const inst = computed(() => props.data.inst)
const def = computed(() => catalog.byId.get(inst.value.type))
const ports = computed(() => workflow.portsOf(inst.value))
const isSub = computed(() => inst.value.type === SUBGRAPH)
const subDef = computed(() => isSub.value ? workflow.meta.subgraphs?.[inst.value.subgraph ?? ''] : undefined)
const structural = computed(() => workflow.isStructural(inst.value))
const key = computed(() => workflow.flatId(props.id))
watch(() => JSON.stringify(ports.value), async () => { await nextTick(); updateNodeInternals([props.id]) })
const connected = computed(() => workflow.connectedPorts(props.id))
const showTiming = ref(false)

interface Port { name: string; label: string; kind: 'data' | 'event' | 'control'; color?: string; title: string; optional?: boolean }

// Generic ports ("$T") show the type validation resolved for this instance.
function resolved(side: 'in' | 'out', p: { name: string; type?: string }): string | undefined {
  return workflow.report.port_types?.[key.value]?.[`${side}:${p.name}`] ?? p.type
}
function typeLabel(side: 'in' | 'out', p: { name: string; type?: string }): string {
  const t = resolved(side, p) ?? ''
  const name = catalog.typeById.get(t)?.display_name ?? t
  return p.type?.startsWith('$') ? `${name} (${p.type})` : name
}
const dataIn = computed<Port[]>(() => ports.value.inputs.map((p) => ({
  name: p.name, label: p.display_name || p.name, kind: 'data', color: catalog.color(resolved('in', p)), optional: p.optional,
  title: `${p.name}: ${typeLabel('in', p)}${p.optional ? ' (optional)' : ''}${p.description ? `\n${p.description}` : ''}`,
})))
const dataOut = computed<Port[]>(() => ports.value.outputs.map((p) => ({
  name: p.name, label: p.display_name || p.name, kind: 'data', color: catalog.color(resolved('out', p)),
  title: `${p.name}: ${typeLabel('out', p)}${p.description ? `\n${p.description}` : ''}`,
})))
const hiddenControls = computed(() => {
  if (structural.value) return 0
  const all = [...CONTROL_IN.map((n) => `in:${n}`), ...CONTROL_OUT.map((n) => `out:${n}`)]
  return all.filter((k) => !connected.value.has(k)).length
})
function controls(names: string[], side: 'in' | 'out'): Port[] {
  const descs = side === 'in' ? def.value?.control_inputs : def.value?.control_outputs
  if (structural.value) return []
  return names
    .filter((n) => showTiming.value || connected.value.has(`${side}:${n}`))
    .map((n) => ({ name: n, label: n, kind: 'control', title: descs?.find((d) => d.name === n)?.description ?? n }))
}
const eventIn = computed<Port[]>(() => [
  ...controls(CONTROL_IN, 'in'),
  ...ports.value.event_inputs.map((p) => ({ name: p.name, label: p.display_name || p.name, kind: 'event' as const, title: p.description || `event input ${p.name}` })),
])
const eventOut = computed<Port[]>(() => [
  ...ports.value.event_outputs.map((p) => ({ name: p.name, label: p.display_name || p.name, kind: 'event' as const, title: p.description || `event output ${p.name}` })),
  ...controls(CONTROL_OUT, 'out'),
])
function rows(left: Port[], right: Port[]) {
  return Array.from({ length: Math.max(left.length, right.length) }, (_, i) => ({ l: left[i], r: right[i] }))
}
const eventRows = computed(() => rows(eventIn.value, eventOut.value))
const dataRows = computed(() => rows(dataIn.value, dataOut.value))

const RANK = ['failed', 'running', 'waiting', 'cancelled', 'completed', 'done']
/** Runtime keys of the nodes inside this subgraph instance (flattened ids). */
function innerKeys(): string[] {
  const pre = `${key.value}/`
  return Object.keys(runtime.stats).concat(Object.keys(runtime.states)).filter((k, i, a) => k.startsWith(pre) && a.indexOf(k) === i)
}
const state = computed(() => {
  if (!isSub.value) return runtime.states[key.value]?.state ?? (inst.value.disabled ? 'disabled' : '')
  const all = innerKeys().map((k) => runtime.states[k]?.state ?? runtime.stats[k]?.state).filter(Boolean) as string[]
  if (!all.length) return inst.value.disabled ? 'disabled' : ''
  return [...all].sort((a, b) => (RANK.indexOf(a) + 99) % 99 - (RANK.indexOf(b) + 99) % 99)[0]
})
const st = computed(() => {
  if (!isSub.value) return runtime.stats[key.value]
  const parts = innerKeys().map((k) => runtime.stats[k]).filter(Boolean)
  if (!parts.length) return undefined
  return {
    executions: parts.reduce((a, s) => a + s.executions, 0), failures: parts.reduce((a, s) => a + s.failures, 0),
    rate: null as number | null, queue_depth: parts.reduce((a, s) => a + s.queue_depth, 0),
    queue_max: Math.max(...parts.map((s) => s.queue_max)), dropped: parts.reduce((a, s) => a + s.dropped, 0), nodes: parts.length,
  }
})
const issues = computed(() => workflow.issuesByNode.get(props.id) ?? [])
const errors = computed(() => issues.value.filter((i) => i.severity === 'error'))
const display = computed(() => runtime.displays[key.value])
const widget = computed(() => (!structural.value && def.value?.widget ? def.value : undefined))
const WIDE = new Set(['plot', 'bars', 'candles', 'heatmap', 'image', 'table'])
const rich = computed(() => !!display.value && !widget.value && display.value.kind !== 'text' && display.value.kind !== 'error' && typeof display.value.data === 'object')
const wide = computed(() => rich.value && WIDE.has(display.value!.kind))
const enlarged = ref(false)
const prog = computed(() => runtime.progress[key.value])
const title = computed(() => inst.value.title || subDef.value?.name || def.value?.display_name || inst.value.type)
const missing = computed(() => isSub.value ? !subDef.value : !def.value)
const timingSet = computed(() => Object.keys(inst.value.timing ?? {}).length > 0)
const autoOn = computed(() => runtime.active() && key.value in runtime.autoRun ? runtime.autoRun[key.value] : inst.value.auto_run === true)
const autoTitle = computed(() => `Automatic execution: ${autoOn.value ? 'on' : 'off'} (off does not stop it reacting to upstream data, @exec and @publish)`)

function toggleAuto() {
  const next = !autoOn.value
  workflow.setAutoRun(props.id, next)
  if (runtime.active()) void runtime.setAutoRun(key.value, next)
}

const displayEl = ref<HTMLElement | null>(null)
const overflowing = ref(false)
function measure() {
  const el = displayEl.value
  overflowing.value = !!el && (el.scrollHeight > el.clientHeight || el.scrollWidth > el.clientWidth)
}
watch(display, async () => { await nextTick(); measure() })

async function toggleTiming() {
  showTiming.value = !showTiming.value
  await nextTick()
  updateNodeInternals([props.id])
}

function fmtRate(r: number | null | undefined) {
  if (r == null) return ''
  return r >= 10 ? `${r.toFixed(0)}/s` : `${r.toFixed(2)}/s`
}
function displayText(d: { kind: string; data: any }) {
  if (d.kind === 'text') return String(d.data?.text ?? '')
  try { return JSON.stringify(d.data, null, 1) } catch { return String(d.data) }
}
</script>

<template>
  <div class="qn" :class="[state && `s-${state}`, { selected: props.selected, missing, disabled: inst.disabled, sub: isSub, wide }]" @dblclick.stop="isSub && workflow.enter(props.id)">
    <div class="qn-head">
      <span class="qn-title" :title="`${inst.id} (${inst.type})`">{{ title }}</span>
      <span v-if="errors.length" class="qn-issue" :title="errors.map((i) => i.message).join('\n')">{{ errors.length }}</span>
      <span v-else-if="issues.length" class="qn-issue warn" :title="issues.map((i) => i.message).join('\n')">{{ issues.length }}</span>
      <span v-if="isSub" class="qn-badge" title="Subgraph: double-click to open">sub</span>
      <span v-if="state" class="qn-state" :title="runtime.states[key]?.reason || runtime.states[key]?.error || state">{{ state }}</span>
      <button v-if="!structural && !missing" class="qn-auto nodrag" :class="{ on: autoOn }" :title="autoTitle" :aria-pressed="autoOn"
        aria-label="Automatic execution" @click.stop="toggleAuto" @dblclick.stop>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v8" /><path d="M6.6 6.6a7.5 7.5 0 1 0 10.8 0" /></svg>
      </button>
    </div>
    <div v-if="missing && isSub" class="qn-missing">Missing subgraph definition<br /><span class="mono">{{ inst.subgraph }}</span></div>
    <div v-else-if="missing" class="qn-missing">Missing node type<br /><span class="mono">{{ inst.type }}</span></div>

    <div v-for="(row, i) in eventRows" :key="`e${i}`" class="qn-row ev">
      <div class="qn-cell l">
        <template v-if="row.l">
          <Handle :id="row.l.name" type="target" :position="Position.Left" :class="['h', `h-${row.l.kind}`]" :title="row.l.title" />
          <span :class="`lbl-${row.l.kind}`">{{ row.l.label }}</span>
        </template>
      </div>
      <div class="qn-cell r">
        <template v-if="row.r">
          <span :class="`lbl-${row.r.kind}`">{{ row.r.label }}</span>
          <Handle :id="row.r.name" type="source" :position="Position.Right" :class="['h', `h-${row.r.kind}`]" :title="row.r.title" />
        </template>
      </div>
    </div>

    <div v-for="(row, i) in dataRows" :key="`d${i}`" class="qn-row">
      <div class="qn-cell l">
        <template v-if="row.l">
          <Handle :id="row.l.name" type="target" :position="Position.Left" class="h h-data" :style="{ background: row.l.color }" :title="row.l.title" />
          <span :class="{ opt: row.l.optional }">{{ row.l.label }}</span>
        </template>
      </div>
      <div class="qn-cell r">
        <template v-if="row.r">
          <span>{{ row.r.label }}</span>
          <Handle :id="row.r.name" type="source" :position="Position.Right" class="h h-data" :style="{ background: row.r.color }" :title="row.r.title" />
        </template>
      </div>
    </div>

    <QuickParams v-if="!missing && (isSub || !structural)" :inst="inst" :is-sub="isSub" :run-key="key" />
    <div v-if="prog && prog.fraction != null" class="qn-progress"><div :style="{ width: `${Math.round(prog.fraction * 100)}%` }" /></div>
    <ControlWidget v-if="widget" :inst="inst" :def="widget" :run-key="key" :edit-id="props.id" compact />
    <div v-else-if="rich" class="qn-viz">
      <VizView :display="display!" compact />
      <button class="qn-enlarge nodrag" title="Enlarge" @click.stop="enlarged = true">+</button>
    </div>
    <pre v-else-if="display" ref="displayEl" class="qn-display mono nodrag" :class="{ nowheel: overflowing }" @pointerenter="measure">{{ displayText(display) }}</pre>
    <Teleport to="body">
      <div v-if="enlarged && display" class="qn-modal" @click.self="enlarged = false">
        <div class="qn-modal-box">
          <div class="qn-modal-head"><strong>{{ title }}</strong><button @click="enlarged = false">Close</button></div>
          <div class="qn-modal-body"><VizView :display="display" /></div>
        </div>
      </div>
    </Teleport>

    <div class="qn-foot">
      <button v-if="def && hiddenControls" class="qn-timing nodrag" :class="{ on: showTiming, set: timingSet }" @click.stop="toggleTiming">
        {{ showTiming ? 'hide timing' : 'timing' }}
      </button>
      <span v-if="st" class="qn-stats mono" :title="`${'nodes' in st ? `${st.nodes} inner nodes, ` : ''}executions ${st.executions}, failures ${st.failures}, queue ${st.queue_depth}/${st.queue_max}, dropped ${st.dropped}`">
        {{ st.executions }}x
        <template v-if="st.rate"> {{ fmtRate(st.rate) }}</template>
        <template v-if="st.queue_depth"> q{{ st.queue_depth }}</template>
        <span v-if="st.dropped" class="warn"> -{{ st.dropped }}</span>
        <span v-if="st.failures" class="err"> !{{ st.failures }}</span>
      </span>
    </div>
  </div>
</template>

<style scoped>
.qn {
  min-width: 150px; max-width: 260px; background: var(--panel); border: 1px solid var(--border);
  border-radius: 6px; font-size: 12px; box-shadow: 0 2px 6px #0006;
}
.qn.selected { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
.qn.missing { border-style: dashed; border-color: var(--error); }
.qn.disabled { opacity: .5; }
.qn.sub { border-width: 2px; border-style: double; }
.qn-badge { font-size: 9px; padding: 0 4px; border-radius: 3px; background: var(--accent); color: #fff; text-transform: uppercase; }
.err { color: var(--error); }
.qn.s-running { border-color: #42a5f5; }
.qn.s-failed { border-color: var(--error); }
.qn.s-completed .qn-state, .qn.s-done .qn-state { background: #2e5d32; }
.qn.s-failed .qn-state { background: #7a2a2a; }
.qn.s-running .qn-state { background: #1f4f80; }
.qn.s-cancelled .qn-state { background: #5d4a1e; }
.qn-head { display: flex; align-items: center; gap: 6px; padding: 5px 8px; background: var(--panel-2); border-radius: 6px 6px 0 0; }
.qn-title { font-weight: 600; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qn-state { font-size: 10px; padding: 0 5px; min-width: 9.5ch; box-sizing: content-box; text-align: center; border-radius: 3px; background: #3a3f4b; color: var(--text); }
.qn-issue { font-size: 10px; min-width: 16px; text-align: center; border-radius: 8px; background: var(--error); color: #fff; }
.qn-issue.warn { background: var(--warn); color: #222; }
.qn-missing { padding: 6px 8px; color: var(--error); }
.qn-row { display: flex; justify-content: space-between; min-height: 20px; }
.qn-row.ev { min-height: 18px; font-size: 11px; }
.qn-cell { position: relative; display: flex; align-items: center; padding: 0 10px; flex: 1; }
.qn-cell.r { justify-content: flex-end; }
.lbl-event { color: var(--event); }
.lbl-control { color: var(--control); font-family: ui-monospace, Consolas, monospace; }
.opt { color: var(--muted); font-style: italic; }
.h { width: 9px; height: 9px; border: 1px solid #0008; }
.h-data { border-radius: 50%; }
.h-event, .h-control { border-radius: 1px; width: 8px; height: 8px; }
.h-event.vue-flow__handle-left, .h-control.vue-flow__handle-left { transform: translate(-50%, -50%) rotate(45deg); }
.h-event.vue-flow__handle-right, .h-control.vue-flow__handle-right { transform: translate(50%, -50%) rotate(45deg); }
.h-event { background: var(--event); }
.h-control { background: var(--control); }
.qn-display {
  margin: 4px 8px; padding: 4px 6px; background: var(--bg); border-radius: 4px; max-height: 120px; overflow: auto; white-space: pre-wrap;
  user-select: text; cursor: text; overscroll-behavior: contain;
}
.qn-auto {
  flex: none; display: flex; align-items: center; justify-content: center; width: 20px; height: 20px; padding: 0; margin-right: -3px;
  border: none; border-radius: 50%; background: #0003; color: #8a8f98; cursor: pointer;
}
.qn-auto:hover { background: #0005; color: #b0b5bd; }
.qn-auto svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 2.6; stroke-linecap: round; }
.qn-auto.on { color: #3ddc84; background: radial-gradient(circle, #3ddc8433 0%, #3ddc8414 60%, transparent 72%); }
.qn-auto.on svg { filter: drop-shadow(0 0 3px #3ddc84aa); }
.qn-auto.on:hover { color: #5be69a; }
.qn.wide { min-width: 260px; max-width: 360px; width: 300px; }
.qn-viz { position: relative; margin: 4px 8px; }
.qn-enlarge { position: absolute; top: -2px; right: -4px; padding: 0 5px; font-size: 11px; border: none; background: transparent; color: var(--muted); }
.qn-enlarge:hover { color: var(--text); }
.qn-modal { position: fixed; inset: 0; background: #000a; z-index: 60; display: flex; align-items: center; justify-content: center; }
.qn-modal-box { width: min(1100px, 92vw); height: min(720px, 85vh); background: var(--panel); border: 1px solid var(--border); border-radius: 8px; display: flex; flex-direction: column; }
.qn-modal-head { display: flex; justify-content: space-between; align-items: center; padding: 6px 10px; background: var(--panel-2); border-radius: 8px 8px 0 0; }
.qn-modal-body { flex: 1; min-height: 0; padding: 10px; display: flex; flex-direction: column; font-size: 12px; }
.qn-progress { height: 3px; margin: 4px 8px; background: var(--bg); }
.qn-progress div { height: 100%; background: var(--accent); }
.qn-foot { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 2px 6px 4px; min-height: 6px; }
.qn-timing { font-size: 10px; padding: 0 6px; color: var(--muted); background: transparent; border-color: transparent; }
.qn-timing.on, .qn-timing:hover { color: var(--control); }
.qn-timing.set { color: var(--control); }
.qn-stats { font-size: 10px; color: var(--muted); margin-left: auto; font-variant-numeric: tabular-nums; }
</style>
