import { granular } from './grains.js'
import { clamp, db, envelope, filter, graph, hz, tau, type Part, type Spec } from './dsp.js'
import { randomStream } from './random.js'

type Read = (x: any) => number
// Interpolate control-rate changes on the processing clock. Stepping a PM
// index or morph position creates sidebands even on an otherwise steady note.
function parameter(key: number | string, read: Read, quantum: number) {
  if (typeof key === 'number') return () => key
  let target = read(key),
    value = target,
    left = 0,
    delta = 0
  return () => {
    const next = read(key)
    if (next !== target) {
      target = next
      left = quantum
      delta = (next - value) / left
    }
    const current = value
    if (left) value = --left === 0 ? target : value + delta
    return current
  }
}
function operators(p: Spec, a: Spec, v: Spec, read: Read, rate: number) {
  const signals: Spec = Object.create(null)
  const bank = p.routing.evaluation_order.map((id: string) => {
    const op = p.operators.find((o: Spec) => o.id === id)
    const links = p.routing.links
      .filter((l: Spec) => l.target === id)
      .map((l: Spec) => ({
        source: l.source,
        amount: parameter(l.index_radians, read, 64),
      }))
    const env = envelope(op.envelope, a.end_seconds - a.onset_seconds, read)
    const cents = op.detune_cents ?? 0
    const staticTuning =
      typeof cents === 'number' && typeof op.tuning.value === 'number'
        ? op.tuning.value * 2 ** (cents / 1200)
        : undefined
    const ratio = op.tuning.mode === 'ratio'
    const key = op.key_scale,
      floor = op.touch?.floor ?? 1
    let phase = 0,
      raw = 0,
      pitch = NaN,
      touch = NaN,
      response = 1,
      keyGain = 1
    return (t: number) => {
      const tuning = staticTuning ?? read(op.tuning.value) * 2 ** (read(cents) / 1200)
      const f = ratio ? tuning * v.$frequency : tuning
      let pm = raw * read(op.feedback_radians ?? 0)
      for (const link of links) pm += signals[link.source] * link.amount()
      raw = Math.sin(phase + pm)
      phase = (phase + (tau * f) / rate) % tau
      if (v.$touch !== touch) {
        touch = v.$touch
        response = floor + (1 - floor) * touch ** (op.touch?.curve ?? 1)
      }
      if (key && v.$frequency !== pitch) {
        pitch = v.$frequency
        const oct = Math.log2(pitch / 440) + (69 - key.breakpoint_midi) / 12
        keyGain = db(
          Math.abs(oct) * (oct < 0 ? (key.low_db_per_octave ?? 0) : (key.high_db_per_octave ?? 0)),
        )
      }
      signals[id] = raw * env.value(t) * read(op.level) * response * keyGain
    }
  })
  return (t: number) => {
    for (const op of bank) op(t)
    let y = 0
    for (const c of p.routing.carriers) y += signals[c.operator] * c.gain
    return y
  }
}
function spectral(p: Spec, v: Spec, read: Read, rate: number) {
  const spec = p.spectrum
  const position = parameter(spec.position ?? 0, read, 64)
  const tables = spec.frames?.map((id: string) => p.wavetables[id].partials) ?? [spec.partials]
  let phase = 0
  function sum(i: number, f: number) {
    let y = 0
    for (const h of tables[i]) {
      const ratio = h.harmonic ?? h.ratio
      if (f * ratio < 0.45 * rate)
        y += read(h.level) * Math.sin(tau * (phase * ratio + (h.phase_cycles ?? 0)))
    }
    return y
  }
  return () => {
    const f = v.$frequency * read(spec.tuning_ratio ?? 1)
    const x = clamp(position()) * (tables.length - 1)
    const i = Math.floor(x),
      mix = x - i
    const y = sum(i, f) * (1 - mix) + (mix ? mix * sum(i + 1, f) : 0)
    phase += f / rate
    return y * read(spec.gain ?? 1)
  }
}

function body(spec: Spec, v: Spec, read: Read, rate: number, continuous = true) {
  if (spec.kind === 'pluck') {
    const memory = new Float32Array(Math.ceil(0.1 * rate) + 2)
    let head = 0,
      last = 0,
      dc = 0,
      age = 0
    return (input: number) => {
      const f = clamp(v.$frequency * read(spec.tuning_ratio ?? 1), 20, rate * 0.25)
      const damping = read(spec.damping)
      const omega = (tau * f) / rate
      const lag = Math.atan2(damping * Math.sin(omega), 1 - damping * Math.cos(omega)) / omega
      const delay = clamp(rate / f - lag, 2, memory.length - 1)
      const pos = (head + memory.length - delay) % memory.length,
        i = Math.floor(pos)
      const y = memory[i] + (memory[(i + 1) % memory.length] - memory[i]) * (pos - i)
      const filtered = y + (last - y) * damping
      memory[head] =
        (age++ < delay ? input : 0) +
        filtered * 10 ** ((-3 * delay) / (rate * read(spec.decay_seconds)))
      head = (head + 1) % memory.length
      dc = filtered - last + 0.995 * dc
      last = filtered
      return dc * read(spec.gain ?? 0.5)
    }
  }
  const modes = spec.modes.map((m: Spec) => {
    let y1 = 0,
      y2 = 0,
      initialize = !continuous
    return (x: number, f: number, scale: number) => {
      // The impulse is present both when the filter is initialized and
      // on its first tick. Continuous excitation keeps zero initial state.
      if (initialize) {
        y1 = x
        initialize = false
      }
      const phase = (tau * f * m.ratio) / rate
      if (phase > tau * 0.45) return 0
      const radius = 10 ** (-3 / (rate * m.decay_seconds * scale))
      const square = radius * radius
      const y = x + ((4 * square * Math.cos(phase)) / (1 + square)) * y1 - square * y2
      const output = 0.5 * (y - y2)
      y2 = y1
      y1 = y
      return m.level * output
    }
  })
  const normalization = continuous ? 24000 / rate : 1
  return (x: number) => {
    let y = 0
    const f = v.$frequency * read(spec.tuning_ratio ?? 1)
    for (const m of modes) y += m(x, f, read(spec.decay_scale ?? 1))
    return y * read(spec.gain ?? 0.5) * normalization
  }
}

export function interpolate(data: Float32Array, position: number) {
  const i = Math.floor(position)
  return (data[i] ?? 0) * (1 - position + i) + (data[i + 1] ?? 0) * (position - i)
}
export function instrument(part: Part, a: Spec, v: Spec, read: Read, rate: number, channel: number) {
  const p = part.patch
  let render: (t: number) => number = () => 0
  if (p.granular) render = granular(part, a, v, read, rate, channel)
  else if (p.operators) render = operators(p, a, v, read, rate)
  else if (p.spectrum) render = spectral(p, v, read, rate)
  else if (p.nodes) render = graph(part, a, rate, v)
  else if (p.excitation) {
    const e = p.excitation,
      process = body(p.resonator, v, read, rate, e.kind !== 'impulse')
    const next = randomStream(part.seed, a.note_ids[0] + '/excitation'),
      low = filter(rate, false)
    let frame = 0
    render = (t) => {
      let x = 0
      if (e.kind === 'impulse') x = Number(frame++ === 0)
      else if (t < read(e.seconds)) {
        const excitation =
          e.kind === 'sample'
            ? interpolate(part.media![e.sample][0], t * part.mediaRate!)
            : next() / 2147483648 - 1
        const burst = 1 - Math.expm1((-4 * t) / read(e.seconds)) / Math.expm1(-4)
        x = low(excitation, Math.min(read(e.cutoff_hz ?? 10000), rate * 0.45)) * burst
      }
      return process(x * read(e.level) * v.$touch ** (e.touch_curve ?? 1))
    }
  }
  if (p.multisample || p.sample) {
    const selection = part.track.sample_attacks?.find((x: Spec) => x.attack_id === a.id)
    const data = part.media![selection?.sample ?? p.sample]
    const loop = selection?.loop
    const scale = part.mediaRate! / (rate * hz(selection?.root_midi ?? 69))
    const samples = data[channel] ?? data[0]
    const synth = render
    let pos = 0
    render = (t) => {
      let x = interpolate(samples, pos)
      if (loop && loop.crossfade_frames && pos >= loop.end_frame - loop.crossfade_frames) {
        const fade = pos - loop.end_frame + loop.crossfade_frames
        x += ((interpolate(samples, loop.start_frame + fade) - x) * fade) / loop.crossfade_frames
      }
      pos += v.$frequency * scale
      if (loop && pos >= loop.end_frame) {
        const start = loop.start_frame + loop.crossfade_frames
        pos = start + ((pos - loop.end_frame) % (loop.end_frame - start))
      }
      return (
        x *
          read(p.sample_gain ?? 1) *
          db(selection?.gain_db ?? 0) *
          (p.multisample && data.length === 1 ? Math.SQRT1_2 : 1) +
        synth(t) * read(p.hybrid_gain ?? 0)
      )
    }
  }
  for (const s of p.body_processors ?? []) {
    const process = body(s, v, read, rate),
      prev = render
    render = (t) => {
      const x = prev(t)
      return x + (process(x) - x) * read(s.wet ?? 1)
    }
  }
  for (const s of p.wave_processors ?? []) {
    let previous = 0,
      dc = 0
    const pole = Math.exp((-tau * 20) / rate)
    const cutoff = parameter(s.frequency ?? 0, read, 64)
    const process = filter(rate, s.kind === 'highpass'),
      prev = render
    render = (t) => {
      const x = prev(t),
        driven = x * read(s.drive ?? 1) + read(s.bias ?? 0)
      let y =
        s.kind === 'tanh'
          ? Math.tanh(driven)
          : s.kind === 'fold'
            ? 1 - Math.abs(((((driven + 1) % 4) + 4) % 4) - 2)
            : process(x, Math.min(cutoff(), rate * 0.45), read(s.rq ?? 1))
      if ((s.kind === 'tanh' || s.kind === 'fold') && s.dc_block !== false) {
        dc = y - previous + pole * dc
        previous = y
        y = dc
      }
      return (x + (y - x) * read(s.wet ?? 1)) * read(s.gain ?? 1)
    }
  }
  return render
}
