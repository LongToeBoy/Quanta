import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  bezierPath, choose, clampMenu, connectionFor, dropTarget, menuRows, moveActive, nearestWithin, opensMenu, placeNode,
  planRewire, rewireEdge, rewired, searchCandidates, visibleCandidates, withConnection, withoutEdge,
} from '../src/editor/connect.ts'
import type { EdgeLike, RewireDrop } from '../src/editor/connect.ts'
import { emptyHidden } from '../src/editor/palette.ts'
import type { CompatibleNode } from '../src/types.ts'

const add: CompatibleNode = { type: 'quanta.math.add', display_name: 'Add', category: 'Math', owner: 'quanta.math',
  ports: [{ port: 'a', kind: 'data', type: 'core.float' }, { port: 'b', kind: 'data', type: 'core.float' }] }
const neg: CompatibleNode = { type: 'quanta.math.negate', display_name: 'Negate', category: 'Math', owner: 'quanta.math',
  ports: [{ port: 'x', kind: 'data', type: 'core.float' }] }
const print: CompatibleNode = { type: 'quanta.io.print', display_name: 'Print', category: 'Output/Text', owner: 'quanta.io',
  ports: [{ port: 'value', kind: 'data', type: 'core.any' }] }
const all = [print, add, neg]

// forward candidates (side 'out'): the menu lists the backend's answer, nothing else
test('lists every candidate, sorted by name, with no query', () => {
  assert.deepEqual(searchCandidates(all, emptyHidden(), '').map((n) => n.type), ['quanta.math.add', 'quanta.math.negate', 'quanta.io.print'])
})
test('searches by name, category and extension', () => {
  const h = emptyHidden()
  assert.deepEqual(searchCandidates(all, h, 'neg').map((n) => n.display_name), ['Negate'])
  assert.deepEqual(searchCandidates(all, h, 'text').map((n) => n.display_name), ['Print'])
  assert.deepEqual(searchCandidates(all, h, 'quanta.math').map((n) => n.display_name), ['Add', 'Negate'])
  assert.deepEqual(searchCandidates(all, h, 'math add').map((n) => n.display_name), ['Add'])
})
test('name prefix ranks before other matches', () => {
  const printer: CompatibleNode = { ...neg, type: 'x.sprint', display_name: 'Sprint' }
  assert.deepEqual(searchCandidates([printer, print], emptyHidden(), 'print').map((n) => n.display_name), ['Print', 'Sprint'])
})
test('reverse candidates (side in) list outputs the same way', () => {
  const src: CompatibleNode = { type: 'quanta.math.const', display_name: 'Constant', category: 'Math', owner: 'quanta.math',
    ports: [{ port: 'value', kind: 'data', type: 'core.float' }] }
  const rows = menuRows(searchCandidates([src], emptyHidden(), 'const'))
  assert.deepEqual(choose(rows, 0), { kind: 'connect', type: 'quanta.math.const', port: 'value' })
  assert.deepEqual(connectionFor('in', { node: 'sum', port: 'a' }, { node: 'const', port: 'value' }),
    { source: { node: 'const', port: 'value' }, target: { node: 'sum', port: 'a' } })
  assert.deepEqual(connectionFor('out', { node: 'sum', port: 'out' }, { node: 'neg', port: 'x' }),
    { source: { node: 'sum', port: 'out' }, target: { node: 'neg', port: 'x' } })
})
test('empty result', () => {
  assert.deepEqual(menuRows(searchCandidates([], emptyHidden(), '')), [])
  assert.deepEqual(menuRows(searchCandidates(all, emptyHidden(), 'nothing like this')), [])
  assert.deepEqual(choose([], 0), { kind: 'none' })
})
test('closing the menu (Escape, click outside) chooses nothing', () => {
  assert.deepEqual(choose(menuRows(all), -1), { kind: 'none' })
})
test('palette-hidden nodes, extensions and categories are not listed', () => {
  assert.deepEqual(visibleCandidates(all, { ...emptyHidden(), nodes: ['quanta.math.add'] }).map((n) => n.type), ['quanta.io.print', 'quanta.math.negate'])
  assert.deepEqual(visibleCandidates(all, { ...emptyHidden(), extensions: ['quanta.math'] }).map((n) => n.type), ['quanta.io.print'])
  assert.deepEqual(visibleCandidates(all, { ...emptyHidden(), categories: ['Output'] }).map((n) => n.type), ['quanta.math.add', 'quanta.math.negate'])
})

// port choice
test('several compatible ports: a header row and sub-rows; selecting the node never picks a port', () => {
  const rows = menuRows([add])
  assert.deepEqual(rows.map((r) => [r.port?.port ?? null, r.sub]), [[null, false], ['a', true], ['b', true]])
  assert.deepEqual(choose(rows, 0), { kind: 'pick', index: 1 })
  assert.deepEqual(choose(rows, 2), { kind: 'connect', type: 'quanta.math.add', port: 'b' })
})
test('one compatible port: selecting the node connects it', () => {
  const rows = menuRows([neg])
  assert.equal(rows.length, 1)
  assert.deepEqual(choose(rows, 0), { kind: 'connect', type: 'quanta.math.negate', port: 'x' })
})
test('keyboard navigation wraps', () => {
  assert.equal(moveActive(3, 2, 1), 0)
  assert.equal(moveActive(3, 0, -1), 2)
  assert.equal(moveActive(0, 0, 1), -1)
})
test('menu is clamped into the viewport', () => {
  assert.deepEqual(clampMenu({ x: 990, y: 790 }, 300, 200, 1000, 800), { x: 696, y: 596 })
  assert.deepEqual(clampMenu({ x: -5, y: 10 }, 300, 200, 1000, 800), { x: 4, y: 10 })
})
test('created node placement', () => {
  assert.deepEqual(placeNode('out', { x: 100.4, y: 50 }), { x: 100, y: 30 })
  assert.deepEqual(placeNode('in', { x: 100, y: 50 }), { x: -60, y: 30 })
})

// what counts as empty canvas
const at = (...inside: string[]) => ({ closest: (sel: string) => (sel.split(',').some((s) => inside.includes(s.trim())) ? {} : null) })
test('drop classification', () => {
  assert.equal(dropTarget(at('.vue-flow')), 'empty')
  assert.equal(dropTarget(at('.vue-flow', '.vue-flow__node', '.vue-flow__handle')), 'handle')
  assert.equal(dropTarget(at('.vue-flow', '.vue-flow__node')), 'node')
  assert.equal(dropTarget(at('.vue-flow', '.vue-flow__nodesselection')), 'node')
  assert.equal(dropTarget(at('.vue-flow', '.vue-flow__panel')), 'outside')
  assert.equal(dropTarget(at()), 'outside')
  assert.equal(dropTarget(null), 'outside')
})
test('the menu opens only for an unconnected drop on empty canvas', () => {
  assert.equal(opensMenu('empty', false), true)
  assert.equal(opensMenu('empty', true), false)
  for (const t of ['handle', 'node', 'outside'] as const) assert.equal(opensMenu(t, false), false)
})
test('nearest handle within the radius', () => {
  const hs = [{ x: 0, y: 0, id: 'a' }, { x: 10, y: 0, id: 'b' }]
  assert.equal(nearestWithin(hs, { x: 8, y: 1 }, 20)?.id, 'b')
  assert.equal(nearestWithin(hs, { x: 50, y: 50 }, 20), null)
})
test('temporary path runs from the source to the cursor', () => {
  assert.match(bezierPath({ x: 0, y: 0 }, { x: 100, y: 20 }), /^M0,0 C.* 100,20$/)
})

// rewiring
const E = (id: string, source: string, sourceHandle: string, target: string, targetHandle: string): EdgeLike => ({ id, source, sourceHandle, target, targetHandle })
const edges = [E('e1', 'src', 'out', 'sum', 'a'), E('e2', 'src', 'out', 'neg', 'x'), E('e3', 'clk', 'tick', 'sum', '@exec')]
const orig = { node: 'sum', port: 'a' }
const handle = (node: string, port: string, valid = true, kind: 'source' | 'target' = 'target'): RewireDrop => ({ kind: 'handle', handle: kind, at: { node, port }, valid })

test('an occupied data input is picked up; event inputs and free inputs start a normal connection', () => {
  assert.equal(rewireEdge(edges, 'sum', 'a', 'data')?.id, 'e1')
  assert.equal(rewireEdge(edges, 'sum', '@exec', 'event'), null)
  assert.equal(rewireEdge(edges, 'sum', 'b', 'data'), null)
})
test('Escape, blur, outside and node-body drops restore the original edge', () => {
  for (const kind of ['cancel', 'outside', 'node'] as const) assert.deepEqual(planRewire(orig, { kind }), { action: 'restore' })
})
test('drop on the same input or an output restores; an invalid input restores with a reason', () => {
  assert.deepEqual(planRewire(orig, handle('sum', 'a')), { action: 'restore' })
  assert.deepEqual(planRewire(orig, handle('other', 'out', true, 'source')), { action: 'restore' })
  assert.equal(planRewire(orig, handle('neg', 'x', false)).action, 'restore')
  assert.ok((planRewire(orig, handle('neg', 'x', false)) as { reason?: string }).reason)
})
test('drop on empty canvas disconnects and opens no menu', () => {
  assert.deepEqual(planRewire(orig, { kind: 'empty' }), { action: 'disconnect' })
  assert.deepEqual(withoutEdge(edges, 'e1').map((e) => e.id), ['e2', 'e3'])
})
test('drop on a valid input is checked, then rewired in one step', () => {
  assert.deepEqual(planRewire(orig, handle('sum', 'b')), { action: 'check', target: { node: 'sum', port: 'b' } })
  const next = rewired(edges, 'e1', E('n', 'src', 'out', 'sum', 'b'), 'data')
  assert.deepEqual(next.map((e) => e.id), ['e2', 'e3', 'n'])
})
test('an occupied target input is replaced in the same step', () => {
  const next = rewired(edges, 'e1', E('n', 'src', 'out', 'neg', 'x'), 'data')
  assert.deepEqual(next.map((e) => e.id), ['e3', 'n'])
})
test('event inputs fan in: nothing is replaced', () => {
  const next = withConnection(edges, E('n', 'src', '@done', 'sum', '@exec'), 'event')
  assert.deepEqual(next.map((e) => e.id), ['e1', 'e2', 'e3', 'n'])
})
test('cardinality: a data input never has two edges; output fan-out is kept', () => {
  let es = edges
  es = withConnection(es, E('n1', 'other', 'out', 'sum', 'a'), 'data')
  es = withConnection(es, E('n2', 'src', 'out', 'sum', 'b'), 'data')
  es = rewired(es, 'n2', E('n3', 'src', 'out', 'sum', 'a'), 'data')
  const into = (node: string, port: string) => es.filter((e) => e.target === node && e.targetHandle === port).length
  assert.equal(into('sum', 'a'), 1)
  assert.equal(into('sum', 'b'), 0)
  assert.equal(es.filter((e) => e.source === 'src' && e.sourceHandle === 'out').length, 2)
})
test('an existing id is not added twice', () => {
  assert.equal(withConnection(edges, E('e2', 'x', 'y', 'z', 'w'), 'data'), edges)
})
test('cancelling leaves the edges untouched', () => {
  const before = JSON.stringify(edges)
  assert.equal(planRewire(orig, { kind: 'cancel' }).action, 'restore')
  assert.equal(JSON.stringify(edges), before)
})
