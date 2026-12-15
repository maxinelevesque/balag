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
  if (e.op === 'compressor') {
    let peak = 0
    return (x: number, _t: number, detector: number) => {
      // Follow the linked linear peak before applying the knee and ratio.
      const time = detector > peak ? e.attack_seconds : e.release_seconds
      peak = detector + Math.exp(-1 / (rate * time)) * (peak - detector)
      const over = 20 * Math.log10(Math.max(peak, 1e-8)) - e.threshold_dbfs
      const knee = e.knee_db
      const delta =
        knee && Math.abs(over) < knee / 2 ? (over + knee / 2) ** 2 / (2 * knee) : Math.max(0, over)
      return x * db(e.makeup_gain_db - delta * (1 - 1 / e.ratio))
    }
  }
  return (x: number, t: number) => {
    const pan = clamp(e.position + e.depth * Math.sin(tau * (e.phase_cycles + t * e.rate_hz)), -1, 1)
    const angle = ((pan + 1) * Math.PI) / 4
    return x * Math.SQRT2 * (ch ? Math.sin(angle) : Math.cos(angle))
  }
}

// Same coupled stereo feedback matrix as balag_reverb in kernels.c.
// The wet output taps the undamped lines. Only the feedback is low-passed.
export function reverb(e: Spec, rate: number) {
  const pre = [line(e.predelay_seconds, rate), line(e.predelay_seconds, rate)]
  const lines = [0.0297, 0.0371, 0.0411, 0.0437].map((seconds) => {
    const frames = Math.round(seconds * e.room_size * rate)
    return { memory: line(frames / rate, rate), gain: 10 ** ((-3 * frames) / rate / e.decay_seconds) }
  })
  const alpha = 1 - Math.exp((-tau * e.damping_hz) / rate)
  const damped = new Float64Array(4)
  const wet = new Float64Array(2)
  return (left: number, right: number) => {
    if (Math.round(e.predelay_seconds * rate)) {
      const l = pre[0].read(),
        r = pre[1].read()
      pre[0].write(left)
      pre[1].write(right)
      left = l
      right = r
    }
    wet.fill(0)
    for (let i = 0; i < lines.length; i++) {
      const x = lines[i].memory.read()
      wet[0] += x * 0.5
      wet[1] += (i & 1 ? -0.5 : 0.5) * x
      damped[i] += alpha * (x - damped[i])
    }
    const mid = (left + right) / 2,
      side = (left - right) / 2
    const a = damped[0] + damped[1],
      b = damped[0] - damped[1]
    const c = damped[2] + damped[3],
      d = damped[2] - damped[3]
    lines[0].memory.write(mid + (lines[0].gain * (a + c)) / 2)
    lines[1].memory.write(side + (lines[1].gain * (b + d)) / 2)
    lines[2].memory.write(mid + (lines[2].gain * (a - c)) / 2)
    lines[3].memory.write(side + (lines[3].gain * (b - d)) / 2)
    return wet
  }
}
