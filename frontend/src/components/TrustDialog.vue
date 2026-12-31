<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { useWorkflow } from '../stores/workflow'

const emit = defineEmits<{ trusted: []; close: [] }>()
const workflow = useWorkflow()
const nodes = ref<{ id: string; type: string; title?: string; parameters: Record<string, unknown> }[]>([])
const error = ref<string | null>(null)
const busy = ref(false)

onMounted(async () => {
  try { nodes.value = (await api.trustCheck(workflow.toDoc())).untrusted } catch (e: any) { error.value = e.message }
})

function code(p: Record<string, unknown>) {
  return Object.entries(p).filter(([, v]) => typeof v === 'string' && (v as string).includes('\n')).map(([k, v]) => `# ${k}\n${v}`).join('\n\n')
    || JSON.stringify(p, null, 2)
}

async function trust() {
  busy.value = true
  try {
    await api.trust(workflow.toDoc(), nodes.value.map((n) => n.id))
    emit('trusted')
  } catch (e: any) { error.value = e.message } finally { busy.value = false }
}
</script>

<template>
  <div class="backdrop" @click.self="emit('close')">
    <div class="dlg">
      <h3>Trust the code in this workflow?</h3>
      <p>This workflow contains {{ nodes.length }} code node{{ nodes.length === 1 ? '' : 's' }} that you have not trusted yet.
        The code runs as Python on this machine with your permissions. It is <strong>not sandboxed</strong>.
        Read it before you trust it. Trust is remembered for this exact code; any edit asks again.</p>
      <div v-for="n in nodes" :key="n.id" class="node">
        <div class="mono head">{{ n.id }} <span class="muted">{{ n.title ? `(${n.title}) ` : '' }}{{ n.type }}</span></div>
        <pre class="mono">{{ code(n.parameters) }}</pre>
      </div>
      <p v-if="error" class="err">{{ error }}</p>
      <div class="row">
        <button class="danger" :disabled="busy || !nodes.length" @click="trust">Trust and run</button>
        <button @click="emit('close')">Cancel</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; background: #000a; z-index: 100; display: flex; align-items: center; justify-content: center; }
.dlg { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 16px 18px; width: min(760px, 92vw); max-height: 86vh; overflow: auto; }
h3 { margin: 0 0 8px; }
.node { margin: 10px 0; }
.head { margin-bottom: 4px; }
pre { background: var(--bg); padding: 8px; border-radius: 4px; max-height: 260px; overflow: auto; white-space: pre; font-size: 12px; }
.row { display: flex; gap: 8px; justify-content: flex-end; margin-top: 10px; }
.err { color: var(--error); }
</style>
