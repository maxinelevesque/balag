import { decimate } from './decimate.js'
import { instrument, interpolate } from './families.js'
import { beatAt } from './clock.js'
import type { Time } from './contracts.js'
import { randomStream } from './random.js'

// Dynamic fields come from the source-version-specific descriptors.
export type Spec = Record<string, any>
export type Lane = readonly (readonly [number, number])[]
export const clamp = (x: number, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, x))
export const db = (x: number) => 10 ** (x / 20)
export const hz = (m: number) => 440 * 2 ** ((m - 69) / 12)
export const tau = 2 * Math.PI
export function lane(points: Lane | undefined, x: number, fallback: number) {
  if (!points?.length) return fallback
  let [a, v] = points[0]
  if (x <= a) return v
  for (let i = 1; i < points.length; i++) {
    const [b, w] = points[i]
    if (x <= b) return v + ((w - v) * (x - a)) / (b - a)
    a = b
    v = w
  }
  return v
}

export function envelope(e: Spec, gate: number, resolve: (x: any) => number) {
  if (e.type !== 'segments') {
    const held = e.type === 'adsr'
    e = held
      ? {
          levels: [0, 1, resolve(e.sustain), 0],
          seconds: [resolve(e.attack), resolve(e.decay), resolve(e.release)],
          sustain_node: 2,
          curves: [-4, -4, -4],
          gate: 'note',
        }
      : { levels: [0, 1, 0], seconds: [resolve(e.attack), resolve(e.decay)], curves: [-4, -4] }
  }
  const times: number[] = e.seconds
  const curves = e.curves.map(Number)
  const scales = curves.map((c: number) => (c ? 1 / Math.expm1(c) : 1))
  const split = e.gate === 'note' ? e.sustain_node : times.length
  const run = (t: number, start: number, end: number, v: number) => {
    for (let i = start; i < end; i++) {
      const next = e.levels[i + 1],
        c = curves[i]
      if (t < times[i]) {
        const x = t / times[i]
        return v + (next - v) * (c ? Math.expm1(c * x) * scales[i] : x)
      }
      t -= times[i]
      v = next
    }
    return v
  }
  const captured = run(gate, 0, split, e.levels[0])
  const duration =
    e.gate === 'note'
      ? gate + times.slice(split).reduce((a, b) => a + b, 0)
      : times.reduce((a, b) => a + b, 0)
  return {
    duration,
    value: (t: number) =>
      t >= duration
        ? 0
        : t >= gate && e.gate === 'note'
          ? run(t - gate, split, times.length, captured)
          : run(t, 0, split, e.levels[0]),
  }
}

export function filter(rate: number, high: boolean) {
  let s1 = 0,
    s2 = 0
  return (x: number, frequency: number, rq = Math.SQRT2) => {
    const g = Math.tan(Math.PI * clamp(frequency / rate, 0.00001, 0.49))
    const band = (s1 + g * (x - s2)) / (1 + g * (g + rq))
    const low = s2 + g * band
    s1 = 2 * band - s1
    s2 = 2 * low - s2
    return high ? x - rq * band - low : low
  }
}

export interface Part {
  patch: Spec
  track: Spec
  time: Time
  meter: number
  seed: number
  voices: Spec[]
  media?: Record<string, Float32Array[]>
  mediaRate?: number
}
export function graph(p: Part, a: Spec, rate: number, values: Spec) {
  const read = (x: any) => (typeof x === 'number' ? x : values[x])
  const nodes = p.patch.nodes.map((n: Spec) => {
    let phase = 0
    // The unit impulse at phase zero crosses the full saw discontinuity.
    // Start at its lower edge so each attack avoids a half-scale DC transient.
    let saw = -0.5
    const process = filter(rate, n.op === 'highpass')
    const random = n.op === 'noise' ? randomStream(p.seed, a.note_ids[0] + '/' + n.id) : null
    return (t: number) => {
      let x = 0
      switch (n.op) {
        case 'sine':
        case 'saw': {
          const step = clamp(read(n.frequency) / rate, 0, 0.49)
          if (n.op === 'sine') x = Math.sin(tau * phase)
          else if (step > 0) {
            // Integrate the DC-free Dirichlet kernel. A harmonic count
            // bounded by Nyquist avoids attenuating the upper partials.
            const harmonics = Math.floor(0.5 / step)
            const angle = Math.PI * phase
            const d = Math.sin(angle)
            const impulse =
              Math.abs(d) < 1e-10
                ? 1
                : (Math.sin((2 * harmonics + 1) * angle) / d - 1) / (2 * harmonics)
            saw = 0.999 * saw + impulse
            x = saw
          }
          phase = (phase + step) % 1
          break
        }
        case 'noise':
          x = random!() / 2147483648 - 1
          break
        case 'multiply':
          x = read(n.a) * read(n.b)
          break
        case 'add':
          x = read(n.a) + read(n.b)
          break
        case 'tanh':
          x = Math.tanh(read(n.input))
          break
        case 'highpass':
        case 'lowpass':
          x = process(read(n.input), read(n.frequency))
          break
        case 'pitch_envelope':
          x = read(n.start) * (read(n.end) / read(n.start)) ** clamp(t / read(n.seconds))
          break
      }
      values[n.id] = x
    }
  })
  return (t: number) => {
    for (let i = 0; i < nodes.length; i++) nodes[i](t)
    return values[p.patch.output]
  }
}

// Legacy Out starts at the beginning of the containing synthesis block.
// OffsetOut (granular and performed voices) keeps its within-block offset.
// Derive a private render row so section membership and bundle times stay exact.
export function renderRow(part: Part, row: Spec, rate: number) {
  if (part.track.voices || part.patch.granular) return row
  const hz = rate * (part.patch.quality?.oversample ?? 1)
  const preroll = Math.round(0.05 * hz)
  const block = (t: number) => (Math.floor((t * hz + preroll + 1e-7) / 64) * 64 - preroll) / hz
  const a = row.attack
  return {
    ...row,
    attack: { ...a, onset_seconds: block(a.onset_seconds), end_seconds: block(a.end_seconds) },
  }
}

export function voice(part: Part, row: Spec, rate: number, macros: Spec, channel = 0) {
  const { patch, track, time, meter } = part
  const a = row.attack
  const factor = patch.quality?.oversample ?? 1
  // OffsetOut places attacks at their exact offset. Later control messages
  // land on the server block containing the timestamp including the 50 ms
  // NRT preroll. Preserve the attack's offset when counting elapsed blocks.
  const controlBlock = (s: number) => Math.floor(((s + 0.05) * rate * factor) / 64)
  const origin = controlBlock(a.onset_seconds)
  const controlTime = (s: number) => ((controlBlock(s) - origin) * 64) / (rate * factor)
  const gate = (part.track.voices && controlTime(a.end_seconds)) || a.end_seconds - a.onset_seconds
  const values: Spec = Object.create(null)
  const resolve = (v: any) => (typeof v === 'number' ? v : values[v])
  const params = Object.keys(patch.parameters ?? {})
  const sources: Spec = Object.create(null)
  const mods = Object.keys(patch.modulators ?? {})
  const targets: Spec = Object.create(null)
  let update = a,
    updateIndex = 0,
    pitchIndex = 0,
    pitchStart = 0,
    freq = a.frequency,
    gain = 0
  const macroNames = Object.keys(patch.macros ?? {})
  const startBeat = beatAt(time, a.onset_seconds)
  // Glides are audio-rate MIDI ramps, independent of control-rate modulation.
  let pitchMultiplier = 1
  function pitch(t: number) {
    while (pitchIndex < a.pitch_segments.length) {
      const s = a.pitch_segments[pitchIndex]
      if (t < pitchStart + s.seconds) break
      freq = hz(s.target_midi)
      pitchStart += s.seconds
      pitchIndex++
    }
    const s = a.pitch_segments[pitchIndex]
    return s ? freq * (hz(s.target_midi) / freq) ** ((t - pitchStart) / s.seconds) : freq
  }
  function controls(t: number) {
    const seconds = a.onset_seconds + t
    const beat = beatAt(time, seconds)
    while (updateIndex < a.updates.length && controlTime(a.updates[updateIndex].seconds) <= t + 1e-10)
      update = a.updates[updateIndex++]
    const f = pitch(t)
    for (const k of params)
      values['$param:' + k] = lane(
        track.continuous_parameters?.[k],
        1 + beat / meter,
        update.parameters?.[k] ?? a.parameters?.[k] ?? patch.parameters[k].default,
      )
    for (const m of patch.modulations ?? []) {
      const spec = patch.parameters[m.target],
        k = '$param:' + m.target
      values[k] = clamp(
        values[k] +
          m.depth *
            Math.sin(
              tau *
                ((beat - (m.reset === 'project' ? 0 : startBeat)) / m.period_beats +
                  (m.phase_cycles ?? 0)),
            ),
        spec.min,
        spec.max,
      )
    }
    for (const name of macroNames) {
      const spec = patch.parameters[name]
      const x =
        clamp((macros[name] ?? values['$param:' + name]) - spec.min, 0, spec.max - spec.min) /
        (spec.max - spec.min)
      for (const route of patch.macros[name].routes)
        values['$param:' + route.target] = route.minimum + x * (route.maximum - route.minimum)
    }
    for (const name of mods) {
      const m = patch.modulators[name],
        origin = m.time_origin === 'project' ? 0 : a.onset_seconds
      const local = seconds - origin,
        delay = m.delay_seconds ?? 0,
        elapsed = Math.max(0, local - delay)
      const phase =
        (m.phase_cycles ?? 0) +
        (m.period_beats
          ? (beatAt(time, origin + elapsed) - beatAt(time, origin)) / m.period_beats
          : elapsed * (m.rate_hz ?? 0))
      const i = Math.floor(phase),
        x = phase - i
      let y = 0
      switch (m.shape) {
        case 'touch':
          y = update.touch ** (m.curve ?? 1)
          break
        case 'key':
          y = clamp((69 + 12 * Math.log2(f / 440) - m.center_midi) / m.span_semitones, -1, 1)
          break
        case 'envelope':
          y = modEnvs[name].value(local)
          break
        case 'sine':
          y = Math.sin(tau * x)
          break
        case 'triangle':
          y = 1 - 4 * Math.abs(x - 0.5)
          break
        case 'ramp':
          y = 2 * x - 1
          break
        case 'square':
          y = x < 0.5 ? 1 : -1
          break
        case 'step':
          y = m.values[i % m.values.length]
          break
        case 'sample_hold':
        case 'random_linear': {
          const draw = (j: number) =>
            randomStream(part.seed, 'mod/' + m.seed + '/' + j)() / 2147483648 - 1
          y = draw(i)
          if (m.shape === 'random_linear') y += (draw(i + 1) - y) * x
          break
        }
      }
      sources[name] = y * (local < delay ? 0 : m.fade_seconds ? clamp(elapsed / m.fade_seconds) : 1)
    }
    for (const k of params) targets[k] = values['$param:' + k]
    targets.$amplitude = 1
    targets.$pitch_semitones = 0
    for (const r of patch.modulation_routes ?? []) {
      const mul = r.mode === 'multiply'
      const y = resolve(r.offset ?? (mul ? 1 : 0)) + sources[r.source] * resolve(r.amount)
      targets[r.target] = mul ? targets[r.target] * y : targets[r.target] + y
    }
    for (const k of params)
      values['$param:' + k] = clamp(targets[k], patch.parameters[k].min, patch.parameters[k].max)
    pitchMultiplier = 2 ** (clamp(targets.$pitch_semitones, -48, 48) / 12)
    values.$frequency = f * pitchMultiplier
    values.$touch = update.touch
    gain = update.amplitude * clamp(targets.$amplitude, 0, 4)
  }
  const modEnvs: Spec = Object.create(null)
  for (const k of mods) {
    const m = patch.modulators[k]
    if (m.shape === 'envelope') modEnvs[k] = envelope(m.envelope, gate, resolve)
  }
  controls(0)
  const env = envelope(patch.envelope, gate, resolve)
  const render = instrument(part, a, values, resolve, rate * factor, channel)
  const selected = part.track.sample_attacks?.find((x: Spec) => x.attack_id === a.id)
  const release = selected?.release_sample && part.media![selected.release_sample]
  const rel = release?.[channel] ?? release?.[0]
  const relRate = rel
    ? (part.mediaRate! *
        (a.pitch_segments.length ? hz(a.pitch_segments.at(-1).target_midi) : a.frequency)) /
      hz(selected.root_midi)
    : 1
  const relGain = rel ? db(selected.release_gain_db) * (release.length === 1 ? Math.SQRT1_2 : 1) : 0
  // Interpolate stepped gains over the source control quantum. A held note
  // can change touch while its oscillator is far from a zero crossing.
  let tick = 0,
    level = gain,
    step = 0,
    remaining = 0
  const end = Math.min(
    row.stop_seconds ?? Infinity,
    a.onset_seconds + Math.max(env.duration, rel ? gate + rel.length / relRate : 0),
  )
  const synth = decimate(factor, rate, (t) => {
    if (t >= env.duration || t + a.onset_seconds >= end) return 0
    if (tick++ % (factor === 1 ? 32 : 64) === 0) {
      const previous = gain
      controls(t)
      if (previous !== gain) {
        remaining = 64
        step = (gain - level) / remaining
      }
    }
    const amplitude = level
    if (remaining > 0) level = --remaining === 0 ? gain : level + step
    if (a.pitch_segments.length) values.$frequency = pitch(t) * pitchMultiplier
    return amplitude * env.value(t) * render(t)
  })
  return {
    end,
    sample(seconds: number) {
      const t = seconds - a.onset_seconds
      return (
        synth(t) +
        (rel && t >= gate ? update.amplitude * relGain * interpolate(rel, (t - gate) * relRate) : 0)
      )
    },
  }
}
