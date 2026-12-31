<script setup lang="ts">
/**
 * Generic renderer for node displays (`ctx.show(kind, data)`). Knows the kinds of
 * quanta.visualization and quanta.controls; anything else falls back to text or JSON, so an
 * extension can emit its own kinds without a frontend change.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { drawBars, drawCandles, drawPlot, fmt } from '../viz/plot'
import type { Cursor } from '../viz/plot'

const props = withDefaults(defineProps<{ display: { kind: string; data: any }; compact?: boolean }>(), { compact: false })
const kind = computed(() => props.display.kind)
const d = computed(() => props.display.data ?? {})
const CANVAS: Record<string, typeof drawPlot> = { plot: drawPlot, bars: drawBars, candles: drawCandles }
const isCanvas = computed(() => kind.value in CANVAS)
const KNOWN = new Set(['plot', 'bars', 'candles', 'value', 'text', 'indicator', 'gauge', 'heatmap', 'image', 'table', 'control', 'error'])

const box = ref<HTMLDivElement>()
const canvas = ref<HTMLCanvasElement>()
const cursor = ref<Cursor | null>(null)
let observer: ResizeObserver | null = null
let frame = 0

function draw() {
  frame = 0
  const el = canvas.value, host = box.value
  if (!el || !host || !isCanvas.value) return
  const W = host.clientWidth, H = host.clientHeight
  if (W < 20 || H < 20) return
  const r = window.devicePixelRatio || 1
  if (el.width !== Math.round(W * r) || el.height !== Math.round(H * r)) {
    el.width = Math.round(W * r); el.height = Math.round(H * r)
    el.style.width = `${W}px`; el.style.height = `${H}px`
  }
  const c = el.getContext('2d')
  if (!c) return
  c.setTransform(r, 0, 0, r, 0, 0)
  c.clearRect(0, 0, W, H)
  try { CANVAS[kind.value](c, W, H, d.value, props.compact, cursor.value) } catch (e) { console.warn('display render failed', e) }
}
const schedule = () => { if (!frame) frame = requestAnimationFrame(draw) }
watch([() => props.display, cursor, () => props.compact], schedule)
onMounted(() => {
  observer = new ResizeObserver(schedule)
  if (box.value) observer.observe(box.value)
  schedule()
})
onBeforeUnmount(() => { observer?.disconnect(); if (frame) cancelAnimationFrame(frame) })
function move(e: MouseEvent) {
  if (props.compact) return
  const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
  cursor.value = { x: e.clientX - r.left, y: e.clientY - r.top }
}

// value
const spark = computed(() => {
  const t: number[] = (d.value.trend ?? []).filter((v: unknown) => typeof v === 'number' && Number.isFinite(v))
  if (t.length < 2) return ''
  const lo = Math.min(...t), hi = Math.max(...t), span = hi - lo || 1
  return t.map((v, i) => `${(i / (t.length - 1) * 100).toFixed(1)},${(28 - (v - lo) / span * 26).toFixed(1)}`).join(' ')
})

// gauge
const gauge = computed(() => {
  const g = d.value
  const lo = Number(g.min ?? 0), hi = Number(g.max ?? 100)
  const pos = (v: number | null | undefined) => {
    if (v == null || !Number.isFinite(v)) return null
    if (g.log && lo > 0 && hi > lo && v > 0) return Math.min(1, Math.max(0, Math.log(v / lo) / Math.log(hi / lo)))
    return hi > lo ? Math.min(1, Math.max(0, (v - lo) / (hi - lo))) : 0
  }
  const f = pos(g.value)
  const warn = pos(g.warning), alarm = pos(g.alarm)
  const color = f == null ? '#555' : alarm != null && f >= alarm ? 'var(--error)' : warn != null && f >= warn ? 'var(--warn)' : g.color || 'var(--accent)'
  return { f, warn, alarm, color, lo, hi, out: g.value != null && (g.value < lo || g.value > hi) }
})
const A0 = -225, SWEEP = 270
function arc(a: number, b: number, r = 40) {
  const p = (t: number) => { const ang = (A0 + SWEEP * t) * Math.PI / 180; return `${(50 + r * Math.cos(ang)).toFixed(2)} ${(50 + r * Math.sin(ang)).toFixed(2)}` }
  return `M ${p(a)} A ${r} ${r} 0 ${SWEEP * (b - a) > 180 ? 1 : 0} 1 ${p(b)}`
}

// heatmap
const colorbar = computed(() => {
  const cm: string[] = d.value.colormap ?? []
  return cm.length ? `linear-gradient(to top, ${cm.join(', ')})` : 'none'
})

const textLines = computed(() => {
  const lines: string[] = d.value.lines ?? (d.value.text != null ? [String(d.value.text)] : [])
  return props.compact ? lines.slice(-6) : lines
})
const json = computed(() => {
  try { return JSON.stringify(d.value, (k, v) => (k === 'title' || k === 'stats' ? undefined : v), 1) } catch { return String(d.value) }
})
function cell(v: unknown) {
  if (v == null) return ''
  if (typeof v === 'number') return fmt(v)
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
}
const stats = computed(() => {
  const s = d.value.stats
  if (!s) return ''
  const parts = [`${s.received} received`]
  if (s.evicted) parts.push(`${s.evicted} evicted`)
  if (s.decimated) parts.push(`${s.decimated} decimated`)
  return parts.join(', ')
})
</script>

<template>
  <div class="viz" :class="[`k-${kind}`, { compact }]" :title="compact ? stats : undefined">
    <div v-if="!compact && d.title" class="viz-title">{{ d.title }}</div>

    <div v-if="isCanvas" ref="box" class="viz-canvas" @mousemove="move" @mouseleave="cursor = null">
      <canvas ref="canvas" />
    </div>

    <div v-else-if="kind === 'value'" class="viz-value">
      <div class="num mono">{{ d.text ?? (d.value == null ? '-' : fmt(d.value)) }}<span v-if="d.unit" class="unit">{{ d.unit }}</span></div>
      <svg v-if="spark" class="spark" viewBox="0 0 100 30" preserveAspectRatio="none"><polyline :points="spark" /></svg>
      <div v-if="!compact && d.min != null" class="sub mono">min {{ fmt(d.min) }} / max {{ fmt(d.max) }}</div>
    </div>

    <div v-else-if="kind === 'indicator'" class="viz-ind">
      <span class="lamp" :style="{ background: d.state == null ? '#444' : d.color, boxShadow: d.state ? `0 0 10px ${d.color}` : 'none' }" />
      <span class="lbl">{{ d.state == null ? '-' : d.label }}</span>
      <span v-if="!compact && d.changes" class="sub mono">{{ d.changes }} changes</span>
    </div>

    <div v-else-if="kind === 'gauge'" class="viz-gauge">
      <svg v-if="d.style !== 'bar'" viewBox="0 0 100 86">
        <path :d="arc(0, 1)" class="track" />
        <path v-if="gauge.warn != null" :d="arc(gauge.warn, gauge.alarm ?? 1, 46)" class="zone" stroke="var(--warn)" />
        <path v-if="gauge.alarm != null" :d="arc(gauge.alarm, 1, 46)" class="zone" stroke="var(--error)" />
        <path v-if="gauge.f" :d="arc(0, gauge.f)" class="fill" :stroke="gauge.color" />
        <text x="50" y="54" class="gv" :class="{ out: gauge.out }">{{ d.text }}</text>
        <text x="50" y="66" class="gu">{{ d.unit }}</text>
        <text x="20" y="84" class="gl">{{ fmt(gauge.lo) }}</text>
        <text x="80" y="84" class="gl">{{ fmt(gauge.hi) }}</text>
      </svg>
      <div v-else class="gbar">
        <div class="gbar-track">
          <div class="gbar-fill" :style="{ width: `${(gauge.f ?? 0) * 100}%`, background: gauge.color }" />
          <div v-if="gauge.warn != null" class="gbar-mark" :style="{ left: `${gauge.warn * 100}%`, background: 'var(--warn)' }" />
          <div v-if="gauge.alarm != null" class="gbar-mark" :style="{ left: `${gauge.alarm * 100}%`, background: 'var(--error)' }" />
        </div>
        <div class="gbar-text mono"><span>{{ fmt(gauge.lo) }}</span><b :class="{ out: gauge.out }">{{ d.text }} {{ d.unit }}</b><span>{{ fmt(gauge.hi) }}</span></div>
      </div>
    </div>

    <div v-else-if="kind === 'heatmap'" class="viz-heat">
      <img v-if="d.image" :src="d.image" alt="" />
      <div v-else class="sub">no data</div>
      <div v-if="d.image" class="cbar">
        <span class="mono">{{ fmt(d.max) }}</span>
        <div :style="{ background: colorbar }" />
        <span class="mono">{{ fmt(d.min) }}</span>
      </div>
    </div>

    <div v-else-if="kind === 'image'" class="viz-img">
      <img v-if="d.src" :src="d.src" alt="" />
      <div class="sub mono">{{ d.info }}<template v-if="!compact && d.source_width"> ({{ d.source_width }}x{{ d.source_height }})</template></div>
    </div>

    <div v-else-if="kind === 'table'" class="viz-table">
      <table>
        <thead><tr><th v-for="c in d.columns" :key="c">{{ c }}</th></tr></thead>
        <tbody><tr v-for="(r, i) in (compact ? (d.rows ?? []).slice(-6) : d.rows)" :key="i"><td v-for="(v, j) in r" :key="j" class="mono">{{ cell(v) }}</td></tr></tbody>
      </table>
      <div v-if="!compact" class="sub">{{ d.rows?.length ?? 0 }} shown of {{ d.total ?? 0 }}</div>
    </div>

    <div v-else-if="kind === 'control'" class="viz-value"><div class="num mono">{{ cell(d.value) }}</div></div>

    <pre v-else-if="kind === 'text' || kind === 'error' || d.text != null" class="viz-text mono" :class="{ err: kind === 'error' }">{{ textLines.join('\n') }}</pre>
    <pre v-else class="viz-text mono">{{ json }}</pre>

    <div v-if="!compact && stats && KNOWN.has(kind)" class="viz-stats">{{ stats }}</div>
  </div>
</template>

<style scoped>
.viz { display: flex; flex-direction: column; min-height: 0; height: 100%; gap: 4px; }
.viz-title { font-weight: 600; font-size: 12px; color: var(--text); }
.viz-canvas { position: relative; flex: 1; min-height: 120px; }
.compact .viz-canvas { min-height: 110px; height: 110px; flex: none; }
.viz-canvas canvas { position: absolute; inset: 0; }
.viz-value { display: flex; flex-direction: column; align-items: center; justify-content: center; flex: 1; }
.num { font-size: 28px; font-weight: 600; color: var(--text); }
.compact .num { font-size: 18px; }
.unit { font-size: 0.55em; color: var(--muted); margin-left: 4px; }
.spark { width: 100%; height: 30px; }
.compact .spark { height: 18px; }
.spark polyline { fill: none; stroke: var(--accent); stroke-width: 1.2; vector-effect: non-scaling-stroke; }
.sub { font-size: 10px; color: var(--muted); }
.viz-ind { display: flex; align-items: center; gap: 8px; justify-content: center; flex: 1; padding: 4px; }
.lamp { width: 18px; height: 18px; border-radius: 50%; border: 1px solid #0008; flex: none; }
:not(.compact) > .viz-ind .lamp { width: 28px; height: 28px; }
.lbl { font-weight: 600; }
.viz-gauge { flex: 1; display: flex; align-items: center; justify-content: center; min-height: 0; }
.viz-gauge svg { width: 100%; max-height: 100%; max-width: 260px; }
.compact .viz-gauge svg { max-width: 140px; }
.track { fill: none; stroke: #ffffff18; stroke-width: 7; stroke-linecap: round; }
.zone { fill: none; stroke-width: 2; opacity: 0.8; }
.fill { fill: none; stroke-width: 7; stroke-linecap: round; }
.gv { text-anchor: middle; font-size: 15px; font-weight: 600; fill: var(--text); font-family: ui-monospace, Consolas, monospace; }
.gu { text-anchor: middle; font-size: 8px; fill: var(--muted); }
.gl { text-anchor: middle; font-size: 7px; fill: var(--muted); }
.out { fill: var(--error); color: var(--error); }
.gbar { width: 100%; }
.gbar-track { position: relative; height: 12px; background: #ffffff14; border-radius: 3px; overflow: hidden; }
.gbar-fill { height: 100%; }
.gbar-mark { position: absolute; top: 0; bottom: 0; width: 2px; }
.gbar-text { display: flex; justify-content: space-between; font-size: 10px; color: var(--muted); margin-top: 2px; }
.gbar-text b { color: var(--text); font-size: 12px; }
.viz-heat { display: flex; gap: 6px; flex: 1; min-height: 0; }
.viz-heat img { flex: 1; min-width: 0; width: 100%; height: 100%; object-fit: fill; image-rendering: pixelated; min-height: 80px; }
.compact .viz-heat img { height: 100px; }
.cbar { display: flex; flex-direction: column; align-items: center; font-size: 9px; color: var(--muted); }
.cbar div { flex: 1; width: 10px; border: 1px solid #0006; min-height: 40px; }
.viz-img { display: flex; flex-direction: column; flex: 1; min-height: 0; align-items: center; }
.viz-img img { max-width: 100%; max-height: 100%; min-height: 0; object-fit: contain; flex: 1; }
.compact .viz-img img { max-height: 140px; }
.viz-table { overflow: auto; flex: 1; min-height: 0; }
.compact .viz-table { max-height: 140px; }
table { border-collapse: collapse; font-size: 11px; width: 100%; }
th { position: sticky; top: 0; background: var(--panel-2); text-align: left; font-weight: 600; }
th, td { padding: 1px 6px; border-bottom: 1px solid var(--border); white-space: nowrap; }
.viz-text { margin: 0; padding: 4px 6px; background: var(--bg); border-radius: 4px; overflow: auto; white-space: pre-wrap; flex: 1; min-height: 0; }
.compact .viz-text { max-height: 120px; }
.viz-text.err { color: var(--error); }
.viz-stats { font-size: 10px; color: var(--muted); }
</style>
