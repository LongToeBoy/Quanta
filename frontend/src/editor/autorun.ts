/** Nodes only start on their own when their power switch is on; everything is off by default. Sources (clocks,
 * devices) run once the graph does, whatever their switch says, because they are where external events enter. */
interface Doc { nodes?: { type: string; disabled?: boolean; auto_run?: boolean | null }[]; subgraphs?: Record<string, { nodes?: Doc['nodes'] }> }

const STRUCTURAL = ['core.subgraph', 'core.group_input', 'core.group_output']

/** Does running this workflow have anything to start? False when every real node is off and none is a source. */
export function hasAutoNode(doc: Doc, isSource: (type: string) => boolean = () => false, structural: string[] = STRUCTURAL): boolean {
  const lists = [doc.nodes ?? [], ...Object.values(doc.subgraphs ?? {}).map((d) => d.nodes ?? [])]
  return lists.some((ns) => ns.some((n) => !n.disabled && !structural.includes(n.type) && (n.auto_run === true || isSource(n.type))))
}
