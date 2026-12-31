<script setup lang="ts">
import type { ParamDef } from '../types'
import { ref, watch } from 'vue'
import CodeEditor from './CodeEditor.vue'
import { useCatalog } from '../stores/catalog'

const props = defineProps<{ param: ParamDef; value: unknown; isSet: boolean; label?: string }>()
/** `undefined` means "back to the default". */
const emit = defineEmits<{ set: [v: unknown]; reset: [] }>()
const catalog = useCatalog()

// "json" parameters: edited as text, committed only when the text parses.
const jsonText = ref('')
const jsonError = ref('')
watch(() => props.value, (v) => { jsonText.value = v === undefined ? '' : JSON.stringify(v); jsonError.value = '' }, { immediate: true })
function setJson(raw: string) {
  jsonText.value = raw
  if (raw.trim() === '') { jsonError.value = ''; emit('reset'); return }
  try { const v = JSON.parse(raw); jsonError.value = ''; emit('set', v) } catch (e: any) { jsonError.value = e.message }
}

function set(raw: unknown) {
  const p = props.param
  let v: unknown = raw
  if (p.type === 'int') v = raw === '' ? undefined : parseInt(String(raw), 10)
  else if (p.type === 'float') v = raw === '' ? undefined : parseFloat(String(raw))
  else if (p.type === 'choice' && p.choices) v = p.choices.find((c) => String(c) === raw) ?? raw
  if (v === undefined || (typeof v === 'number' && Number.isNaN(v))) emit('reset')
  else emit('set', v)
}
</script>

<template>
  <div class="f param" :title="param.description">
    <span class="pname">{{ label || param.display_name || param.name }}<span v-if="param.unit" class="muted"> ({{ param.unit }})</span>
      <span v-if="param.runtime_mutable" class="live" title="Can be changed while the workflow runs">live</span>
      <button v-if="isSet" class="reset" title="Reset to default" @click="emit('reset')">reset</button>
    </span>
    <input v-if="param.type === 'bool'" type="checkbox" :checked="!!value" @change="set(($event.target as HTMLInputElement).checked)" />
    <select v-else-if="param.choices?.length" :value="String(value)" @change="set(($event.target as HTMLSelectElement).value)">
      <option v-for="c in param.choices" :key="String(c)" :value="String(c)">{{ c }}</option>
    </select>
    <input v-else-if="param.type === 'int' || param.type === 'float'" type="number" :value="value as number | undefined"
      :min="param.minimum ?? undefined" :max="param.maximum ?? undefined" :step="param.step ?? (param.type === 'int' ? 1 : 'any')"
      @change="set(($event.target as HTMLInputElement).value)" />
    <select v-else-if="param.type === 'type'" :value="String(value ?? '')" @change="set(($event.target as HTMLSelectElement).value)">
      <option value="">auto (from connections)</option>
      <option v-for="t in catalog.types" :key="t.id" :value="t.id">{{ t.display_name }} ({{ t.id }})</option>
    </select>
    <template v-else-if="param.type === 'json'">
      <textarea :value="jsonText" rows="2" spellcheck="false" class="mono" @change="setJson(($event.target as HTMLTextAreaElement).value)" />
      <span v-if="jsonError" class="err">{{ jsonError }}</span>
    </template>
    <CodeEditor v-else-if="param.control === 'code'" :model-value="String(value ?? '')" :language="param.language" @update:model-value="set" />
    <textarea v-else-if="param.control === 'textarea' || param.control === 'multiline'" :value="String(value ?? '')" rows="4"
      @change="set(($event.target as HTMLTextAreaElement).value)" />
    <input v-else :value="String(value ?? '')" @change="set(($event.target as HTMLInputElement).value)" />
  </div>
</template>

<style scoped>
.f { display: flex; flex-direction: column; gap: 3px; margin: 6px 0; color: var(--muted); }
.f input:not([type=checkbox]), .f select, .f textarea { color: var(--text); width: 100%; }
.f input[type=checkbox] { align-self: flex-start; }
.pname { display: flex; align-items: center; gap: 6px; }
.live { font-size: 10px; color: var(--ok); border: 1px solid var(--ok); border-radius: 3px; padding: 0 3px; }
.mono { font-family: var(--mono, monospace); }
.err { color: var(--bad, #e66); font-size: 11px; }
.reset { margin-left: auto; font-size: 10px; padding: 0 5px; }
</style>
