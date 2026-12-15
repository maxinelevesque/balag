// Symmetric Blackman-windowed sinc. Keep a single half-kernel per ratio.
// Frequencies are cycles per output frame, with Nyquist at 0.5.
const radius = 32
function kernel(factor: number) {
  const half = radius * factor
  const cutoff = 0.478 / factor
  const taps = new Float64Array(half + 1)
  taps[0] = 2 * cutoff
  let sum = taps[0]
  for (let i = 1; i <= half; i++) {
    const angle = (Math.PI * i) / half
    const window = 0.42 + 0.5 * Math.cos(angle) + 0.08 * Math.cos(2 * angle)
    taps[i] = (window * Math.sin(2 * Math.PI * i * cutoff)) / (Math.PI * i)
    sum += 2 * taps[i]
  }
  return taps.map((x) => x / sum)
}
const kernels = new Map([
  [2, kernel(2)],
  [4, kernel(4)],
])

// Pull a bounded amount of future synthesis from the voice so the filtered
// impulse stays on the original frame. Never look ahead into the next voice.
export function decimate(factor: number, rate: number, synth: (t: number) => number) {
  if (factor === 1) return synth
  const taps = kernels.get(factor)
  if (!taps) throw Error('Unsupported oversampling ratio')
  const half = taps.length - 1
  const history = new Float64Array(4 * half)
  const mask = history.length - 1
  const step = 1 / (rate * factor)
  let head = 0,
    count = half + 1
  return (time: number) => {
    for (let i = half + 1 - count; i <= half; ++i) {
      history[head] = synth(time + i * step)
      head = (head + 1) & mask
    }
    count = factor
    const center = head - half - 1
    let value = taps[0] * history[center & mask]
    for (let i = 1; i <= half; i++)
      value += taps[i] * (history[(center - i) & mask] + history[(center + i) & mask])
    return value
  }
}
