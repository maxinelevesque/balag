import { space } from './spatial.js'
import type { BalagWebAPI } from './contracts.js'
import { decode } from './assets.js'
import type { AssetResolver } from './contracts.js'
import type { Bundle, Options } from './contracts.js'
import { plan } from './plan.js'
import { schedule } from './schedule.js'
import { perform } from './transport.js'
import type { PlayOptions } from './contracts.js'
export type * from './contracts.js'
export const capabilities = (bundle: Bundle, options?: Options) => plan(bundle, options).report

const registered = new WeakMap<BaseAudioContext, Promise<void>>()
async function prepare(ctx: BaseAudioContext) {
  if (!ctx.audioWorklet) throw Error('AudioWorklet requires a secure context')
  if (!registered.has(ctx))
    registered.set(ctx, ctx.audioWorklet.addModule(new URL('./processor.js', import.meta.url)))
  await registered.get(ctx)
}

export async function create(
  options: Options & { context: AudioContext | OfflineAudioContext; destination?: AudioNode },
) {
  const ctx = options.context
  await prepare(ctx)
  return {
    ...space(ctx, options.quality),
    async load(bundle: Bundle, { assets }: { assets?: AssetResolver } = {}) {
      const { parts, report } = plan(bundle, options)
      const irs = await decode(ctx, bundle, parts, assets)
      return {
        capabilities: report,
        play(settings: PlayOptions = {}) {
          if (report.some((r) => r.action === 'blocked')) throw Error(JSON.stringify(report))
          return perform(ctx, options.destination ?? ctx.destination, bundle, parts, settings, irs)
        },
      }
    },
  }
}

export async function renderOffline(
  bundle: Bundle,
  options: Options & { assets?: AssetResolver; sampleRate?: number; stems?: boolean } = {},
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
  let irs: Map<string, AudioBuffer>
  async function render(stem?: string) {
    const ctx = new OfflineAudioContext(2, frames, rate)
    await prepare(ctx)
    if (!stem) irs = await decode(ctx, bundle, parts, options.assets)
    const run = schedule(
      { ctx, bundle, start: 0, from: 0, until, end: until, irs: irs! },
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
export const BalagWeb = { create, capabilities, renderOffline } satisfies BalagWebAPI
