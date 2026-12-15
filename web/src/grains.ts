import { tau, type Part, type Spec } from './dsp.js'
import { randomStream } from './random.js'

function wrap(x: number, n: number) {
  return ((x % n) + n) % n
}
function sample(data: Float32Array, pos: number, cubic: boolean) {
  const n = data.length,
    i = Math.floor(pos),
    x = pos - i
  const b = data[i],
    c = data[(i + 1) % n]
  if (!cubic) return b + (c - b) * x
  const a = data[(i + n - 1) % n],
    d = data[(i + 2) % n]
  return b + 0.5 * x * (c - a + x * (2 * a - 5 * b + 4 * c - d + x * (3 * (b - c) + d - a)))
}

export function granular(
  part: Part,
  a: Spec,
  v: Spec,
  read: (x: any) => number,
  rate: number,
  ch: number,
) {
  const g = part.patch.granular,
    data = part.media![g.sample][0]
  const random = randomStream(part.seed, a.note_ids[0] + '/grains/' + g.seed)
  const scatter = () => random() / 2147483648 - 1
  const grains = Array.from({ length: g.max_grains }, () => ({
    age: 0,
    length: 0,
    pos: 0,
    step: 0,
    gain: 0,
  }))
  let phase = 1,
    scan = 0,
    next = 0
  return () => {
    if (phase >= 1) {
      phase -= 1
      const grain = grains[next++ % grains.length]
      grain.age = 0
      grain.length = Math.max(2, Math.round(read(g.duration_seconds ?? 0.1) * rate))
      grain.pos =
        wrap(read(g.position ?? 0) + scan + scatter() * read(g.position_spread ?? 0), 1) * data.length
      grain.step =
        (((part.mediaRate! / rate) * v.$frequency) / g.root_frequency_hz) *
        read(g.pitch_ratio ?? 1) *
        2 ** ((scatter() * read(g.pitch_spread_semitones ?? 0)) / 12)
      const pan = scatter() * read(g.pan_spread ?? 0)
      grain.gain =
        read(g.gain ?? 0.5) * (g.output_channels === 2 ? Math.sqrt((1 + (ch ? pan : -pan)) / 2) : 1)
    }
    scan += read(g.scan_cycles_per_second ?? 0) / rate
    phase += read(g.density_hz ?? 12) / rate
    let sum = 0
    for (const grain of grains)
      if (grain.age < grain.length) {
        sum +=
          grain.gain *
          (0.5 - 0.5 * Math.cos((tau * grain.age) / (grain.length - 1))) *
          sample(data, grain.pos, g.interpolation === 'cubic')
        grain.age++
        grain.pos = (grain.pos + grain.step) % data.length
      }
    return sum
  }
}
