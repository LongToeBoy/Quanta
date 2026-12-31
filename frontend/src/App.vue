<script setup lang="ts">
import { computed, markRaw, onMounted, ref } from 'vue'
import { VueFlow, useVueFlow } from '@vue-flow/core'
import type { Connection, EdgeChange, NodeChange } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import QuantaNode from './components/QuantaNode.vue'
import Palette from './components/Palette.vue'
import Inspector from './components/Inspector.vue'
import Toolbar from './components/Toolbar.vue'
import Extensions from './components/Extensions.vue'
import { api } from './api'
import { useCatalog } from './stores/catalog'
import { useWorkflow } from './stores/workflow'
import { useRuntime } from './stores/runtime'

const catalog = useCatalog()
const workflow = useWorkflow()
const runtime = useRuntime()
const { screenToFlowCoordinate, fitView, setCenter, findNode } = useVueFlow()
const nodeTypes = { quanta: markRaw(QuantaNode) } as any
const toast = ref<string | null>(null)
const canvas = ref<HTMLElement | null>(null)
const showLog = ref(false)
const showExtensions = ref(false)
let toastTimer: ReturnType<typeof setTimeout> | undefined

function flash(msg: string) {
  toast.value = msg
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (toast.value = null), 4000)
}

onMounted(async () => {
  runtime.start()
  await catalog.load()
  const last = localStorage.getItem('quanta.lastWorkflow')
  if (last) {
    try { await workflow.open(last); setTimeout(() => fitView({ padding: 0.2 }), 50); return } catch { /* fall through */ }
  }
  workflow.newWorkflow()
})

function typeOf(id: string) { return workflow.instance(id)?.type ?? '' }

/** Fast client-side check while dragging. The backend makes the final decision in onConnect. */
function isValidConnection(c: Connection): boolean {
  if (!c.sourceHandle || !c.targetHandle || c.source === c.target) return false
  const sk = catalog.portKind(typeOf(c.source), c.sourceHandle, 'out')
  const tk = catalog.portKind(typeOf(c.target), c.targetHandle, 'in')
  return sk !== null && sk === tk
}

async function onConnect(c: Connection) {
  if (!c.sourceHandle || !c.targetHandle) return
  const kind = catalog.portKind(typeOf(c.target), c.targetHandle, 'in')
  try {
    const r = await api.checkConnection({ source_type: typeOf(c.source), source_port: c.sourceHandle, target_type: typeOf(c.target), target_port: c.targetHandle })
    if (!r.ok) { flash(r.reason ?? 'These ports cannot be connected.'); return }
  } catch (e: any) { flash(e.message); return }
  if (kind === 'data') {
    // a data input takes one connection: the new one replaces the old one
    workflow.edges = workflow.edges.filter((e) => !(e.target === c.target && e.targetHandle === c.targetHandle))
  }
  workflow.addConnection({ id: `c_${Date.now().toString(36)}`, source: { node: c.source, port: c.sourceHandle }, target: { node: c.target, port: c.targetHandle } })
}

function onNodesChange(changes: NodeChange[]) {
  for (const ch of changes) if (ch.type === 'remove' && workflow.selected === ch.id) workflow.selected = null
}
function onEdgesChange(_: EdgeChange[]) { /* v-model already applied the change */ }

function addAt(type: string, pos?: { x: number; y: number }) {
  let p = pos
  if (!p) {
    const r = canvas.value?.getBoundingClientRect()
    p = r ? screenToFlowCoordinate({ x: r.left + r.width / 2 - 80, y: r.top + r.height / 2 - 40 }) : { x: 0, y: 0 }
    const jitter = (workflow.nodes.length % 5) * 24
    p = { x: p.x + jitter, y: p.y + jitter }
  }
  workflow.addNode(type, { x: Math.round(p.x), y: Math.round(p.y) })
}

function onDrop(e: DragEvent) {
  const type = e.dataTransfer?.getData('application/quanta-node')
  if (!type) return
  addAt(type, screenToFlowCoordinate({ x: e.clientX, y: e.clientY }))
}

function focusNode(id: string) {
  workflow.selected = id
  const n = findNode(id)
  if (n) setCenter(n.position.x + 80, n.position.y + 40, { zoom: 1.2, duration: 300 })
}

function onLoaded() {
  if (workflow.fileName) localStorage.setItem('quanta.lastWorkflow', workflow.fileName)
  setTimeout(() => fitView({ padding: 0.2 }), 50)
}

const recentLogs = computed(() => runtime.logs.slice(-200).reverse())
const lastLog = computed(() => runtime.logs[runtime.logs.length - 1])
</script>

<template>
  <div class="app">
    <header><Toolbar @loaded="onLoaded" @issues="workflow.selected = null" @extensions="showExtensions = true" /></header>
    <aside class="side left"><Palette @add="addAt" /></aside>
    <main ref="canvas" class="canvas" @dragover.prevent @drop.prevent="onDrop">
      <VueFlow
        v-model:nodes="workflow.nodes"
        v-model:edges="workflow.edges"
        :node-types="nodeTypes"
        :is-valid-connection="isValidConnection"
        :delete-key-code="['Delete', 'Backspace']"
        :default-edge-options="{ type: 'default' }"
        :snap-to-grid="true"
        :snap-grid="[10, 10]"
        :min-zoom="0.1"
        @connect="onConnect"
        @nodes-change="onNodesChange"
        @edges-change="onEdgesChange"
        @node-click="({ node }) => (workflow.selected = node.id)"
        @pane-click="workflow.selected = null"
      >
        <Background pattern-color="#2b2f39" :gap="20" />
        <Controls />
        <MiniMap pannable zoomable :node-color="() => '#3a3f4b'" mask-color="#15171ccc" />
      </VueFlow>
      <div v-if="toast" class="toast" @click="toast = null">{{ toast }}</div>
      <div v-if="!workflow.nodes.length" class="empty muted">Drag a node from the left, or double-click one, to start.</div>
    </main>
    <aside class="side right"><Inspector @focus="focusNode" /></aside>
    <footer class="log" :class="{ open: showLog }">
      <div class="log-bar" @click="showLog = !showLog">
        <span>{{ showLog ? 'Hide log' : 'Log' }} ({{ runtime.logs.length }})</span>
        <span v-if="!showLog && lastLog" class="muted mono last" :class="lastLog.level">{{ lastLog.node ? `${lastLog.node}: ` : '' }}{{ lastLog.message }}</span>
      </div>
      <div v-if="showLog" class="log-body mono">
        <div v-for="(l, i) in recentLogs" :key="i" :class="l.level">
          <span class="muted">{{ new Date(l.time).toLocaleTimeString() }}</span>
          <span v-if="l.node" class="node"> {{ l.node }}</span> {{ l.message }}
        </div>
      </div>
    </footer>
    <Extensions v-if="showExtensions" @close="showExtensions = false" />
  </div>
</template>

<style scoped>
.empty { position: absolute; top: 45%; width: 100%; text-align: center; pointer-events: none; }
.log { background: var(--panel); border-top: 1px solid var(--border); }
.log-bar { display: flex; gap: 12px; padding: 4px 10px; cursor: pointer; user-select: none; }
.last { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.log-body { height: 160px; overflow: auto; padding: 2px 10px 6px; }
.log-body .error, .last.error { color: var(--error); }
.log-body .warning, .last.warning { color: var(--warn); }
.node { color: var(--accent); }
</style>
