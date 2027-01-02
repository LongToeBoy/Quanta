<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'

const props = defineProps<{ kind: 'shortcuts' | 'about'; mod: string }>()
const emit = defineEmits<{ close: [] }>()
const version = ref<string | null>(null)
const shortcuts: [string, string][] = [
  [`${props.mod}C`, 'Copy the selected nodes and the connections between them'],
  [`${props.mod}X`, 'Cut the selection'],
  [`${props.mod}V`, 'Paste; repeated pastes are offset further'],
  [`${props.mod}A`, 'Select all nodes and connections'],
  [`${props.mod}S`, 'Save the workflow'],
  ['Delete, Backspace', 'Delete the selection'],
  [`${props.mod}drag`, 'Select an area (adds to the selection)'],
  [`${props.mod}click`, 'Add to or remove from the selection'],
  ['Double-click a subgraph node', 'Open it'],
  ['Right-click', 'Context menu: group, subgraph, pin to dashboard'],
  ['Arrow keys, Enter, Escape', 'Move through, choose from and close the menus'],
]
function onKey(e: KeyboardEvent) { if (e.key === 'Escape') emit('close') }
onMounted(async () => {
  window.addEventListener('keydown', onKey)
  if (props.kind === 'about') try { version.value = (await api.health()).version } catch { version.value = null }
})
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="backdrop" @click.self="emit('close')">
    <div class="dlg" role="dialog" :aria-label="props.kind === 'about' ? 'About QUANTA' : 'Keyboard shortcuts'">
      <template v-if="props.kind === 'shortcuts'">
        <h3>Keyboard shortcuts</h3>
        <table>
          <tr v-for="[k, d] in shortcuts" :key="k"><td class="mono">{{ k }}</td><td>{{ d }}</td></tr>
        </table>
      </template>
      <template v-else>
        <h3>QUANTA</h3>
        <p>Visual workflow editor and engine.</p>
        <p class="muted">Backend version {{ version ?? 'unknown' }}</p>
      </template>
      <div class="row"><button class="primary" @click="emit('close')">Close</button></div>
    </div>
  </div>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; background: #0009; z-index: 100; display: flex; align-items: center; justify-content: center; }
.dlg { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 16px 18px; width: min(560px, 92vw); max-height: 86vh; overflow: auto; }
h3 { margin: 0 0 10px; }
table { border-collapse: collapse; width: 100%; }
td { padding: 4px 8px 4px 0; vertical-align: top; }
td:first-child { white-space: nowrap; color: var(--accent); }
.row { display: flex; justify-content: flex-end; margin-top: 12px; }
</style>
