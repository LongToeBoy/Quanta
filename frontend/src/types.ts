export interface PortDef { name: string; display_name: string; type?: string; description: string; optional?: boolean }
export interface ParamDef {
  name: string; display_name: string; type: string; default: unknown; description: string
  minimum?: number | null; maximum?: number | null; step?: number | null; choices?: unknown[] | null
  unit?: string | null; control?: string | null; runtime_mutable?: boolean
}
export interface NodeDef {
  identifier: string; display_name: string; description: string; category: string; version: string
  inputs: PortDef[]; outputs: PortDef[]; event_inputs: PortDef[]; event_outputs: PortDef[]
  control_inputs: { name: string; description: string }[]; control_outputs: { name: string; description: string }[]
  parameters: ParamDef[]
  flags: Record<string, unknown> & { source: boolean; stateful: boolean; auto: string | null; concurrent_safe: boolean }
  owner?: string
}
export interface TypeInfo { id: string; display_name: string; color: string; description: string }
export interface Issue { severity: 'error' | 'warning'; code: string; message: string; node?: string | null; connection?: string | null; port?: string | null }
export interface Report { ok: boolean; issues: Issue[] }
export interface NodeInstance {
  id: string; type: string; version?: string | null; title?: string | null; position: { x: number; y: number }
  parameters: Record<string, unknown>; disabled?: boolean; timing?: Record<string, unknown>; [k: string]: unknown
}
export interface ConnectionDoc { id?: string | null; source: { node: string; port: string }; target: { node: string; port: string }; [k: string]: unknown }
export interface WorkflowMeta {
  format: 'quanta.workflow'; schema_version: number; id: string; name: string; description: string
  settings: Record<string, any>; requirements: { extensions: Record<string, string> }
  [k: string]: any
}
export interface WorkflowDoc extends WorkflowMeta { nodes: NodeInstance[]; connections: ConnectionDoc[] }
export interface NodeStats {
  state: string; executions: number; failures: number; total_duration: number; last_duration: number | null
  latency: number | null; rate: number | null; queue_depth: number; queue_max: number; dropped: number
  not_ready: number; superseded: number; domain_crossings: number; counters: Record<string, number>
  error: string | null; traceback: string | null; reason: string | null
  inputs: Record<string, any>; outputs: Record<string, any>
}
export type PortKind = 'data' | 'event'
