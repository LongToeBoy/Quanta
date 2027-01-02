export interface PortDef { name: string; display_name: string; type?: string; description: string; optional?: boolean }
export interface ParamDef {
  name: string; display_name: string; type: string; default: unknown; description: string
  minimum?: number | null; maximum?: number | null; step?: number | null; choices?: unknown[] | null
  unit?: string | null; control?: string | null; language?: string | null; runtime_mutable?: boolean
}
export type Category = 'inputs' | 'outputs' | 'event_inputs' | 'event_outputs'
export interface NodeDef {
  identifier: string; display_name: string; description: string; category: string; version: string
  inputs: PortDef[]; outputs: PortDef[]; event_inputs: PortDef[]; event_outputs: PortDef[]
  control_inputs: { name: string; description: string }[]; control_outputs: { name: string; description: string }[]
  parameters: ParamDef[]
  flags: Record<string, unknown> & { source: boolean; stateful: boolean; auto: string | null; concurrent_safe: boolean; executes_code?: boolean; structural?: boolean }
  dynamic_interface?: Record<Category, boolean>
  default_interface?: PortSpec[] | null
  has_template?: boolean
  /** Declarative UI widget (quanta.controls and any extension): drawn on the node and the dashboard. */
  widget?: { kind: string; parameter?: string; event: string; options?: string } | null
  owner?: string
  /** Id of the extension that registered the node ("core" for built-ins). */
  extension?: string
}
/** One port of a dynamic interface. `id` stays the same across renames. */
export interface PortSpec {
  id: string; name: string; kind: 'data' | 'event'; direction: 'in' | 'out'; type?: string; optional?: boolean
  description?: string; display_name?: string; constraints?: Record<string, unknown>
}
export interface TypeInfo { id: string; display_name: string; color: string; description: string }
export interface Issue {
  severity: 'error' | 'warning'; code: string; message: string; node?: string | null; connection?: string | null
  port?: string | null; path?: string | null; subgraph?: string | null
}
export interface Report { ok: boolean; issues: Issue[]; port_types?: Record<string, Record<string, string>> }
export interface NodeInstance {
  id: string; type: string; version?: string | null; title?: string | null; position: { x: number; y: number }
  parameters: Record<string, unknown>; disabled?: boolean; auto_run?: boolean | null; timing?: Record<string, unknown>
  interface?: PortSpec[] | null; subgraph?: string | null; [k: string]: unknown
}
export interface ConnectionDoc { id?: string | null; source: { node: string; port: string }; target: { node: string; port: string }; [k: string]: unknown }
export interface ExposedParam { name: string; node: string; parameter: string; display_name?: string; description?: string }
export interface GroupDoc { id: string; name: string; color: string; nodes: string[]; x: number; y: number; width: number; height: number }
export interface SubgraphDef {
  id: string; name: string; description: string; category: string; version: string
  interface: PortSpec[]; parameters: ExposedParam[]; nodes: NodeInstance[]; connections: ConnectionDoc[]
  requirements: { extensions: Record<string, string> }; ui: Record<string, any>; source?: { composite: string; version: string } | null
}
export interface WorkflowMeta {
  format: 'quanta.workflow'; schema_version: number; id: string; name: string; description: string
  settings: Record<string, any>; requirements: { extensions: Record<string, string> }
  subgraphs?: Record<string, SubgraphDef>; ui?: Record<string, any>
  [k: string]: any
}
export interface WorkflowDoc extends WorkflowMeta { nodes: NodeInstance[]; connections: ConnectionDoc[] }
export interface CompositeInfo {
  id: string; version: string; name: string; description: string; category: string
  interface: PortSpec[]; parameters: ExposedParam[]; requirements: Record<string, string>
}
export interface Conflict { connection: string; port: string; reason: string; message: string }
export interface InterfaceChange { workflow: WorkflowDoc; applied: boolean; renamed: Record<string, string>; conflicts: Conflict[]; disconnected: string[] }
export interface NodeStats {
  state: string; executions: number; failures: number; total_duration: number; last_duration: number | null
  latency: number | null; rate: number | null; queue_depth: number; queue_max: number; dropped: number
  not_ready: number; superseded: number; domain_crossings: number; counters: Record<string, number>
  error: string | null; traceback: string | null; reason: string | null
  inputs: Record<string, any>; outputs: Record<string, any>
}
export type PortKind = 'data' | 'event'
/** A port of a `/api/compatible-nodes` candidate that the dragged port can connect to. */
export interface CompatiblePort { port: string; kind: PortKind; type: string | null }
export interface CompatibleNode { type: string; display_name: string; category: string; owner: string; ports: CompatiblePort[] }
