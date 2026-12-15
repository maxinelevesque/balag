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
      const [a, b] = e.performed_at_q,
        [c, d] = e.gate
      assert.ok(Math.abs(secondsAt(time, [a * d + b * c, b * d]) - e.end_seconds) <= 1e-6, e.id)
    }
  }
})

test('fast alternating ramps, fractional knots and release tails', () => {
  const { time, probes } = JSON.parse(readFileSync('clock-vectors.json'))
  for (const [at, seconds] of probes) {
    assert.ok(Math.abs(secondsAt(time, at) - seconds) <= 1e-6, String(at))
  }
})

test('PCG32 address stream matches independent integer vectors', () => {
  const next = randomStream(42, 'track:lead/note:arrival')
  assert.deepEqual(
    Array.from({ length: 6 }, next),
    [352483016, 2702910852, 2396743312, 1610762992, 1178902153, 2812208384],
  )
})

import { plan } from './dist/plan.js'
import { voice, envelope } from './dist/dsp.js'
const fixture = (name) => JSON.parse(readFileSync('golden/' + name + '.json'))

test('all Tier 1 studies synthesize finite nonzero samples including connected updates', () => {
  for (const name of [
    'techno',
    'controls-study',
    'modulation-study',
    'expression-controls-study',
    'routing-automation-study',
    'performance-source15',
    'production-controls-study',
    'voice-controls-study',
    'buses-study',
  ]) {
    const { parts, report } = plan(fixture(name))
    assert.deepEqual(report, [])
    for (const part of parts) {
      const row = part.voices[0],
        at = row.attack.onset_seconds
      const v = voice(part, row, 24000, {})
      let peak = 0
      for (let i = 0; i < 12000 && at + i / 24000 < v.end; i++)
        peak = Math.max(peak, Math.abs(v.sample(at + i / 24000)))
      assert.ok(Number.isFinite(peak) && peak > 0, name + '/' + part.track.id)
    }
  }
})
test('fallback, invalid clock and unknown shared insert are explicit', () => {
  const b = fixture('circuit-voice')
  assert.equal(plan(b).parts.length, 0)
  assert.equal(
    plan(b, { fallbacks: { lead: fixture('techno').instruments.bass } }).report[0].action,
    'fallback',
  )
  b.master_effects = [{ op: 'unknown', id: 'extra' }]
  assert.equal(plan(b).report[0].action, 'blocked')
  b.time.knots[1].seconds++
  assert.throws(() => plan(b), /tempo/)
})
test('short gate captures the current attack level', () => {
  const v = envelope({ type: 'adsr', attack: 1, decay: 0.2, sustain: 0.5, release: 0.2 }, 0.1, Number)
  assert.ok(Math.abs(v.value(0.1) - v.value(0.1 - 1e-9)) < 1e-6)
  assert.equal(v.value(0.31), 0)
})

import { quantize } from './dist/transport.js'
test('quantization follows the playing tempo map at and between bar lines', () => {
  const b = fixture('performance-source15')
  assert.equal(quantize(b, 0, 'nextBar'), 2.5)
  assert.equal(quantize(b, 2.5, 'nextBar'), 6)
  assert.equal(quantize(b, 2.51, 'nextBeat'), 3.28125)
  assert.equal(quantize(b, 3, { seconds: 1 }), 3)
})
