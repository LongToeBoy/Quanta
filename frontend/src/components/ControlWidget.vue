<script setup lang="ts">
/**
 * Draws the widget a node declares with `Node.widget` ({kind, parameter?, event, options?}).
 * While a run is active a change is sent to the node's `event` input (payload = the value) and
 * also written to the workflow, so the value is kept after the run; otherwise it only edits the
 * parameter. Generic: any extension node can declare a widget of these kinds.
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { NodeDef, NodeInstance } from '../types'
import { useRuntime } from '../stores/runtime'
import { useWorkflow } from '../stores/workflow'

const props = withDefaults(defineProps<{
  inst: NodeInstance; def: NodeDef; runKey: string; editId?: string | null; compact?: boolean
}>(), { editId: null, compact: false })
const runtime = useRuntime()
const workflow = useWorkflow()

const w = computed(() => props.def.widget!)
const running = computed(() => runtime.active() && !!runtime.runId)
function param(name: string): any {
  if (name in (props.inst.parameters ?? {})) return props.inst.parameters[name]
  return props.def.parameters.find((p) => p.name === name)?.default
}
const stored = computed(() => (w.value.parameter ? param(w.value.parameter) : undefined))
const shown = computed(() => {
  const d = runtime.displays[props.runKey]
  return running.value && d?.kind === 'control' && d.data && 'value' in d.data ? d.data.value : stored.value
})
const local = ref<any>(shown.value)
const dragging = ref(false)
watch(shown, (v) => { if (!dragging.value) local.value = v })

const label = computed(() => param('label') || props.inst.title || props.def.display_name)
const num = (v: unknown, d: number) => (typeof v === 'number' && Number.isFinite(v) ? v : d)
const lo = computed(() => num(param('minimum'), 0))
const hi = computed(() => num(param('maximum'), 1))
const step = computed(() => num(param('step'), 0))
const unit = computed(() => param('unit') || '')
const options = computed<string[]>(() => {
  const o = w.value.options ? param(w.value.options) : []
  if (Array.isArray(o)) return o.map(String)
  if (typeof o === 'string') {
    try { const j = JSON.parse(o); if (Array.isArray(j)) return j.map(String) } catch { /* comma list */ }
    return o.split(',').map((s) => s.trim()).filter(Boolean)
  }
  return []
})
const editable = computed(() => running.value || !!props.editId)
const pressCount = computed(() => {
  const d = runtime.displays[props.runKey]
  return d?.kind === 'control' ? d.data?.value ?? null : null
})

let timer: ReturnType<typeof setTimeout> | null = null
let pending: { v: any } | null = null
let lastSent = 0
const LIVE_MS = 50
function flushLive() {
  timer = null
  if (pending) { const v = pending.v; pending = null; lastSent = Date.now(); send(v, false) }
}
/** Throttled send for continuous gestures (about 20 per second, the last value always lands). */
function live(v: any) {
  local.value = v
  pending = { v }
  if (!running.value) return
  const wait = LIVE_MS - (Date.now() - lastSent)
  if (wait <= 0) flushLive()
  else if (!timer) timer = setTimeout(flushLive, wait)
}
function commit(v: any) {
  if (timer) { clearTimeout(timer); timer = null }
  pending = null
  local.value = v
  send(v, true)
}
function send(v: any, persist: boolean) {
  if (running.value) runtime.sendEvent(props.runKey, w.value.event, v)
  if (persist && props.editId && w.value.parameter) workflow.setParam(props.editId, w.value.parameter, v)
}
onBeforeUnmount(() => { if (timer) clearTimeout(timer) })

function snap(v: number) {
  let x = Math.min(hi.value, Math.max(lo.value, v))
  if (step.value > 0) x = lo.value + Math.round((x - lo.value) / step.value) * step.value
  return Number(x.toPrecision(12))
}
function fmtNum(v: unknown) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '-'
  const s = step.value
  const dec = s > 0 && s < 1 ? Math.min(6, Math.ceil(-Math.log10(s) - 1e-9)) : s >= 1 ? 0 : 3
  return v.toFixed(dec)
}
function slide(e: Event, final: boolean) {
  const v = snap(Number((e.target as HTMLInputElement).value))
  if (final) { dragging.value = false; commit(v) }
  else { dragging.value = true; if (param('live')) live(v); else local.value = v }
}

// knob: vertical drag or wheel
const knobAngle = computed(() => {
  const f = hi.value > lo.value ? (num(local.value, lo.value) - lo.value) / (hi.value - lo.value) : 0
  return -135 + 270 * Math.min(1, Math.max(0, f))
})
let drag: { y: number; v: number } | null = null
function knobDown(e: PointerEvent) {
  if (!editable.value) return
  ;(e.currentTarget as Element).setPointerCapture(e.pointerId)
  drag = { y: e.clientY, v: num(local.value, lo.value) }
  dragging.value = true
}
function knobMove(e: PointerEvent) {
  if (!drag) return
  const span = hi.value - lo.value || 1
  const v = snap(drag.v + (drag.y - e.clientY) / (e.shiftKey ? 600 : 150) * span)
  if (param('live')) live(v); else local.value = v
}
function knobUp() {
  if (!drag) return
  drag = null; dragging.value = false
  commit(local.value)
}
function knobWheel(e: WheelEvent) {
  if (!editable.value) return
  const s = step.value > 0 ? step.value : (hi.value - lo.value) / 100
  commit(snap(num(local.value, lo.value) + (e.deltaY < 0 ? s : -s)))
}

function numberInput(e: Event) {
  const raw = (e.target as HTMLInputElement).value
  if (raw === '') return
  let v = Number(raw)
  if (!Number.isFinite(v)) return
  if (param('integer')) v = Math.round(v)
  const mn = param('minimum'), mx = param('maximum')
  if ((typeof mn === 'number' && v < mn) || (typeof mx === 'number' && v > mx)) {
    ;(e.target as HTMLInputElement).value = String(local.value ?? '')
    runtime.log('warning', `${v} is outside ${mn ?? '-inf'}..${mx ?? 'inf'}`, props.runKey)
    return
  }
  commit(v)
}
function textInput(e: Event, final: boolean) {
  const v = (e.target as HTMLInputElement | HTMLTextAreaElement).value
  if (final) commit(v)
  else if (param('live')) live(v)
  else local.value = v
}
</script>

<template>
  <div class="cw nodrag nowheel" :class="[`w-${w.kind}`, { compact, off: !editable }]" @pointerdown.stop @dblclick.stop>
    <div v-if="!compact && w.kind !== 'button' && w.kind !== 'checkbox'" class="cw-label">{{ label }}</div>

    <template v-if="w.kind === 'button'">
      <button class="cw-btn" :disabled="!running" :style="param('color') ? { background: param('color') } : undefined"
        :title="running ? 'press' : 'available while running'" @click="runtime.sendEvent(runKey, w.event)">{{ label }}</button>
      <span v-if="pressCount != null" class="cw-sub mono">{{ pressCount }}</span>
    </template>

    <label v-else-if="w.kind === 'toggle'" class="cw-toggle">
      <input type="checkbox" :checked="!!local" :disabled="!editable" @change="commit(($event.target as HTMLInputElement).checked)" />
      <span class="track"><span class="thumb" /></span>
      <span class="mono">{{ local ? param('on_label') : param('off_label') }}</span>
    </label>

    <label v-else-if="w.kind === 'checkbox'" class="cw-check">
      <input type="checkbox" :checked="!!local" :disabled="!editable" @change="commit(($event.target as HTMLInputElement).checked)" />
      <span>{{ label }}</span>
    </label>

    <div v-else-if="w.kind === 'slider'" class="cw-slider">
      <input type="range" :min="lo" :max="hi" :step="step > 0 ? step : 'any'" :value="num(local, lo)" :disabled="!editable"
        @input="slide($event, false)" @change="slide($event, true)" />
      <span class="mono val">{{ fmtNum(local) }}<template v-if="unit"> {{ unit }}</template></span>
    </div>

    <div v-else-if="w.kind === 'knob'" class="cw-knob">
      <svg viewBox="0 0 40 40" @pointerdown="knobDown" @pointermove="knobMove" @pointerup="knobUp" @pointercancel="knobUp" @wheel.prevent="knobWheel">
        <circle cx="20" cy="20" r="15" class="kb" />
        <line x1="20" y1="20" x2="20" y2="7" class="kp" :transform="`rotate(${knobAngle} 20 20)`" />
      </svg>
      <span class="mono val">{{ fmtNum(local) }}<template v-if="unit"> {{ unit }}</template></span>
    </div>

    <div v-else-if="w.kind === 'number'" class="cw-number">
      <input type="number" class="mono" :value="local" :step="param('step') ?? (param('integer') ? 1 : 'any')"
        :min="param('minimum') ?? undefined" :max="param('maximum') ?? undefined" :disabled="!editable" @change="numberInput" />
      <span v-if="unit" class="cw-sub">{{ unit }}</span>
    </div>

    <template v-else-if="w.kind === 'text'">
      <textarea v-if="param('multiline')" rows="3" :value="local" :placeholder="param('placeholder')" :maxlength="param('max_length')"
        :disabled="!editable" @input="textInput($event, false)" @change="textInput($event, true)" />
      <input v-else type="text" :value="local" :placeholder="param('placeholder')" :maxlength="param('max_length')" :disabled="!editable"
        @input="textInput($event, false)" @change="textInput($event, true)" @keydown.enter="textInput($event, true)" />
    </template>

    <select v-else-if="w.kind === 'dropdown'" :value="local" :disabled="!editable" @change="commit(($event.target as HTMLSelectElement).value)">
      <option v-for="o in options" :key="o" :value="o">{{ o }}</option>
    </select>

    <div v-else-if="w.kind === 'radio'" class="cw-radio">
      <label v-for="o in options" :key="o">
        <input type="radio" :name="`r-${runKey}`" :value="o" :checked="local === o" :disabled="!editable" @change="commit(o)" />{{ o }}
      </label>
    </div>

    <span v-else class="cw-sub">unknown widget {{ w.kind }}</span>
  </div>
</template>

<style scoped>
.cw { display: flex; flex-direction: column; gap: 4px; padding: 4px 8px; font-size: 12px; }
.cw.compact { padding: 4px 8px 2px; }
.cw.off { opacity: 0.6; }
.cw-label { color: var(--muted); font-size: 11px; }
.cw-sub { color: var(--muted); font-size: 10px; }
.w-button { flex-direction: row; align-items: center; }
.cw-btn { flex: 1; padding: 6px 10px; font-weight: 600; }
.cw-toggle { display: flex; align-items: center; gap: 8px; cursor: pointer; }
.cw-toggle input, .cw-check input { position: absolute; opacity: 0; pointer-events: none; }
.cw-check input { position: static; opacity: 1; pointer-events: auto; }
.cw-check { display: flex; align-items: center; gap: 6px; cursor: pointer; }
.track { width: 30px; height: 16px; border-radius: 8px; background: #3a3f4b; position: relative; transition: background 0.15s; flex: none; }
.thumb { position: absolute; top: 2px; left: 2px; width: 12px; height: 12px; border-radius: 50%; background: #ccc; transition: left 0.15s; }
.cw-toggle input:checked + .track { background: var(--accent); }
.cw-toggle input:checked + .track .thumb { left: 16px; background: #fff; }
.cw-slider, .cw-knob, .cw-number { display: flex; align-items: center; gap: 6px; }
.cw-slider input { flex: 1; min-width: 60px; }
.val { min-width: 42px; text-align: right; font-size: 11px; }
.cw-knob svg { width: 40px; height: 40px; cursor: ns-resize; touch-action: none; }
.kb { fill: var(--panel-2); stroke: var(--border); stroke-width: 2; }
.kp { stroke: var(--accent); stroke-width: 3; stroke-linecap: round; }
.cw-number input { flex: 1; min-width: 60px; }
.cw input[type='text'], .cw textarea, .cw select { width: 100%; box-sizing: border-box; }
.cw-radio { display: flex; flex-direction: column; gap: 2px; }
.cw-radio label { display: flex; align-items: center; gap: 4px; cursor: pointer; }
</style>
