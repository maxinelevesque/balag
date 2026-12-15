import type { Bundle } from './contracts.js'
import { db, lane, type Spec, type Lane } from './dsp.js'
import { beatAt, secondsAt } from './clock.js'

export interface Window {
  ctx: BaseAudioContext
  bundle: Bundle
  start: number
  from: number
  until: number
  end: number
  detectors?: Map<string, AudioNode>
  effects?: AudioWorkletNode[]
  irs?: Map<string, AudioBuffer>
}
export function gain(ctx: BaseAudioContext, value = 1) {
  const node = ctx.createGain()
  node.gain.value = value
  return node
}
export function automate(
  w: Window,
  param: AudioParam,
  base: number,
  points?: Lane,
  convert = (x: number) => x,
) {
  const { bundle: b, start, from } = w
  const meter = b.project.beats_per_bar
  const at = beatAt(b.time, from) / meter + 1
  param.setValueAtTime(convert(lane(points, at, base)), start)
  if (!points) return
  for (const [bar, value] of points) {
    if (bar <= at) continue
    const time = start + secondsAt(b.time, [(bar - 1) * meter, 1]) - from
    if (convert === db) param.exponentialRampToValueAtTime(db(value), time)
    else param.linearRampToValueAtTime(convert(value), time)
  }
}
const depthOps = ['tape_echo', 'compressor', 'reverb', 'diffuser', 'chorus', 'stereo_motion']
export const effectOps = ['convolve_ir', ...depthOps, 'lowpass', 'highpass', 'delay', 'saturate']
export function inserts(w: Window, source: AudioNode, effects: readonly Spec[] = []) {
  const { ctx, bundle: b } = w
  for (const e of effects) {
    const auto = e.automation ?? {}
    if (e.op === 'convolve_ir') {
      const ir = w.irs?.get(e.ir_id)
      if (!ir) throw Error('Missing impulse response ' + e.ir_id)
      const convolver = ctx.createConvolver(),
        dry = gain(ctx),
        wet = gain(ctx),
        level = gain(ctx),
        out = gain(ctx)
      convolver.normalize = false
      convolver.buffer = ir
      automate(w, dry.gain, e.wet, auto.wet, (x) => 1 - x)
      automate(w, wet.gain, e.wet, auto.wet)
      automate(w, level.gain, e.ir_gain_db, auto.ir_gain_db, db)
      automate(w, out.gain, e.output_gain_db, auto.output_gain_db, db)
      source.connect(dry).connect(out)
      source.connect(convolver).connect(level).connect(wet).connect(out)
      source = out
    } else if (depthOps.includes(e.op)) {
      const node = new AudioWorkletNode(ctx, 'balag-effect-v1', {
        channelCount: 2,
        channelCountMode: 'explicit',
        numberOfInputs: e.sidechain_track ? 2 : 1,
        outputChannelCount: [2],
        processorOptions: {
          effect: e,
          start: w.start,
          end: w.end,
          from: w.from,
          time: b.time,
          meter: b.project.beats_per_bar,
        },
      })
      w.effects!.push(node)
      if (e.sidechain_track) {
        const detector = w.detectors!.get(e.sidechain_track)
        if (!detector) throw Error('Unavailable sidechain ' + e.sidechain_track)
        detector.connect(node, 0, 1)
      }
      source = source.connect(node)
    } else if (e.op === 'saturate') {
      const drive = gain(ctx),
        post = gain(ctx),
        shape = ctx.createWaveShaper()
      const curve = new Float32Array(8193)
      for (let i = 0; i < curve.length; i++) curve[i] = Math.tanh((i / 4096 - 1) * 32)
      shape.curve = curve
      automate(
        w,
        drive.gain,
        (e.drive_db ?? 0) - db32,
        auto.drive_db?.map(([x, y]: number[]) => [x, y - db32]),
        db,
      )
      automate(w, post.gain, e.output_gain_db ?? 0, auto.output_gain_db, db)
      source.connect(drive).connect(shape).connect(post)
      source = post
    } else if (e.op === 'delay') {
      const sum = gain(ctx)
      const dry = gain(ctx)
      automate(w, dry.gain, e.wet, auto.wet, (x) => 1 - x)
      source.connect(dry).connect(sum)
      for (let i = 1; i <= e.taps; i++) {
        const distance = e.time_beats * i
        const delay = ctx.createDelay(Math.min(179, distance * 2 + 0.1)),
          wet = gain(ctx)
        const clock = b.time
        const span = (q: number) =>
          secondsAt(clock, [q, 1]) -
          secondsAt(clock, [Math.max(0, q - distance), 1]) +
          Math.max(0, distance - q) * clock.knots[0].seconds_per_quarter
        const first = beatAt(clock, w.from)
        delay.delayTime.setValueAtTime(span(first), w.start)
        if (
          clock.knots.length > 2 ||
          clock.knots[0].seconds_per_quarter !== clock.knots[1].seconds_per_quarter
        ) {
          for (let q = first + 0.0625; q <= beatAt(clock, w.until); q += 0.0625)
            delay.delayTime.linearRampToValueAtTime(span(q), w.start + secondsAt(clock, [q, 1]) - w.from)
        }
        automate(w, wet.gain, e.wet ?? 1, auto.wet)
        let tap: AudioNode = source.connect(delay).connect(wet)
        for (let j = 1; j < i; j++) {
          const decay = gain(ctx)
          automate(w, decay.gain, e.decay, auto.decay)
          tap = tap.connect(decay)
        }
        tap.connect(sum)
      }
      source = sum
    } else {
      const filter = ctx.createBiquadFilter()
      filter.type = e.op
      filter.Q.value = -3.0103
      automate(w, filter.frequency, e.frequency, auto.frequency)
      source = source.connect(filter)
    }
  }
  return source
}
const db32 = 20 * Math.log10(32)
