/** Nodes only start on their own when their power switch is on; everything is off by default. */
interface Doc { nodes?: { type: string; disabled?: boolean; auto_run?: boolean | null }[]; subgraphs?: Record<string, { nodes?: Doc['nodes'] }> }

const STRUCTURAL = ['core.subgraph', 'core.group_input', 'core.group_output']

/** Does running this workflow have anything to start? False when every real node is off (or there are no nodes). */
export function hasAutoNode(doc: Doc, structural: string[] = STRUCTURAL): boolean {
  const lists = [doc.nodes ?? [], ...Object.values(doc.subgraphs ?? {}).map((d) => d.nodes ?? [])]
  return lists.some((ns) => ns.some((n) => n.auto_run === true && !n.disabled && !structural.includes(n.type)))
}
