import { renderRow, voice, type Part, type Spec } from './dsp.js'
declare const sampleRate: number, currentFrame: number
declare class AudioWorkletProcessor {
  port: MessagePort
}
declare function registerProcessor(id: string, processor: unknown): void

class TrackProcessor extends AudioWorkletProcessor {
  part: Part
  index = 0
  start: number
  offset: number
  end: number
  ramps: Spec[] = []
  macros: Spec = Object.create(null)
  active: ReturnType<typeof voice>[][] = []
  constructor({ processorOptions: o }: { processorOptions: Spec }) {
    super()
    this.part = o.part
    this.start = o.start
    this.offset = o.start - o.from
    this.end = o.end
    this.part.voices = this.part.voices
      .filter((v) => v.attack.onset_seconds >= o.from && v.attack.onset_seconds < o.until)
      .map((v) => renderRow(this.part, v, sampleRate))
    this.port.onmessage = ({ data }) => {
      if (data.macro) {
        this.ramps = this.ramps.filter((r) => r.macro !== data.macro || r.at < data.at)
        this.ramps.push(data)
      }
      if (data.stop !== undefined) this.end = Math.min(this.end, data.stop)
    }
  }
  process(_: Float32Array[][], outputs: Float32Array[][]) {
    const buffer = outputs[0][0],
      rows = this.part.voices
    for (let i = 0; i < buffer.length; i++) {
      const now = (currentFrame + i) / sampleRate
      if (now >= this.end) return false
      if ((i & 31) === 0)
        for (let j = 0; j < this.ramps.length; j++) {
          const r = this.ramps[j]
          if (now < r.at) continue
          r.base ??= this.macros[r.macro] ?? this.part.patch.parameters[r.macro].default
          this.macros[r.macro] =
            now >= r.end ? r.value : r.base + ((r.value - r.base) * (now - r.at)) / (r.end - r.at)
          if (now >= r.end) this.ramps.splice(j--, 1)
        }
      if (now < this.start) continue
      const s = now - this.offset
      while (this.index < rows.length && rows[this.index].attack.onset_seconds <= s + 1e-10) {
        const row = rows[this.index++]
        const voices = outputs[0].map((_, ch) => voice(this.part, row, sampleRate, this.macros, ch))
        // Prime the cropped first block, including filter and oscillator state.
        const skipped = Math.min(64, Math.floor((s - row.attack.onset_seconds) * sampleRate + 1e-7))
        for (let k = skipped; k > 0; k--) for (const v of voices) v.sample(s - k / sampleRate)
        this.active.push(voices)
      }
      for (let ch = 0; ch < outputs[0].length; ch++) {
        let sum = 0
        for (let j = this.active.length - 1; j >= 0; j--) {
          const v = this.active[j][ch]
          if (s >= v.end) this.active.splice(j, 1)
          else sum += v.sample(s)
        }
        if (!Number.isFinite(sum)) throw Error('Nonfinite voice')
        outputs[0][ch][i] = sum
      }
    }
    return true
  }
}
registerProcessor('balag-track-v1', TrackProcessor)

import { depth, reverb } from './depth.js'
import { lane, db } from './dsp.js'
import { beatAt } from './clock.js'
class EffectProcessor extends AudioWorkletProcessor {
  o: Spec
  room?: ReturnType<typeof reverb>
  channels: ReturnType<typeof depth>[] = []
  keys: string[]
  constructor({ processorOptions: o }: { processorOptions: Spec }) {
    super()
    this.o = o
    if (o.effect.op === 'reverb') this.room = reverb(o.effect, sampleRate)
    else this.channels = [0, 1].map((ch) => depth(o.effect, sampleRate, ch))
    this.keys = Object.keys(o.effect.automation ?? {})
    this.port.onmessage = ({ data }) => {
      if (data.stop !== undefined) o.end = Math.min(o.end, data.stop)
    }
  }
  process(inputs: Float32Array[][], outputs: Float32Array[][]) {
    const o = this.o,
      e = o.effect,
      detector = inputs[e.sidechain_track ? 1 : 0]
    for (let i = 0; i < outputs[0][0].length; i++) {
      const now = (currentFrame + i) / sampleRate
      if (now >= o.end) return false
      if (now < o.start) continue
      const t = now - o.start + o.from
      if (!(i & 31) && this.keys.length) {
        const bar = beatAt(o.time, t) / o.meter + 1
        for (const k of this.keys) e[k] = lane(e.automation[k], bar, e[k])
      }
      const level = Math.max(Math.abs(detector[0]?.[i] ?? 0), Math.abs(detector[1]?.[i] ?? 0))
      const wet = this.room?.(inputs[0][0]?.[i] ?? 0, inputs[0][1]?.[i] ?? 0)
      for (let ch = 0; ch < 2; ch++) {
        const x = inputs[0][ch]?.[i] ?? 0
        const y = wet ? wet[ch] : this.channels[ch](x, t, level)
        outputs[0][ch][i] = (x + (y - x) * e.wet) * db(e.output_gain_db ?? 0)
      }
    }
    return true
  }
}
registerProcessor('balag-effect-v1', EffectProcessor)
