import { route } from './spatial.js'
import type { Emitter } from './contracts.js'
import type { At, Bundle, Performance, PlayOptions } from './contracts.js'
import { secondsAt, beatAt } from './clock.js'
import { db, type Part } from './dsp.js'
import { gain } from './mix.js'
import { schedule } from './schedule.js'

export function quantize(b: Bundle, seconds: number, at: At = 'now') {
  if (typeof at === 'object') {
    if (!Number.isFinite(at.seconds) || at.seconds < 0) throw Error('Invalid start time')
    return Math.max(seconds, at.seconds)
  }
  if (at === 'now') return seconds
  const step = at === 'nextBeat' ? 1 : b.project.beats_per_bar
  const q = (Math.floor(beatAt(b.time, seconds) / step + 1e-9) + 1) * step
  return secondsAt(b.time, [q, 1])
}
type Segment = {
  start: number
  from: number
  until: number
  finish: number
  end: number
  run: ReturnType<typeof schedule>
  bindings: Map<string, { disconnect(): void }>
  fade: GainNode
}
type Handler = Parameters<Performance['on']>[1]
type Command = { key: string; value: number; at: number; end: number }
function trim(param: AudioParam, value: number, at: number, end: number) {
  if (param.cancelAndHoldAtTime) param.cancelAndHoldAtTime(at)
  else param.cancelScheduledValues(at).setValueAtTime(param.value, at)
  if (end > at) param.linearRampToValueAtTime(value, end)
  else param.setValueAtTime(value, at)
}

export function perform(
  ctx: AudioContext | OfflineAudioContext,
  destination: AudioNode,
  b: Bundle,
  parts: Part[],
  settings: PlayOptions,
  irs: Map<string, AudioBuffer>,
): Performance {
  const offline = 'startRendering' in ctx
  const horizon = offline ? ctx.length / ctx.sampleRate : Infinity
  const meter = b.project.beats_per_bar
  const seconds = (q: number) => secondsAt(b.time, [q, 1])
  const bar = (n: number) => {
    if (!Number.isInteger(n) || n < 1 || n > b.project.bars + 1) throw Error('Bar outside project')
    return seconds((n - 1) * meter)
  }
  const section = (id: string) => {
    const s = b.sections.find((s) => s.id === id)
    if (!s) throw Error('Unknown section ' + id)
    return s.bars
  }
  const loop =
    settings.loop && ('bars' in settings.loop ? settings.loop.bars : section(settings.loop.section))
  let first = loop ? bar(loop[0]) : 0
  let until = loop ? bar(loop[1] + 1) : bar(b.project.bars + 1)
  const initial = settings.from
    ? bar('bar' in settings.from ? settings.from.bar : section(settings.from.section)[0])
    : first
  if (initial >= until || first >= until) throw Error('Invalid playback range')
  const begin = quantize(b, ctx.currentTime, settings.at)
  const volume = gain(ctx, db(settings.gainDb ?? 0)),
    duck = gain(ctx)
  volume.connect(duck).connect(destination)
  const handlers = new Map<string, Set<Handler>>()
  const segments: Segment[] = []
  const emitters = new Map<string, Emitter>()
  function bind(s: Segment, key: string, em: Emitter | null) {
    const source = s.run.routes.get(key)
    if (!source) throw Error('Unknown spatial route ' + key)
    const old = s.bindings.get(key)
    const next = em ? route(em, source, s.run.master) : null
    if (old) old.disconnect()
    else source.disconnect(s.run.master)
    if (next) s.bindings.set(key, next)
    else {
      source.connect(s.run.master)
      s.bindings.delete(key)
    }
  }
  function routeAll(key: string, em: Emitter | null) {
    for (const s of segments) bind(s, key, em)
    if (em) emitters.set(key, em)
    else emitters.delete(key)
  }
  const changes = new Map<string, Command[]>()
  let next = begin,
    from = initial,
    stopTime = loop ? Infinity : begin + until - initial
  let timer: ReturnType<typeof setInterval> | undefined
  let lastTick = begin - 1e-6,
    ended = false
  const duration = (s: number, beats: number) => {
    if (!Number.isFinite(beats) || beats < 0) throw Error('Invalid beat duration')
    return seconds(beatAt(b.time, s) + beats) - s
  }
  let fadeIn = duration(from, settings.fadeInBeats ?? 0)
  function locate(at: At = 'now') {
    const now = Math.max(ctx.currentTime, begin)
    const seg = segments.filter((s) => s.start <= now && s.finish > now).at(-1)
    const offset = seg ? seg.start - seg.from : begin - initial
    const time = typeof at === 'object' ? quantize(b, now, at) : offset + quantize(b, now - offset, at)
    return { time, local: time - offset }
  }
  function apply(s: Segment, c: Command) {
    if (c.key.startsWith('macro:')) {
      const macro = c.key.slice(6)
      parts.forEach((p, i) => {
        if (p.patch.macros?.[macro]) s.run.processors[i].port.postMessage({ ...c, macro })
      })
    } else {
      const param = s.run.controls.get(c.key)
      if (!param) throw Error('Unknown route ' + c.key)
      trim(param, db(c.value), c.at, c.end)
    }
  }
  function control(
    key: string,
    value: number,
    { at, rampBeats = 0 }: { at?: At; rampBeats?: number } = {},
  ) {
    if (!Number.isFinite(value)) throw Error('Invalid control')
    const { time, local } = locate(at)
    const c = { key, value, at: time, end: time + duration(local, rampBeats) }
    for (const s of segments) apply(s, c)
    const pending = (changes.get(key) ?? []).filter((x) => x.at < time)
    changes.set(key, [
      ...pending.filter((x) => x.at <= ctx.currentTime).slice(-1),
      ...pending.filter((x) => x.at > ctx.currentTime),
      c,
    ])
  }
  function fill() {
    const edge = offline ? horizon : Math.max(begin + 0.001, ctx.currentTime + 0.18)
    while (next < edge && next < stopTime) {
      if (segments.length >= 256) throw Error('Too many scheduled loop iterations')
      const start = next,
        finish = start + until - from
      const end = Math.min(stopTime, horizon, finish + (loop ? 32 : 0))
      const fade = gain(ctx)
      fade.connect(volume)
      if (fadeIn > 0) fade.gain.setValueAtTime(0, start).linearRampToValueAtTime(1, start + fadeIn)
      const run = schedule({ ctx, bundle: b, start, from, until, end, irs }, parts, fade)
      const segment: Segment = { start, from, until, end, finish, fade, run, bindings: new Map() }
      for (const [key, em] of emitters) bind(segment, key, em)
      for (const list of changes.values()) for (const c of list) apply(segment, c)
      segments.push(segment)
      next = loop ? finish : Infinity
      from = first
      fadeIn = 0
    }
  }
  function fire(kind: string, time: number, q: number) {
    const n = 1 + Math.floor(q / meter)
    const id = b.sections.find((s) => s.bars[0] <= n && s.bars[1] >= n)?.id
    handlers
      .get(kind)
      ?.forEach((fn) => fn({ seconds: time, bar: n, beat: 1 + (q % meter), section: id }))
  }
  function tick() {
    const now = ctx.currentTime
    fill()
    for (const s of segments) {
      const offset = s.start - s.from
      if (s.start > now || s.finish <= lastTick) continue
      let q = Math.ceil(beatAt(b.time, Math.max(s.from, lastTick - offset)) - 1e-8)
      for (; q < b.project.bars * meter; q++) {
        const time = offset + seconds(q)
        if (time > now || time >= s.finish || time >= stopTime) break
        if (time <= lastTick) continue
        fire('beat', time, q)
        if (q % meter === 0) {
          fire('bar', time, q)
          if (b.sections.some((x) => x.bars[0] === 1 + q / meter)) fire('section', time, q)
        }
      }
    }
    lastTick = now
    for (let i = segments.length - 1; i >= 0; i--)
      if (segments[i].end <= now || now >= stopTime) {
        const [s] = segments.splice(i, 1)
        for (const c of s.bindings.values()) c.disconnect()
        s.fade.disconnect()
        for (const node of s.run.processors) node.port.close()
      }
    if (!ended && (now >= stopTime || ctx.state === 'closed')) {
      ended = true
      clearInterval(timer)
      duck.disconnect()
      fire('end', now, beatAt(b.time, until))
      handlers.clear()
    }
  }
  fill()
  if (!offline) timer = setInterval(tick, 25)
  else ctx.addEventListener('complete', tick, { once: true })
  return {
    queueSection(id, { at = 'nextBar', crossfadeBeats = 0 } = {}) {
      const range = section(id),
        { time, local } = locate(at)
      const fade = duration(local, crossfadeBeats)
      for (const s of segments) {
        if (s.end <= time) continue
        const cut = s.start >= time ? time : time + fade
        s.finish = Math.min(s.finish, time)
        s.end = Math.min(s.end, cut)
        trim(s.fade.gain, 0, time, cut)
        s.run.stop(cut)
      }
      first = from = bar(range[0])
      until = bar(range[1] + 1)
      next = time
      fadeIn = fade
      stopTime = loop ? Infinity : time + until - first
      fill()
    },
    setMacro(id, value, opts) {
      if (!parts.some((p) => p.patch.macros?.[id])) throw Error('Unknown macro ' + id)
      control('macro:' + id, value, opts)
    },
    setTrackGain(id, value, opts) {
      control('track:' + id, value, opts)
    },
    setSend(id, bus, value, opts) {
      control('send:' + id + '/' + bus, value, opts)
    },
    stinger(cue, { at = 'nextBeat', duck: dip } = {}) {
      const { time, local } = locate(at)
      if (dip)
        duck.gain.setValueAtTime(db(dip.db), time).setValueAtTime(1, time + duration(local, dip.beats))
      return cue.play({ at: { seconds: time } })
    },
    stop({ at, fadeBeats = 0 } = {}) {
      const { time, local } = locate(at)
      stopTime = Math.min(stopTime, time + duration(local, fadeBeats))
      trim(volume.gain, 0, time, stopTime)
      for (const s of segments) s.run.stop(stopTime)
    },
    on(event, fn) {
      const list = handlers.get(event) ?? new Set<Handler>()
      handlers.set(event, list)
      list.add(fn)
      return () => list.delete(fn)
    },
    routeTrack(id, em) {
      routeAll('track:' + id, em)
    },
    routeBus(id, em) {
      routeAll('bus:' + id, em)
    },
  }
}
