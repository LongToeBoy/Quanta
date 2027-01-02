import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hasAutoNode } from '../src/editor/autorun.ts'

const n = (auto_run?: boolean | null, extra = {}) => ({ type: 'quanta.math.add', auto_run, ...extra })

test('a workflow with every node off has nothing to start', () => {
  assert.equal(hasAutoNode({ nodes: [n(false), n(false)] }), false)
})
test('unset counts as off', () => assert.equal(hasAutoNode({ nodes: [n(), n(null)] }), false))
test('one node on is enough', () => assert.equal(hasAutoNode({ nodes: [n(false), n(true)] }), true))
test('an empty canvas has nothing to start', () => assert.equal(hasAutoNode({ nodes: [] }), false))
test('disabled and structural nodes do not count', () => {
  assert.equal(hasAutoNode({ nodes: [n(true, { disabled: true }), { type: 'core.subgraph', auto_run: true }] }), false)
})
test('nodes inside a subgraph definition count', () => {
  assert.equal(hasAutoNode({ nodes: [n(false)], subgraphs: { s: { nodes: [n(true)] } } }), true)
})
