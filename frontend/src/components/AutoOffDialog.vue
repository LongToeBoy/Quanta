<script setup lang="ts">
const emit = defineEmits<{ close: []; runAnyway: [] }>()
</script>

<template>
  <div class="backdrop" @click.self="emit('close')" @keydown.esc="emit('close')">
    <div class="dlg" role="dialog" aria-label="Nothing will run">
      <h3>Nothing will run</h3>
      <p>Every node is off by default, and all nodes on this canvas are off, so running will not start anything. Turn nodes on with the power button in their header.</p>
      <div class="row">
        <button class="primary" autofocus @click="emit('close')">OK</button>
        <button @click="emit('runAnyway')">Run anyway</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; background: #0008; z-index: 100; display: flex; align-items: center; justify-content: center; }
.dlg { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px 18px; width: min(380px, 92vw); }
h3 { margin: 0 0 8px; }
p { margin: 0; color: var(--muted); }
.row { display: flex; gap: 8px; justify-content: flex-end; margin-top: 12px; }
</style>
