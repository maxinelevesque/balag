import { clamp, db, tau, type Spec } from './dsp.js'

function line(seconds: number, rate: number) {
  const size = Math.max(1, Math.round(seconds * rate))
  const data = new Float32Array(size)
  let head = 0
  return {
    read(delay = size) {
      const x = (head + size - clamp(delay, 1, size)) % size
      const i = Math.floor(x)
      return data[i] + (data[(i + 1) % size] - data[i]) * (x - i)
    },
    write(x: number) {
      data[head] = x
      head = (head + 1) % size
    },
  }
}

export function depth(e: Spec, rate: number, ch: number) {
  if (e.op === 'tape_echo') {
    const factor = e.oversample ?? 1
    if (![1, 2, 4].includes(factor)) throw Error('Invalid tape oversampling')
    const r = rate * factor
    const tape = line(2.02, r),
      alpha = 1 - Math.exp((-tau * e.damping_hz) / r)
    let low = 0
    return (x: number, t: number) => {
      let y = 0
      for (let j = 0; j < factor; j++) {
        const now = t + j / r
        const delay =
          e.delay_seconds +
          e.wow_depth_seconds * Math.sin(tau * (now * e.wow_hz + e.phase_cycles)) +
          e.flutter_depth_seconds * Math.sin(tau * (now * e.flutter_hz + e.phase_cycles))
        const echo = tape.read(delay * r)
        low += alpha * (echo - low)
        tape.write(Math.tanh((x + low * e.feedback) * db(e.drive_db)))
        y += echo
      }
      return y / factor
    }
  }
  if (e.op === 'chorus') {
    const memory = line(0.16, rate)
    return (x: number, t: number) => {
      let sum = 0
      for (let i = 0; i < e.voices; i++) {
        const phase = t * e.rate_hz + i / e.voices + ch * e.stereo_phase_cycles
        sum += memory.read(rate * (e.delay_seconds + e.depth_seconds * Math.sin(tau * phase)))
      }
      memory.write(x)
      return sum / e.voices
    }
  }
  if (e.op === 'diffuser') {
    const lines = e.delays_seconds.map((s: number) => line(s + ch * e.stereo_offset_seconds, rate))
    return (x: number) => {
      for (const l of lines) {
        const y = l.read() - e.coefficient * x
        l.write(x + e.coefficient * y)
        x = y
      }
      return x
    }
  }
  if (e.op === 'reverb') {
    const pre = line(e.predelay_seconds, rate)
    const alpha = 1 - Math.exp((-tau * e.damping_hz) / rate)
    const lines = [0.0297, 0.0371, 0.0411, 0.0437].map((d) => {
      const t = d * e.room_size
      return { memory: line(t, rate), last: 0, gain: 10 ** ((-3 * t) / e.decay_seconds) }
    })
    return (x: number) => {
      const input = e.predelay_seconds ? pre.read() : x
      pre.write(x)
      let sum = 0
      for (const l of lines) {
        l.last += alpha * (l.memory.read() - l.last)
        sum += l.last
      }
      for (const l of lines) l.memory.write(0.5 * input + (sum * 0.5 - l.last) * l.gain)
      return sum * 0.5
    }
  }
  if (e.op === 'compressor') {
    let reduction = 0
    return (x: number, _t: number, detector: number) => {
      const over = 20 * Math.log10(Math.max(detector, 1e-9)) - e.threshold_dbfs
      const knee = e.knee_db
      const delta =
        knee && Math.abs(over) < knee / 2 ? (over + knee / 2) ** 2 / (2 * knee) : Math.max(0, over)
      const target = delta * (1 - 1 / e.ratio)
      const time = target > reduction ? e.attack_seconds : e.release_seconds
      reduction += (1 - Math.exp(-1 / (rate * time))) * (target - reduction)
      return x * db(e.makeup_gain_db - reduction)
    }
  }
  return (x: number, t: number) => {
    const pan = clamp(e.position + e.depth * Math.sin(tau * (e.phase_cycles + t * e.rate_hz)), -1, 1)
    return x * Math.sqrt(ch ? 1 + pan : 1 - pan)
  }
}
