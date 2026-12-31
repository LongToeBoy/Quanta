<script setup lang="ts">
import { ref, watch } from 'vue'

const props = defineProps<{ modelValue: string; language?: string | null; rows?: number }>()
const emit = defineEmits<{ 'update:modelValue': [v: string] }>()
const text = ref(props.modelValue)
watch(() => props.modelValue, (v) => { if (v !== text.value) text.value = v })

/** Tab and Shift+Tab indent and dedent with four spaces; Enter keeps the current indentation. */
function onKey(e: KeyboardEvent) {
  const el = e.target as HTMLTextAreaElement
  const { selectionStart: a, selectionEnd: b, value } = el
  if (e.key === 'Tab') {
    e.preventDefault()
    const lineStart = value.lastIndexOf('\n', a - 1) + 1
    if (a === b && !e.shiftKey) {
      el.setRangeText('    ', a, b, 'end')
    } else {
      const block = value.slice(lineStart, b)
      const next = e.shiftKey ? block.replace(/^ {1,4}/gm, '') : block.replace(/^/gm, '    ')
      el.setRangeText(next, lineStart, b, 'select')
    }
    commit(el.value)
  } else if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey) {
    e.preventDefault()
    const lineStart = value.lastIndexOf('\n', a - 1) + 1
    const indent = /^[ \t]*/.exec(value.slice(lineStart, a))![0] + (/:\s*$/.test(value.slice(lineStart, a)) ? '    ' : '')
    el.setRangeText(`\n${indent}`, a, b, 'end')
    commit(el.value)
  }
}
function commit(v: string) { text.value = v; emit('update:modelValue', v) }
</script>

<template>
  <div class="code">
    <textarea
      :value="text" class="mono" spellcheck="false" autocapitalize="off" autocomplete="off" wrap="off"
      :rows="props.rows ?? 14" @keydown="onKey" @input="commit(($event.target as HTMLTextAreaElement).value)"
    />
    <div v-if="props.language" class="lang muted">{{ props.language }}</div>
  </div>
</template>

<style scoped>
.code { position: relative; }
textarea { width: 100%; resize: vertical; tab-size: 4; font-size: 12px; line-height: 1.45; background: var(--bg); color: var(--text);
  border: 1px solid var(--border); border-radius: 4px; padding: 6px; white-space: pre; overflow: auto; }
.lang { position: absolute; right: 8px; top: 4px; font-size: 10px; pointer-events: none; }
</style>
