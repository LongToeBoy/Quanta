# Frontend reference (agent)

Vue 3 + Pinia + Vue Flow (`@vue-flow/core`), TypeScript, Vite. Source `frontend/src`. No lint script: verification is `npm --prefix frontend run build` (`vue-tsc -b && vite build`); `npm run typecheck` for types only. `npm --prefix frontend test` runs `node --test tests/` (Node's built-in runner, needs Node >= 22.18 for native TypeScript) on framework-free modules under `src/editor/`; such modules must not import `vue` and use explicit `.ts` extensions for relative value imports. Dev server `npm --prefix frontend run dev` (127.0.0.1:5173, proxies `/api` incl. WebSocket to `QUANTA_BACKEND` or `http://127.0.0.1:8765`). Production: `frontend/dist`, served by `quanta serve`.

The frontend holds no computational data; it renders definitions from `/api/nodes`, `/api/types`, and engine events from `/api/ws`. The backend validation is authoritative.

## Files

| File | Role |
|---|---|
| `main.ts`, `App.vue` | bootstrap; layout, canvas, global shortcuts (`canvasShortcut`), file/run actions, load/save |
| `api.ts` | all HTTP wrappers and `connectEvents` (WebSocket). Add endpoint calls here |
| `types.ts` | TS mirrors of backend JSON (`NodeInstance`, `Workflow`, definitions) |
| `stores/workflow.ts` | editor document: nodes/edges, load/apply (normalizes `auto_run`), subgraph navigation (`Crumb`), add/remove/paste, dirty + revalidate watcher |
| `stores/runtime.ts` | run status, node states/stats/displays/logs, `autoRun` map, `setAutoRun`; consumes WebSocket events |
| `stores/catalog.ts` | node/type definitions, control port names (`CONTROL_IN`, `CONTROL_OUT`), `SUBGRAPH`, `GROUP_INPUT/OUTPUT` ids |
| `stores/palette.ts`, `editor/palette.ts` | palette visibility and tree building |
| `stores/dashboard.ts`, `components/Dashboard.vue` | dashboard layout of displays/controls |
| `components/QuantaNode.vue` | node card: header (title, auto-run power button), ports, parameters preview, `.qn-display` |
| `components/QuantaGroup.vue` | group/subgraph visual container |
| `components/Inspector.vue`, `ParamField.vue`, `PortEditor.vue`, `CodeEditor.vue` | parameter and port editing |
| `components/Palette.vue`, `PaletteSettings.vue` | node palette |
| `components/MenuBar.vue`, `editor/menu.ts`, `Toolbar.vue` | menus (keyboard navigation logic in `menu.ts`), toolbar |
| `editor/clipboard.ts` | copy/paste with id/port renaming |
| `components/ConnectMenu.vue` | searchable menu of compatible nodes, opened when a port drag ends on empty canvas |
| `editor/connect.ts` | framework-free logic for drag-to-create and rewiring: candidate search/ranking (palette visibility via `isHidden`), menu rows and port choice, drop classification, rewire plan, edge-list transforms (`withConnection`, `rewired`, `withoutEdge`) used by the workflow store |
| `frontend/tests/connect.test.ts` | `node:test` tests for `editor/connect.ts` |
| `components/VizView.vue`, `viz/plot.ts` | plots and display kinds; backend contract in docs/VISUALIZATION.md |
| `components/ControlWidget.vue` | widgets for `quanta.controls` nodes |
| `components/Extensions.vue`, `TrustDialog.vue`, `HelpDialog.vue`, `SubgraphPanel.vue` | dialogs and panels |
| `style.css` | global styles and CSS variables |

## Conventions

- Vue Flow classes: `nodrag` on interactive elements inside a node, `nowheel` to keep wheel events from zooming the canvas.
- Document edits go through `stores/workflow.ts` so the dirty flag and revalidation fire. Run-time-only UI state goes in `stores/runtime.ts`.
- Saved workflows always carry explicit `auto_run` booleans written by the editor; the editor loads a node without it as off, and palette-created nodes start off. Pressing Run on a canvas with no node on and no source node (sources run regardless of the switch) shows `AutoOffDialog` (`editor/autorun.ts: hasAutoNode`); the engine and headless `quanta run` still treat a missing field as on.
- Structural nodes (subgraph instance, Group Input/Output) and missing-type nodes have no auto-run switch (backend flattens subgraphs).
- A change to a backend JSON shape needs `types.ts` + store updates in the same task.
- There is no undo in the editor. Compound edits are single synchronous store actions (`connect`, `createConnectedNode`, `rewire`, `disconnect` in `stores/workflow.ts`) so an undo stack could later record each as one step.
- Port compatibility for the drag-to-create menu comes only from `POST /api/compatible-nodes` (`api.compatibleNodes`); `api.checkConnection` is still called before any connection is created. Do not add type matching in the frontend.
- `App.vue` detects drags from occupied data inputs with a capture-phase `mousedown` on the canvas and handles them itself (Vue Flow never sees them); the edge is only hidden (`hidden` on the Vue Flow edge) until the drop is resolved.
