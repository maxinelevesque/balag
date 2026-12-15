import type { Bundle, Options } from './contracts.js'
import { plan } from './plan.js'
import { automate, gain, inserts, type Window } from './mix.js'
import { db, type Part, type Spec } from './dsp.js'
export type * from './contracts.js'
export const capabilities = (bundle: Bundle, options?: Options) => plan(bundle, options).report

const registered = new WeakMap<BaseAudioContext, Promise<void>>()
async function prepare(ctx: BaseAudioContext) {
  if (!ctx.audioWorklet) throw Error('AudioWorklet requires a secure context')
  if (!registered.has(ctx))
    registered.set(ctx, ctx.audioWorklet.addModule(new URL('./processor.js', import.meta.url)))
  await registered.get(ctx)
}

export function schedule(w: Window, parts: Part[], destination: AudioNode, stem?: string) {
  const { ctx, bundle: b, start, end } = w
  const master = gain(ctx),
    volume = gain(ctx),
    output = gain(ctx)
  const processors: AudioWorkletNode[] = []
  const buses = new Map<string, GainNode>()
  for (const bus of b.buses as readonly Spec[]) {
    const input = gain(ctx),
      level = gain(ctx)
    buses.set(bus.id, input)
    automate(w, level.gain, bus.gain_db ?? 0, bus.return_automation, db)
    inserts(w, input, bus.effects).connect(level)
    if (!stem || stem === 'bus:' + bus.id) level.connect(master)
  }
  for (const part of parts) {
    const t = part.track
    const node = new AudioWorkletNode(ctx, 'balag-track-v1', {
      numberOfInputs: 0,
      numberOfOutputs: 1,
      outputChannelCount: [1],
      processorOptions: { start, from: w.from, until: w.until, end, part },
    })
    processors.push(node)
    const pan = ctx.createStereoPanner()
    pan.pan.value = t.pan
    const strip = inserts(w, node, t.effects).connect(pan)
    if (!stem || stem === 'track:' + t.id) strip.connect(master)
    for (const id of Object.keys(t.sends ?? {})) {
      const send = gain(ctx)
      automate(w, send.gain, t.sends[id], t.send_automation?.[id], db)
      strip.connect(send).connect(buses.get(id)!)
    }
  }
  if (stem) master.connect(volume)
  else {
    inserts(w, master, b.master_effects).connect(volume)
    automate(w, volume.gain, b.project.master_gain_db, b.project.master_gain_automation, db)
  }
  volume.connect(output).connect(destination)
  output.gain.setValueAtTime(0, end)
  function stop(at = ctx.currentTime) {
    output.gain.cancelScheduledValues(at).setValueAtTime(0, at)
    for (const node of processors) node.port.postMessage({ stop: at })
  }
  return { stop, processors, output }
}
export async function create(
  options: Options & { context: AudioContext | OfflineAudioContext; destination?: AudioNode },
) {
  const ctx = options.context
  await prepare(ctx)
  return {
    async load(bundle: Bundle) {
      const { parts, report } = plan(bundle, options)
      return {
        capabilities: report,
        play() {
          if (report.some((r) => r.action === 'blocked')) throw Error(JSON.stringify(report))
          const start = ctx.currentTime,
            until = bundle.time.knots.at(-1)!.seconds
          return schedule(
            { ctx, bundle, start, from: 0, until, end: start + until },
            parts,
            options.destination ?? ctx.destination,
          )
        },
      }
    },
  }
}

export async function renderOffline(
  bundle: Bundle,
  options: Options & { sampleRate?: number; stems?: boolean } = {},
) {
  const { parts, report } = plan(bundle, options)
  if (report.some((r) => r.action === 'blocked')) throw Error(JSON.stringify(report))
  const rate = options.sampleRate ?? bundle.project.sample_rate
  const until = bundle.time.knots.at(-1)!.seconds
  const frames = Math.round(until * rate)
  const names = options.stems
    ? [...parts.map((p) => 'track:' + p.track.id), ...bundle.buses.map((b) => 'bus:' + b.id)]
    : []
  if (frames * (1 + names.length) > 32000000)
    throw Error('Offline output exceeds 32 million stereo frames')
  async function render(stem?: string) {
    const ctx = new OfflineAudioContext(2, frames, rate)
    await prepare(ctx)
    const run = schedule(
      { ctx, bundle, start: 0, from: 0, until, end: until },
      parts,
      ctx.destination,
      stem,
    )
    let error = false
    for (const node of run.processors)
      node.onprocessorerror = () => {
        error = true
      }
    const audio = await ctx.startRendering()
    if (error) throw Error('AudioWorklet processor failed')
    return audio
  }
  const mix = await render(),
    stems: Record<string, AudioBuffer> = {}
  for (const name of names) stems[name] = await render(name)
  return { mix, stems, capabilities: report }
}
export const BalagWeb = { create, capabilities, renderOffline }
