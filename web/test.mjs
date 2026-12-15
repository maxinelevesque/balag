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
  b.assets['owned-source'] = {
    status: 'bound',
    sha256: '0'.repeat(64),
    url: 'assets/' + '0'.repeat(64),
  }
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

import { renderRow } from './dist/dsp.js'
import { reverb } from './dist/depth.js'

test('legacy output uses whole blocks without moving score events or performed voices', () => {
  const legacy = plan(fixture('buses-study')).parts[0]
  const first = legacy.voices[0]
  assert.equal(renderRow(legacy, first, 24000).attack.onset_seconds, -48 / 24000)
  assert.equal(first.attack.onset_seconds, 0)
  const performed = plan(fixture('performance-source15')).parts[0]
  assert.equal(renderRow(performed, performed.voices[0], 48000), performed.voices[0])
})

test('compressor follows the linked input peak before thresholding', () => {
  const compressor = depth(
    {
      op: 'compressor',
      attack_seconds: 0.01,
      release_seconds: 0.1,
      threshold_dbfs: -20,
      ratio: 2,
      knee_db: 0,
      makeup_gain_db: 0,
    },
    24000,
    0,
  )
  assert.equal(compressor(1, 0, 1), 1)
  let gain
  for (let i = 1; i < 240; i++) gain = compressor(1, i / 24000, 1)
  assert.ok(Math.abs(gain - Math.sqrt(0.1 / (1 - Math.exp(-1)))) < 1e-10)
})

test('the first reverb line sends the mid signal to both outputs before damping', () => {
  const room = reverb(
    { room_size: 1, predelay_seconds: 0.01, decay_seconds: 1, damping_hz: 3000 },
    24000,
  )
  const first = 240 + Math.round(0.0297 * 24000)
  for (let i = 0; i < first; i++) assert.deepEqual([...room(Number(i === 0), 0)], [0, 0])
  assert.deepEqual([...room(0, 0)], [0.25, 0.25])
})

test('stereo motion uses the same equal-power angle as the reference', () => {
  const motion = { op: 'stereo_motion', position: 0.5, depth: 0, phase_cycles: 0, rate_hz: 0.2 }
  const left = depth(motion, 24000, 0)(1, 0, 0)
  const right = depth(motion, 24000, 1)(1, 0, 0)
  assert.ok(Math.abs(left - Math.SQRT2 * Math.cos((3 * Math.PI) / 8)) < 1e-10)
  assert.ok(Math.abs(left * left + right * right - 2) < 1e-10)
})

test('audio-rate PCG retains all carries over a long noise stream', () => {
  const next = randomStream(707, 'snare/noise')
  let state = 14695981039346656037n
  for (const byte of Buffer.from('707/snare/noise'))
    state = BigInt.asUintN(64, (state ^ BigInt(byte)) * 1099511628211n)
  for (let i = 0; i < 48000; i++) {
    const rot = Number(state >> 59n)
    const word = Number(BigInt.asUintN(32, ((state >> 18n) ^ state) >> 27n))
    assert.equal(next(), ((word >>> rot) | (word << (32 - rot))) >>> 0)
    state = BigInt.asUintN(64, state * 6364136223846793005n + 1442695040888963407n)
  }
})

import { decimate } from './dist/decimate.js'
import { instrument } from './dist/families.js'
test('oversampling preserves time and DC gain while rejecting folded partials', () => {
  for (const factor of [2, 4]) {
    const rate = 24000
    const impulse = decimate(factor, rate, (t) => Number(Math.abs(t * rate - 64) < 1e-8))
    const dc = decimate(factor, rate, () => 1)
    const wave = decimate(factor, rate, (t) => Math.sin(2 * Math.PI * t * rate * 0.65))
    const inBand = decimate(factor, rate, (t) => Math.sin(2 * Math.PI * t * rate * 0.2))
    const taps = []
    for (let i = 0; i < 300; i++) {
      taps.push(impulse(i / rate))
      const y = dc(i / rate),
        high = wave(i / rate),
        low = inBand(i / rate)
      if (i < 32) continue
      assert.ok(Math.abs(y - 1) < 1e-10)
      assert.ok(Math.abs(high) < 0.0001)
      assert.ok(Math.abs(low - Math.sin(2 * Math.PI * i * 0.2)) < 0.0001)
    }
    assert.equal(taps.indexOf(Math.max(...taps)), 64)
  }
})
test('modal excitation primes the filter once and tracks the authored impulse level', () => {
  const part = plan(fixture('resonant-controls-study')).parts[0]
  const a = part.voices[0].attack
  const sample = instrument(part, a, { $frequency: 440, $touch: 1 }, Number, 24000, 0)
  const square = 10 ** (-6 / 24000)
  const first = (4 * square * Math.cos((2 * Math.PI * 440) / 24000)) / (1 + square)
  assert.ok(Math.abs(sample(0) - (0.3 * 0.5 * (1 + first)) / 2) < 1e-10)
  assert.ok(Math.abs(sample(1 / 24000) - (0.3 * 0.5 * (first * (1 + first) - square - 1)) / 2) < 1e-10)
})

test('the saw retains its upper partials and omits harmonics above Nyquist', () => {
  const part = plan(fixture('controls-study')).parts[0]
  const a = part.voices[0].attack
  part.patch.nodes = [{ op: 'saw', id: 'osc', frequency: 3000 }]
  part.patch.output = 'osc'
  const sample = instrument(part, a, {}, Number, 24000, 0)
  let dc = 0,
    third = 0
  for (let i = 0; i < 16000; i++) {
    const y = sample(i / 24000)
    if (i >= 12000) {
      dc += y
      third += y * Math.cos((2 * Math.PI * 3 * i) / 8)
    }
  }
  assert.ok(Math.abs(dc / 4000) < 1e-5)
  assert.ok(Math.abs(third / 4000 - 1 / 16) < 0.0001)
})

test('saw bass notes start centered before the leaky integrator settles', () => {
  const part = plan(fixture('techno')).parts.find((part) => part.track.id === 'bass')
  const attack = part.voices[0].attack
  part.patch.output = 'osc'
  for (const frequency of [50, 100, 200]) {
    const sample = instrument(part, attack, { $frequency: frequency }, Number, 48000, 0)
    const period = 48000 / frequency
    let sum = 0
    for (let i = 0; i < period; i++) sum += sample(i / 48000)
    assert.ok(Math.abs(sum / period) < 0.06, frequency + ' Hz, first-cycle mean ' + sum / period)
  }
})
