import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '../api'
import type { NodeDef, TypeInfo } from '../types'

export const CONTROL_IN = ['@exec', '@publish']
export const CONTROL_OUT = ['@done', '@error']
export const SUBGRAPH = 'core.subgraph'
export const GROUP_INPUT = 'core.group_input'
export const GROUP_OUTPUT = 'core.group_output'

export const useCatalog = defineStore('catalog', () => {
  const nodes = ref<NodeDef[]>([])
  const types = ref<TypeInfo[]>([])
  const error = ref<string | null>(null)

  const byId = computed(() => new Map(nodes.value.map((n) => [n.identifier, n])))
  const typeById = computed(() => new Map(types.value.map((t) => [t.id, t])))
  const categories = computed(() => {
    const groups = new Map<string, NodeDef[]>()
    for (const n of nodes.value) {
      if (n.flags?.structural) continue
      const c = n.category || 'Other'
      if (!groups.has(c)) groups.set(c, [])
      groups.get(c)!.push(n)
    }
    return [...groups.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([name, items]) => ({ name, items: items.sort((a, b) => a.display_name.localeCompare(b.display_name)) }))
  })

  async function load() {
    try {
      const [n, t] = await Promise.all([api.nodes(), api.types()])
      nodes.value = n
      types.value = t.types
      error.value = null
    } catch (e: any) {
      error.value = `Could not load the node catalog: ${e.message}`
    }
  }

  function color(type?: string | null): string {
    return (type && typeById.value.get(type)?.color) || '#9e9e9e'
  }

  return { nodes, types, error, byId, typeById, categories, load, color }
})
