import type { AssetResolver, Bundle } from './contracts.js'
import type { Part, Spec } from './dsp.js'
export async function decode(ctx: BaseAudioContext, b: Bundle, parts: Part[], resolve?: AssetResolver) {
  const pool = new Map<string, Float32Array[]>()
  const rates = new Map<string, number>()
  let bytes = 0
  async function load(id: string) {
    const item = b.assets[id]
    if (!item || item.status !== 'bound' || item.url !== 'assets/' + item.sha256)
      throw Error('Unbound asset ' + id)
    if (!pool.has(item.sha256)) {
      const response = await fetch(resolve ? await resolve(item.url, id) : item.url, {
        credentials: 'omit',
      })
      if (!response.ok) throw Error('Cannot load ' + id)
      const data = await response.arrayBuffer()
      const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)), (x) =>
        x.toString(16).padStart(2, '0'),
      ).join('')
      if (hash !== item.sha256) throw Error('Asset digest mismatch ' + id)
      const wav = new DataView(data)
      if (data.byteLength > 12 && wav.getUint32(0) === 0x52494646) {
        for (let i = 12; i + 16 <= data.byteLength; ) {
          if (wav.getUint32(i) === 0x666d7420) {
            rates.set(hash, wav.getUint32(i + 12, true))
            break
          }
          const n = wav.getUint32(i + 4, true)
          i += 8 + n + (n % 2)
        }
      }
      const audio = await ctx.decodeAudioData(data)
      bytes += audio.length * audio.numberOfChannels * 4
      if (audio.numberOfChannels > 2 || bytes > 128 * 1024 ** 2)
        throw Error('Unsupported decoded media pool')
      pool.set(
        hash,
        Array.from({ length: audio.numberOfChannels }, (_, i) => audio.getChannelData(i)),
      )
    }
    return pool.get(item.sha256)!
  }
  const irs = new Map<string, AudioBuffer>()
  const processors: readonly Spec[] = [
    ...b.master_effects,
    ...[...b.tracks, ...b.buses].flatMap((x: Spec) => x.effects ?? []),
  ]
  for (const e of processors)
    if (e.op === 'convolve_ir' && !irs.has(e.ir_id)) {
      const channels = await load(e.ir_id)
      if (channels[0].length > ctx.sampleRate * 2)
        throw Error('Impulse response longer than two seconds')
      const ir = ctx.createBuffer(channels.length, channels[0].length, ctx.sampleRate)
      channels.forEach((data, i) => ir.getChannelData(i).set(data))
      irs.set(e.ir_id, ir)
    }
  for (const part of parts) {
    const p = part.patch
    const ids = new Set<string>([p.sample, p.excitation?.sample, p.granular?.sample].filter(Boolean))
    for (const attack of part.track.sample_attacks ?? []) {
      ids.add(attack.sample)
      if (attack.release_sample) ids.add(attack.release_sample)
    }
    if (!ids.size) continue
    part.media = Object.create(null)
    part.mediaRate = ctx.sampleRate
    for (const id of ids) {
      const samples = await load(id)
      if (!p.multisample && samples.length !== 1) throw Error('Expected mono voice asset ' + id)
      part.media![id] = samples
    }
    for (const a of part.track.sample_attacks ?? [])
      if (a.loop) {
        const ratio = ctx.sampleRate / rates.get((b.assets[a.sample] as any).sha256)!
        if (!Number.isFinite(ratio)) throw Error('Sample loop needs a bound source rate')
        const loop = { ...a.loop }
        for (const k of ['start_frame', 'end_frame', 'crossfade_frames'])
          loop[k] = Math.round(loop[k] * ratio)
        if (
          loop.end_frame > part.media![a.sample][0].length ||
          loop.start_frame + loop.crossfade_frames >= loop.end_frame
        )
          throw Error('Invalid sample loop')
        a.loop = loop
      }
  }
  return irs
}
