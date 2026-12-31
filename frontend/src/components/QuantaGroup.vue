<script setup lang="ts">
import { computed } from 'vue'
import { useVueFlow } from '@vue-flow/core'
import type { NodeProps } from '@vue-flow/core'
import type { GroupDoc } from '../types'
import { useWorkflow } from '../stores/workflow'

const props = defineProps<NodeProps<{ group: GroupDoc }>>()
const workflow = useWorkflow()
const { viewport } = useVueFlow()
const g = computed(() => props.data.group)

function startResize(e: PointerEvent) {
  const el = e.currentTarget as HTMLElement
  el.setPointerCapture(e.pointerId)
  const x0 = e.clientX, y0 = e.clientY, w0 = g.value.width, h0 = g.value.height
  const move = (m: PointerEvent) => {
    const z = viewport.value.zoom || 1
    workflow.updateGroup(props.id, {
      width: Math.max(120, Math.round(w0 + (m.clientX - x0) / z)),
      height: Math.max(80, Math.round(h0 + (m.clientY - y0) / z)),
    })
  }
  const up = () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up) }
  el.addEventListener('pointermove', move)
  el.addEventListener('pointerup', up)
}
</script>

<template>
  <div class="qg" :class="{ selected: props.selected }" :style="{ borderColor: g.color, background: `${g.color}22` }">
    <div class="qg-head" :style="{ background: `${g.color}66` }">{{ g.name }}</div>
    <div class="qg-resize nodrag" title="Resize" @pointerdown.stop.prevent="startResize" />
  </div>
</template>

<style scoped>
.qg { width: 100%; height: 100%; border: 1px solid; border-radius: 8px; position: relative; }
.qg.selected { box-shadow: 0 0 0 1px var(--accent); }
.qg-head { padding: 3px 8px; font-size: 12px; font-weight: 600; border-radius: 8px 8px 0 0; cursor: grab; }
.qg-resize { position: absolute; right: 0; bottom: 0; width: 14px; height: 14px; cursor: nwse-resize;
  background: linear-gradient(135deg, transparent 50%, var(--muted) 50%); border-radius: 0 0 8px 0; }
</style>
