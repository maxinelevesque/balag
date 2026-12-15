import type { Bundle, Options, Report, Quarter, Instrument } from './contracts.js'
import type { Part, Spec } from './dsp.js'
import { secondsAt } from './clock.js'
import { effectOps } from './mix.js'
import validate from './validate.js'

const graphOps = [
  'sine',
  'saw',
  'noise',
  'add',
  'multiply',
  'lowpass',
  'highpass',
  'pitch_envelope',
  'tanh',
]
const q = ([n, d]: Quarter) => n / d
function unsupported(p: Spec): string[] {
  const reasons: string[] = []
  if (
    !['graph', 'granular', 'sample', 'multisample', 'operator', 'spectral', 'resonant'].includes(
      p.family,
    )
  )
    reasons.push(p.family)
  if (!['segments', 'adsr', 'percussive', undefined].includes(p.envelope.type))
    reasons.push('envelope/' + p.envelope.type)
  for (const n of p.nodes ?? []) if (!graphOps.includes(n.op)) reasons.push('node:' + n.id + '/' + n.op)
  for (const op of p.wave_processors ?? [])
    if (!['fold', 'tanh', 'lowpass', 'highpass'].includes(op.kind))
      reasons.push('wave_processor:' + op.kind)
  if (![1, 2, 4].includes(p.quality?.oversample ?? 1)) reasons.push('oversample')
  for (const key of ['circuit_variation', 'circuit_vca'])
    if (p[key] && p[key].length !== 0) reasons.push(key)
  return reasons
}

export function plan(b: Bundle, options: Options = {}) {
  if (!validate(b)) throw Error('Invalid web bundle')
  const { bars, beats_per_bar: meter } = b.project
  const knots = b.time.knots
  if (
    b.time.bar_start_q.length !== bars + 1 ||
    b.time.bar_start_q.some((x, i) => q(x) !== i * meter) ||
    q(knots[0].at_q) !== 0 ||
    knots[0].seconds !== 0 ||
    q(knots.at(-1)!.at_q) !== bars * meter
  )
    throw Error('Invalid clock bounds')
  for (let i = 1; i < knots.length; i++) {
    const a = knots[i - 1],
      z = knots[i],
      span = q(z.at_q) - q(a.at_q)
    if (
      span <= 0 ||
      Math.abs(z.seconds - a.seconds - (span * (z.seconds_per_quarter + a.seconds_per_quarter)) / 2) >
        1e-6
    )
      throw Error('Invalid tempo segment')
  }
  for (const group of [b.tracks, b.buses, b.sections, b.events])
    if (new Set(group.map((x) => x.id)).size !== group.length) throw Error('Duplicate ID')
  for (const s of b.sections)
    if (s.bars[0] > s.bars[1] || s.bars[1] > bars) throw Error('Invalid section')
  const tracks = new Map(b.tracks.map((t) => [t.id, t]))
  const rows = new Map<string, Spec[]>()
  for (const e of b.events) {
    if (tracks.get(e.track)?.instrument !== e.instrument) throw Error('Invalid event ' + e.id)
    if (b.schema_version >= 15) continue
    const at = q(e.at_q) + q(e.timing_offset_q)
    const list = rows.get(e.track) ?? []
    list.push({
      attack: {
        ...e,
        note_ids: [e.id],
        frequency: e.frequency_hz,
        updates: [],
        pitch_segments: [],
        onset_seconds: secondsAt(b.time, [at, 1]),
        end_seconds: secondsAt(b.time, [at + q(e.gate), 1]),
      },
    })
    rows.set(e.track, list)
  }
  const report: Report[number][] = [],
    parts: Part[] = []
  function checkEffects(address: string, fx: readonly Spec[] = []) {
    for (const e of fx) {
      if (e.op === 'convolve_ir' && b.assets[e.ir_id]?.status !== 'bound')
        report.push({
          address: address + '/effect:' + e.id,
          reason: 'asset:' + e.ir_id,
          action: 'blocked',
        })
      if (!effectOps.includes(e.op))
        report.push({ address: address + '/effect:' + e.id, reason: e.op, action: 'blocked' })
      if (
        e.op === 'delay' &&
        (!Number.isInteger(e.taps) ||
          e.taps < 1 ||
          e.taps > 16 ||
          !(e.time_beats > 0 && e.time_beats * e.taps <= 89))
      )
        throw Error('Invalid delay')
    }
  }
  checkEffects('master', b.master_effects)
  for (const bus of b.buses) checkEffects('bus:' + bus.id, bus.effects as Spec[])
  for (const track of b.tracks) {
    const address = 'track:' + track.id
    checkEffects(address, track.effects as Spec[])
    for (const id of Object.keys(track.sends ?? {}))
      if (!b.buses.some((x) => x.id === id)) throw Error('Unknown send ' + id)
    let patch: Instrument = b.instruments[track.instrument]
    if (!patch || patch.id !== track.instrument) throw Error('Missing instrument ' + track.instrument)
    const issues = unsupported(patch)
    for (const id of [
      (patch as Spec).sample,
      (patch as Spec).granular?.sample,
      (patch as Spec).excitation?.sample,
      ...((track as Spec).sample_attacks ?? []).flatMap((x: Spec) => [x.sample, x.release_sample]),
    ])
      if (id && b.assets[id]?.status !== 'bound' && !issues.includes('asset:' + id))
        issues.push('asset:' + id)
    if (issues.length) {
      const alternative = options.fallbacks?.[patch.id]
      const ok = alternative && unsupported(alternative).length === 0
      for (const reason of issues)
        report.push({
          address: address + '/instrument:' + patch.id,
          reason,
          action: ok ? 'fallback' : 'muted',
        })
      if (!ok) continue
      patch = alternative
    }
    const voices = b.schema_version >= 15 ? (track.voices as Spec[]) : (rows.get(track.id) ?? [])
    if (
      !voices ||
      voices.some(
        (v) =>
          v.attack.track !== track.id ||
          v.attack.onset_seconds < 0 ||
          v.attack.end_seconds <= v.attack.onset_seconds,
      )
    )
      throw Error('Invalid voices ' + track.id)
    parts.push({
      patch,
      track: structuredClone(track),
      time: b.time,
      meter,
      seed: b.project.seed,
      voices: [...voices].sort((a, b) => a.attack.onset_seconds - b.attack.onset_seconds),
    })
  }
  return { parts, report }
}
