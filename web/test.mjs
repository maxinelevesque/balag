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

test('PM, feedback, resonators, plucks, wavetables and additive voices are finite and audible', () => {
  for (const name of ['operator-palette-study', 'resonant-palette-study', 'waveform-palette-study']) {
    const { parts, report } = plan(fixture(name))
    assert.deepEqual(report, [])
    for (const part of parts) {
      const row = part.voices[0],
        v = voice(part, row, 24000, {})
      let peak = 0
      for (let i = 0; i < 4800; i++)
        peak = Math.max(peak, Math.abs(v.sample(row.attack.onset_seconds + i / 24000)))
      assert.ok(peak > 0 && Number.isFinite(peak), part.patch.id)
    }
  }
})

test('sample loop, round-robin selection and release stay tied to the attack', () => {
  const part = plan(fixture('performance-source15')).parts[0]
  const row = part.voices[0],
    a = row.attack
  part.patch = {
    family: 'multisample',
    multisample: {},
    envelope: { type: 'adsr', attack: 0.001, decay: 0.001, sustain: 1, release: 0.001 },
  }
  part.track.sample_attacks = [
    {
      attack_id: a.id,
      sample: 'body',
      release_sample: 'end',
      release_gain_db: 0,
      root_midi: 69,
      loop: { start_frame: 1, end_frame: 4, crossfade_frames: 1 },
    },
  ]
  part.media = { body: [new Float32Array([0, 0.2, 0.2, 0.2])], end: [new Float32Array(500).fill(-0.5)] }
  part.mediaRate = 24000
  const v = voice(part, row, 24000, {})
  for (let i = 0; i < 256; i++) v.sample(a.onset_seconds + i / 24000)
  assert.ok(v.sample(a.onset_seconds + 0.05) > 0)
  assert.ok(v.sample(a.end_seconds + 0.002) < 0)
})

test('a held pitch changes inside the first control quantum', () => {
  const part = plan(fixture('performance-source15')).parts[0]
  part.patch = {
    family: 'graph',
    envelope: { type: 'adsr', attack: 0.00001, decay: 0.001, sustain: 1, release: 0.01 },
    nodes: [{ op: 'multiply', id: 'pitch', a: '$frequency', b: 1 }],
    output: 'pitch',
  }
  const row = part.voices[0]
  row.attack.pitch_segments = [{ seconds: 1, target_midi: 74 }]
  const v = voice(part, row, 48000, {})
  const at = row.attack.onset_seconds
  v.sample(at)
  assert.ok(v.sample(at + 1 / 48000) < v.sample(at + 2 / 48000))
})

import { webPosition } from './dist/spatial.js'
import { depth } from './dist/depth.js'
test('balag coordinates map to browser axes', () => {
  assert.deepEqual(webPosition([2, 3, 4]), [-3, 4, -2])
})
test('grain scatter is repeatable, stereo and bounded', () => {
  const b = fixture('granular-controls-study')
  assert.match(plan(b).report[0].reason, /asset:/)
  b.assets['owned-source'] = { status: 'bound', sha256: '0'.repeat(64), url: 'assets/' + '0'.repeat(64) }
  const part = plan(b).parts[0]
  Object.assign(part.patch.granular, {
    output_channels: 2,
    pan_spread: 1,
    position_spread: 0.4,
    interpolation: 'cubic',
  })
  part.mediaRate = 24000
  part.media = { 'owned-source': [Float32Array.from({ length: 1200 }, (_, i) => Math.sin(i * 0.2))] }
  const render = (ch) => {
    const v = voice(part, part.voices[0], 24000, {}, ch)
    return Float32Array.from({ length: 5000 }, (_, i) => v.sample(i / 24000))
  }
  const left = render(0)
  assert.ok(left.every(Number.isFinite))
  assert.deepEqual(left, render(0))
  assert.notDeepEqual(left, render(1))
})
test('tape echoes start at the authored delay and recirculate', () => {
  const e = {
    op: 'tape_echo',
    delay_seconds: 0.02,
    oversample: 1,
    feedback: 0.5,
    damping_hz: 2000,
    drive_db: 0,
    wow_hz: 0.3,
    wow_depth_seconds: 0,
    flutter_hz: 6,
    flutter_depth_seconds: 0,
    phase_cycles: 0,
  }
  const process = depth(e, 24000, 0)
  const pcm = Array.from({ length: 1000 }, (_, i) => process(Number(i === 0), i / 24000))
  assert.equal(
    pcm.findIndex((x) => x > 0),
    480,
  )
  assert.ok(pcm[960] > 0 && pcm[960] < pcm[480])
})
