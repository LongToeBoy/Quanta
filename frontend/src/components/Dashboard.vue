<script setup lang="ts">
/** Operator view: pinned displays, controls and parameters on a grid, saved in `ui.dashboard`. */
import { computed, onBeforeUnmount, ref } from 'vue'
import VizView from './VizView.vue'
import ControlWidget from './ControlWidget.vue'
import ParamField from './ParamField.vue'
import { useDashboard } from '../stores/dashboard'
import type { DashItem } from '../stores/dashboard'
import { useRuntime } from '../stores/runtime'
import { useWorkflow } from '../stores/workflow'
import { SUBGRAPH } from '../stores/catalog'

const emit = defineEmits<{ edit: [node: string] }>()
const dash = useDashboard()
const runtime = useRuntime()
const workflow = useWorkflow()
const grid = ref<HTMLDivElement>()
const layout = computed(() => dash.layout())
const editing = ref(false)
const expanded = ref<DashItem | null>(null)

const rows = computed(() => Math.max(1, ...layout.value.items.map((i) => i.y + i.h)))
const running = computed(() => runtime.active())

function resolved(i: DashItem) { return dash.resolve(i.node) }
function title(i: DashItem) {
  const r = resolved(i)
  const own = i.kind === 'control' ? r?.inst.parameters?.label : undefined
  const base = i.label || own || r?.inst.title || r?.def?.display_name || i.node
  if (i.kind !== 'parameter') return base
  const p = r?.def?.parameters.find((x) => x.name === i.parameter)
  return i.label || `${base}: ${p?.display_name || i.parameter}`
}
function paramDef(i: DashItem) { return resolved(i)?.def?.parameters.find((p) => p.name === i.parameter) }
function paramValue(i: DashItem) {
  const r = resolved(i)
  const v = r?.inst.parameters?.[i.parameter!]
  return v === undefined ? paramDef(i)?.default : v
}
function setParam(i: DashItem, v: unknown) {
  const r = resolved(i)
  if (r?.editId) workflow.setParam(r.editId, i.parameter!, v)
  if (running.value) runtime.setParameter(i.node, i.parameter!, v)
}
function state(i: DashItem) { return runtime.states[i.node]?.state ?? '' }

// ----- move and resize (in grid cells, applied on release) -----
const drag = ref<{ id: string; mode: 'move' | 'size'; x0: number; y0: number; dx: number; dy: number; item: DashItem } | null>(null)
function cell() {
  const el = grid.value
  const cols = layout.value.columns
  return { w: el ? (el.clientWidth - 8 * (cols - 1)) / cols + 8 : 80, h: layout.value.row_height + 8 }
}
function start(e: PointerEvent, item: DashItem, mode: 'move' | 'size') {
  if (e.button !== 0) return
  e.preventDefault()
  drag.value = { id: item.id, mode, x0: e.clientX, y0: e.clientY, dx: 0, dy: 0, item }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', end, { once: true })
}
function move(e: PointerEvent) {
  if (!drag.value) return
  const c = cell()
  drag.value.dx = Math.round((e.clientX - drag.value.x0) / c.w)
  drag.value.dy = Math.round((e.clientY - drag.value.y0) / c.h)
}
function preview(i: DashItem): DashItem {
  const d = drag.value
  if (!d || d.id !== i.id) return i
  const cols = layout.value.columns
  if (d.mode === 'move') return { ...i, x: Math.min(cols - i.w, Math.max(0, i.x + d.dx)), y: Math.max(0, i.y + d.dy) }
  return { ...i, w: Math.min(cols - i.x, Math.max(1, i.w + d.dx)), h: Math.max(1, i.h + d.dy) }
}
function end() {
  window.removeEventListener('pointermove', move)
  const d = drag.value
  if (!d) return
  const p = preview(d.item)
  drag.value = null
  if (d.dx || d.dy) dash.update(d.id, { x: p.x, y: p.y, w: p.w, h: p.h })
}
onBeforeUnmount(() => window.removeEventListener('pointermove', move))
function style(i: DashItem) {
  const p = preview(i)
  return { gridColumn: `${p.x + 1} / span ${p.w}`, gridRow: `${p.y + 1} / span ${p.h}` }
}
function rename(i: DashItem) {
  const v = prompt('Label (empty: node title)', i.label ?? '')
  if (v !== null) dash.update(i.id, { label: v.trim() || undefined })
}

// ----- add -----
const candidates = computed(() => {
  const out: { value: string; label: string }[] = []
  const walk = (nodes: any[], prefix: string, names: string) => {
    for (const inst of nodes) {
      if (!inst) continue
      const id = prefix + inst.id
      if (inst.type === SUBGRAPH) {
        walk(workflow.meta.subgraphs?.[inst.subgraph ?? '']?.nodes ?? [], `${id}/`, `${names}${inst.title || inst.id} / `)
        continue
      }
      const r = dash.resolve(id)
      for (const o of dash.offers(r?.def)) {
        if (dash.pinned(id, o.kind, o.parameter)) continue
        out.push({ value: JSON.stringify([id, o.kind, o.parameter ?? '']), label: `${names}${inst.title || r?.def?.display_name || inst.id} (${o.label})` })
      }
    }
  }
  const roots = workflow.path.length ? workflow.root.nodes : workflow.nodes.map((n: any) => n.data?.inst)
  walk(roots, '', '')
  return out.sort((a, b) => a.label.localeCompare(b.label))
})
function add(e: Event) {
  const el = e.target as HTMLSelectElement
  if (!el.value) return
  const [node, kind, parameter] = JSON.parse(el.value)
  dash.pin(node, kind, parameter || undefined)
  el.value = ''
}

// ----- run problems -----
const failed = computed(() => Object.entries(runtime.states).filter(([, s]) => s.state === 'failed').map(([node, s]) => ({ node, error: s.error ?? 'failed' })))
const problems = computed(() => runtime.logs.filter((l) => l.level === 'error' || l.level === 'warning').slice(-5).reverse())
const showProblems = ref(true)
</script>

<template>
  <div class="dash">
    <div class="dash-bar">
      <strong>{{ workflow.meta.name || 'Dashboard' }}</strong>
      <span class="muted small">{{ layout.items.length }} items</span>
      <span class="grow" />
      <select v-if="candidates.length" class="add" @change="add">
        <option value="">Add to dashboard</option>
        <option v-for="c in candidates" :key="c.value" :value="c.value">{{ c.label }}</option>
      </select>
      <button :class="{ on: editing }" @click="editing = !editing">{{ editing ? 'Done' : 'Edit layout' }}</button>
    </div>

    <div v-if="(failed.length || problems.length) && showProblems" class="problems">
      <button class="close" title="Hide" @click="showProblems = false">x</button>
      <div v-for="f in failed" :key="f.node" class="err"><a @click="emit('edit', f.node)">{{ f.node }}</a> failed: {{ f.error }}</div>
      <div v-for="(l, k) in problems" :key="k" :class="l.level">
        <span class="muted">{{ new Date(l.time).toLocaleTimeString() }}</span> <template v-if="l.node">{{ l.node }}: </template>{{ l.message }}
      </div>
    </div>

    <div v-if="!layout.items.length" class="empty muted">
      Nothing is pinned yet. Use "Add to dashboard" above, "Pin to dashboard" in the Inspector, or right-click a node in the editor.
    </div>

    <div ref="grid" class="grid" :class="{ editing, dragging: !!drag }"
      :style="{ gridTemplateColumns: `repeat(${layout.columns}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${rows}, ${layout.row_height}px)` }">
      <div v-for="i in layout.items" :key="i.id" class="item" :class="[`i-${i.kind}`, state(i) && `s-${state(i)}`, { lifted: drag?.id === i.id }]" :style="style(i)">
        <div class="ihead" @pointerdown="editing && start($event, i, 'move')">
          <span class="ititle" :title="i.node" @dblclick="rename(i)">{{ title(i) }}</span>
          <span v-if="state(i) === 'failed'" class="badge err" :title="runtime.states[i.node]?.error">failed</span>
          <button v-if="i.kind === 'display' && runtime.displays[i.node]" class="ib" title="Enlarge" @click="expanded = i">+</button>
          <button v-if="editing" class="ib" title="Remove from dashboard" @click="dash.remove(i.id)">x</button>
        </div>
        <div class="ibody">
          <template v-if="!resolved(i)"><span class="muted small">node '{{ i.node }}' is not in the workflow</span></template>
          <template v-else-if="i.kind === 'display'">
            <VizView v-if="runtime.displays[i.node]" :display="runtime.displays[i.node]" />
            <span v-else class="muted small">{{ running ? 'waiting for data' : 'run the workflow to see data' }}</span>
          </template>
          <template v-else-if="i.kind === 'control'">
            <ControlWidget v-if="resolved(i)!.def?.widget" :inst="resolved(i)!.inst" :def="resolved(i)!.def!" :run-key="i.node" :edit-id="resolved(i)!.editId" compact />
            <span v-else class="muted small">this node has no control widget</span>
          </template>
          <template v-else-if="i.kind === 'parameter'">
            <ParamField v-if="paramDef(i)" :param="paramDef(i)!" :value="paramValue(i)" :is-set="resolved(i)!.inst.parameters?.[i.parameter!] !== undefined"
              label=" " @set="(v) => setParam(i, v)" @reset="resolved(i)!.editId && workflow.resetParam(resolved(i)!.editId!, i.parameter!)" />
            <span v-else class="muted small">no parameter '{{ i.parameter }}'</span>
          </template>
        </div>
        <div v-if="editing" class="resize" title="Resize" @pointerdown.stop="start($event, i, 'size')" />
      </div>
    </div>

    <div v-if="expanded && runtime.displays[expanded.node]" class="modal" @click.self="expanded = null">
      <div class="modal-box">
        <div class="ihead"><span class="ititle">{{ title(expanded) }}</span><button class="ib" @click="expanded = null">x</button></div>
        <div class="modal-body"><VizView :display="runtime.displays[expanded.node]" /></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.dash { display: flex; flex-direction: column; height: 100%; min-height: 0; overflow: auto; padding: 10px; box-sizing: border-box; gap: 8px; }
.dash-bar { display: flex; align-items: center; gap: 8px; }
.grow { flex: 1; }
.small { font-size: 11px; }
.add { max-width: 320px; }
button.on { border-color: var(--accent); color: var(--accent); }
.problems { position: relative; background: var(--panel); border: 1px solid var(--border); border-left: 3px solid var(--error); border-radius: 4px; padding: 6px 28px 6px 10px; font-size: 12px; }
.problems .close { position: absolute; right: 4px; top: 4px; padding: 0 6px; border: none; background: transparent; color: var(--muted); }
.problems a { color: var(--accent); cursor: pointer; }
.err, .error { color: var(--error); }
.warning { color: var(--warn); }
.empty { text-align: center; padding: 40px; }
.grid { display: grid; gap: 8px; position: relative; }
.grid.editing { background-image: linear-gradient(#ffffff08 1px, transparent 1px); }
.grid.dragging { user-select: none; }
.item { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--panel); border: 1px solid var(--border); border-radius: 6px; overflow: hidden; }
.item.lifted { border-color: var(--accent); box-shadow: 0 4px 14px #0008; z-index: 2; }
.item.s-failed { border-color: var(--error); }
.editing .ihead { cursor: move; }
.ihead { display: flex; align-items: center; gap: 6px; padding: 3px 8px; background: var(--panel-2); font-size: 12px; min-height: 18px; }
.ititle { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.badge { font-size: 10px; }
.ib { padding: 0 6px; border: none; background: transparent; color: var(--muted); font-size: 12px; }
.ib:hover { color: var(--text); }
.ibody { flex: 1; min-height: 0; padding: 6px 8px; display: flex; flex-direction: column; overflow: hidden; }
.i-parameter .ibody, .i-control .ibody { justify-content: center; overflow: auto; }
.resize { position: absolute; right: 0; bottom: 0; width: 14px; height: 14px; cursor: nwse-resize; background: linear-gradient(135deg, transparent 50%, var(--accent) 50%); opacity: 0.7; }
.modal { position: fixed; inset: 0; background: #000a; z-index: 60; display: flex; align-items: center; justify-content: center; }
.modal-box { width: min(1100px, 92vw); height: min(720px, 85vh); background: var(--panel); border: 1px solid var(--border); border-radius: 8px; display: flex; flex-direction: column; overflow: hidden; }
.modal-body { flex: 1; min-height: 0; padding: 10px; display: flex; flex-direction: column; }
</style>
