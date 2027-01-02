import type { NodeInstance, ParamDef } from './types'
import { useCatalog } from './stores/catalog'
import { useWorkflow } from './stores/workflow'

export interface ExposedParam { name: string; label: string; def: ParamDef }

/** The parameters a subgraph instance exposes, with the definition of the inner parameter each one drives. */
export function exposedParams(inst: NodeInstance): ExposedParam[] {
  const workflow = useWorkflow()
  const catalog = useCatalog()
  const d = inst.subgraph ? workflow.meta.subgraphs?.[inst.subgraph] : undefined
  if (!d) return []
  const inner = workflow.defNodes(inst.subgraph!)
  return d.parameters.map((x) => {
    const n = (inner.length ? inner : d.nodes).find((m) => m.id === x.node)
    const pd = n ? catalog.byId.get(n.type)?.parameters.find((q) => q.name === x.parameter) : undefined
    const base: ParamDef = pd ?? { name: x.parameter, display_name: x.parameter, type: 'str', default: undefined, description: '' }
    const innerValue = n?.parameters?.[x.parameter]
    return { name: x.name, label: x.display_name || x.name, def: { ...base, default: innerValue ?? base.default, description: x.description || base.description } }
  })
}

/** Parameters worth editing right on the node: exposed ones of a subgraph, and the value of a plain number constant. */
export function quickParams(inst: NodeInstance, isSub: boolean): ExposedParam[] {
  if (isSub) return exposedParams(inst)
  const def = useCatalog().byId.get(inst.type)
  if (!def || def.inputs.length || def.event_inputs.length) return []
  const p = def.parameters.find((q) => q.name === 'value' && (q.type === 'int' || q.type === 'float'))
  return p && def.category === 'Math/Constants' ? [{ name: p.name, label: '', def: p }] : []
}
