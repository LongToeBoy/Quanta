<script setup lang="ts">
import { computed, ref } from 'vue'
import { useCatalog } from '../stores/catalog'

const emit = defineEmits<{ add: [type: string] }>()
const catalog = useCatalog()
const q = ref('')
const closed = ref<Set<string>>(new Set())

const groups = computed(() => {
  const needle = q.value.trim().toLowerCase()
  return catalog.categories
    .map((g) => ({
      name: g.name,
      items: needle
        ? g.items.filter((n) => `${n.display_name} ${n.identifier} ${n.description} ${g.name}`.toLowerCase().includes(needle))
        : g.items,
    }))
    .filter((g) => g.items.length)
})

function toggle(name: string) {
  const s = new Set(closed.value)
  if (s.has(name)) s.delete(name)
  else s.add(name)
  closed.value = s
}

function onDragStart(e: DragEvent, type: string) {
  e.dataTransfer?.setData('application/quanta-node', type)
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy'
}
</script>

<template>
  <div class="palette">
    <input v-model="q" class="search" placeholder="Search nodes" />
    <p v-if="catalog.error" class="err pad">{{ catalog.error }}</p>
    <div v-for="g in groups" :key="g.name" class="group">
      <div class="gname" @click="toggle(g.name)">
        <span class="caret">{{ closed.has(g.name) && !q ? '+' : '-' }}</span>{{ g.name }}
      </div>
      <template v-if="!closed.has(g.name) || q">
        <div
          v-for="n in g.items" :key="n.identifier" class="item" draggable="true"
          :title="`${n.identifier}\n${n.description}`"
          @dragstart="onDragStart($event, n.identifier)" @dblclick="emit('add', n.identifier)"
        >
          <span>{{ n.display_name }}</span>
          <button class="add" title="Add to canvas" @click="emit('add', n.identifier)">+</button>
        </div>
      </template>
    </div>
    <p v-if="!groups.length && !catalog.error" class="muted pad">No nodes match.</p>
  </div>
</template>

<style scoped>
.palette { padding: 8px; }
.search { width: 100%; margin-bottom: 8px; }
.pad { padding: 4px; }
.group { margin-bottom: 6px; }
.gname { font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); cursor: pointer; padding: 4px 2px; user-select: none; }
.caret { display: inline-block; width: 12px; }
.item { display: flex; align-items: center; justify-content: space-between; padding: 3px 6px 3px 14px; border-radius: 4px; cursor: grab; }
.item:hover { background: var(--panel-2); }
.add { padding: 0 6px; font-size: 12px; line-height: 16px; visibility: hidden; }
.item:hover .add { visibility: visible; }
</style>
