import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '../api'
import type { NodeDef, PortKind, TypeInfo } from '../types'

export const CONTROL_IN = ['@exec', '@publish']
export const CONTROL_OUT = ['@done', '@error']

export const useCatalog = defineStore('catalog', () => {
  const nodes = ref<NodeDef[]>([])
  const types = ref<TypeInfo[]>([])
  const error = ref<string | null>(null)

  const byId = computed(() => new Map(nodes.value.map((n) => [n.identifier, n])))
  const typeById = computed(() => new Map(types.value.map((t) => [t.id, t])))
  const categories = computed(() => {
    const groups = new Map<string, NodeDef[]>()
    for (const n of nodes.value) {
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

  /** 'data' or 'event' (control ports are event ports), or null when the port does not exist. */
  function portKind(nodeType: string, port: string, side: 'in' | 'out'): PortKind | null {
    const d = byId.value.get(nodeType)
    if (!d) return null
    if (side === 'in') {
      if (d.inputs.some((p) => p.name === port)) return 'data'
      if (CONTROL_IN.includes(port) || d.event_inputs.some((p) => p.name === port)) return 'event'
    } else {
      if (d.outputs.some((p) => p.name === port)) return 'data'
      if (CONTROL_OUT.includes(port) || d.event_outputs.some((p) => p.name === port)) return 'event'
    }
    return null
  }

  function portType(nodeType: string, port: string, side: 'in' | 'out'): string | undefined {
    const d = byId.value.get(nodeType)
    return (side === 'in' ? d?.inputs : d?.outputs)?.find((p) => p.name === port)?.type
  }

  return { nodes, types, error, byId, typeById, categories, load, color, portKind, portType }
})
