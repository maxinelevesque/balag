import { voice, type Part, type Spec } from './dsp.js'
declare const sampleRate: number, currentFrame: number
declare class AudioWorkletProcessor {
  port: MessagePort
}
declare function registerProcessor(id: string, processor: unknown): void

class TrackProcessor extends AudioWorkletProcessor {
  part: Part
  index = 0
  offset: number
  cutoff: number
  end: number
  ramps: Spec[] = []
  macros: Spec = Object.create(null)
  active: ReturnType<typeof voice>[] = []
  constructor({ processorOptions: o }: { processorOptions: Spec }) {
    super()
    this.part = o.part
    this.offset = o.start - o.from
    this.cutoff = o.until
    this.end = o.end
    this.index = this.part.voices.findIndex((v) => v.attack.onset_seconds >= o.from)
    if (this.index < 0) this.index = this.part.voices.length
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
      const s = now - this.offset
      while (
        this.index < rows.length &&
        rows[this.index].attack.onset_seconds <= s &&
        rows[this.index].attack.onset_seconds < this.cutoff
      ) {
        this.active.push(voice(this.part, rows[this.index++], sampleRate, this.macros))
      }
      let sum = 0
      for (let j = this.active.length - 1; j >= 0; j--) {
        const v = this.active[j]
        if (s >= v.end) this.active.splice(j, 1)
        else sum += v.sample(s)
      }
      buffer[i] = Number.isFinite(sum) ? sum : 0
    }
    return true
  }
}
registerProcessor('balag-track-v1', TrackProcessor)
