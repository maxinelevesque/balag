import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { secondsAt } from './dist/clock.js'
import { randomStream } from './dist/random.js'

test('performed event timing agrees with the Python score', () => {
  for (const name of ['performance-source15', 'spatial-nrt-study/source']) {
    const { time, events } = JSON.parse(readFileSync('golden/' + name + '.json'))
    assert.ok(events.length)
    for (const e of events) {
      assert.ok(Math.abs(secondsAt(time, e.performed_at_q) - e.onset_seconds) <= 1e-6, e.id)
      const [a, b] = e.performed_at_q, [c, d] = e.gate
      assert.ok(Math.abs(secondsAt(time, [a*d + b*c, b*d]) - e.end_seconds) <= 1e-6, e.id)
    }
  }
})

test('fast alternating ramps, fractional knots and release tails', () => {
  const {time, probes} = JSON.parse(readFileSync('clock-vectors.json'))
  for (const [at, seconds] of probes) {
    assert.ok(Math.abs(secondsAt(time, at) - seconds) <= 1e-6, String(at))
  }
})

test('PCG32 address stream matches independent integer vectors', () => {
  const next = randomStream(42, 'track:lead/note:arrival')
  assert.deepEqual(Array.from({length: 6}, next),
    [352483016, 2702910852, 2396743312, 1610762992, 1178902153, 2812208384])
})
