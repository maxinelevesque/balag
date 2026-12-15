import type { Emitter, EmitterOptions, Options, Pose, Vec3 } from './contracts.js'
import type { Spec } from './dsp.js'

export function webPosition([x, y, z]: Vec3): Vec3 {
  if (![x, y, z].every(Number.isFinite)) throw Error('Position must be finite')
  return [-y, z, -x]
}
function axes(a: Spec = {}) {
  const [y, p, r] = [a.yaw ?? 0, a.pitch ?? 0, a.roll ?? 0].map((v) => (v * Math.PI) / 180)
  const cy = Math.cos(y),
    sy = Math.sin(y),
    cp = Math.cos(p),
    sp = Math.sin(p),
    cr = Math.cos(r),
    sr = Math.sin(r)
  return {
    forward: webPosition([cy * cp, sy * cp, sp]),
    left: webPosition([-cy * sp * sr - sy * cr, -sy * sp * sr + cy * cr, cp * sr]),
    up: webPosition([-cy * sp * cr + sy * sr, -sy * sp * cr - cy * sr, cp * cr]),
  }
}
function vector(obj: any, key: string, v: Vec3, t: number, mode: 'smooth' | 'set' | 'linear') {
  if (!v.every(Number.isFinite)) throw Error('Nonfinite spatial vector')
  for (const [i, axis] of ['X', 'Y', 'Z'].entries()) {
    const p: AudioParam = obj[key + axis]
    if (mode === 'linear') p.linearRampToValueAtTime(v[i], t)
    else if (mode === 'set') p.setValueAtTime(v[i], t)
    else p.setTargetAtTime(v[i], t, 0.015)
  }
}

// One independent panner graph per route, including overlapping loop iterations.
// Sharing the output node across performances would leak one mix into another.
type Connection = { disconnect(): void; update(pose: EmitterOptions): void }
const factories = new WeakMap<Emitter, (source: AudioNode, target: AudioNode) => Connection>()
export function route(em: Emitter, source: AudioNode, target: AudioNode) {
  const connect = factories.get(em)
  if (!connect) throw Error('Invalid or disposed emitter')
  return connect(source, target)
}

function reflections(ctx: BaseAudioContext, room: Spec, position: Vec3, head: Vec3) {
  const ir = ctx.createBuffer(1, ctx.sampleRate * 2, ctx.sampleRate)
  const data = ir.getChannelData(0)
  const direct = Math.hypot(...position.map((v, i) => v - head[i]))
  for (const [i, axis] of ['x', 'y', 'z'].entries())
    for (const side of ['min', 'max']) {
      const wall = (side === 'min' ? room.minimum_m : room.maximum_m)[i]
      const d = Math.hypot(...position.map((v, j) => (i === j ? 2 * wall - v : v) - head[j]))
      const frame = Math.round(((d - direct) * ctx.sampleRate) / room.speed_of_sound_m_s)
      const loss = room.wall_energy_absorption[axis + '-' + side]
      if (!(frame >= 0 && frame < data.length && loss >= 0 && loss <= 1))
        throw Error('Unsupported shoebox reflection')
      data[frame] += Math.sqrt(1 - loss) / Math.max(1, d)
    }
  return ir
}

export function space(ctx: BaseAudioContext, quality: Options['quality'] = 'auto') {
  let count = 0,
    last = -Infinity
  const limit = { low: 0, medium: 4, high: 12, auto: 4 }[quality]
  function listenerPose(p: Pose, at: number, mode: 'smooth' | 'set' | 'linear') {
    const l = ctx.listener
    if (!l.positionX) {
      if (mode === 'linear') throw Error('Listener trajectory requires AudioParams')
      l.setPosition(...p.position)
      l.setOrientation(...p.forward, ...p.up)
      return
    }
    vector(l, 'position', p.position, at, mode)
    vector(l, 'forward', p.forward, at, mode)
    vector(l, 'up', p.up, at, mode)
  }
  const listener = {
    setPose(p: Pose) {
      if (ctx.currentTime - last < 1 / 60) return
      listenerPose(p, ctx.currentTime, last === -Infinity ? 'set' : 'smooth')
      last = ctx.currentTime
    },
  }
  function emitter(
    initial: EmitterOptions,
    scene?: { source: Spec; start: number; rate: number; room?: AudioBuffer },
  ): Emitter {
    let pose = initial,
      previous = -Infinity
    const connections = new Set<Connection>()
    const em: Emitter = {
      setPose(p) {
        if (ctx.currentTime - previous < 1 / 60) return
        previous = ctx.currentTime
        pose = { ...pose, ...p }
        for (const c of connections) c.update(pose)
      },
      dispose() {
        factories.delete(em)
        for (const c of connections) c.disconnect()
      },
    }
    factories.set(em, (source, target) => {
      if (source.context !== ctx || target.context !== ctx) throw Error('Emitter context mismatch')
      const width =
        scene?.source.projection?.kind === 'stereo_pair_half_gain_v1'
          ? scene.source.projection.width_m
          : undefined
      const entry = width === undefined ? ctx.createGain() : ctx.createChannelSplitter(2)
      const nodes: AudioNode[] = [entry]
      const updates: ((p: EmitterOptions) => void)[] = []
      let allocated = 0
      for (const [ch, offset] of (width === undefined ? [0] : [width / 2, -width / 2]).entries()) {
        const pan = ctx.createPanner()
        pan.panningModel = count + allocated < limit ? 'HRTF' : 'equalpower'
        if (pan.panningModel === 'HRTF') allocated++
        pan.distanceModel = 'inverse'
        pan.refDistance = 1
        pan.rolloffFactor = 1
        if (pose.cone) {
          pan.coneInnerAngle = pose.cone.innerAngle
          pan.coneOuterAngle = pose.cone.outerAngle
          pan.coneOuterGain = pose.cone.outerGain
        }
        const leg = ctx.createGain()
        leg.gain.value = width === undefined ? 1 : 0.5
        entry.connect(leg, ch).connect(pan).connect(target)
        nodes.push(leg, pan)
        const place = (
          p: EmitterOptions,
          t: number,
          mode: 'smooth' | 'set' | 'linear',
          angles?: Spec,
        ) => {
          const { forward, left } = axes(angles)
          const pos = p.position.map((x, i) => x + offset * left[i]) as unknown as Vec3
          const dir = p.orientation ?? forward
          if (!pan.positionX) {
            if (mode === 'linear') throw Error('Emitter trajectory requires AudioParams')
            pan.setPosition(...pos)
            pan.setOrientation(...dir)
          } else {
            vector(pan, 'position', pos, t, mode)
            vector(pan, 'orientation', dir, t, mode)
          }
        }
        place(pose, ctx.currentTime, 'set', scene?.source.orientation_degrees)
        if (scene)
          for (const key of scene.source.trajectory ?? []) {
            place(
              { position: webPosition(key.position_m) },
              scene.start + key.frame / scene.rate,
              'linear',
              key.orientation_degrees,
            )
          }
        updates.push((p) => place(p, ctx.currentTime, 'smooth'))
        if (scene?.room) {
          const conv = ctx.createConvolver()
          conv.normalize = false
          conv.buffer = scene.room
          leg.connect(conv).connect(target)
          nodes.push(conv)
        }
      }
      source.connect(entry)
      count += allocated
      const c: Connection = {
        update(p) {
          for (const f of updates) f(p)
        },
        disconnect() {
          if (!connections.delete(c)) return
          source.disconnect(entry)
          for (const n of nodes) n.disconnect()
          count -= allocated
        },
      }
      connections.add(c)
      return c
    })
    return em
  }
  function importScene(
    scene: Spec,
    bundle: { content_hash: string },
    poseId?: string,
    start = ctx.currentTime,
  ) {
    if (
      scene.coordinate_convention !==
        'right-handed-x-forward-y-left-z-up-yaw-left-pitch-up-roll-right-ear-down-v1' ||
      scene.sample_rate !== 48000
    )
      throw Error('Expected balag spatial coordinates and 48 kHz scene clock')
    if (!['free_field', 'shoebox_early_v1'].includes(scene.room.kind)) throw Error('Unsupported room')
    const head = poseId ? scene.poses.find((p: Spec) => p.id === poseId) : scene.poses[0]
    if (!head) throw Error('Missing receiver pose')
    const emitters = new Map<string, Emitter>()
    for (const s of scene.sources) {
      if (s.signal.source_id !== bundle.content_hash || s.signal.kind !== 'job_tracks')
        throw Error('Scene needs matching job tracks')
      if (
        s.projection &&
        !['stereo_pair_half_gain_v1', 'identical_stereo_point_v1'].includes(s.projection.kind)
      )
        throw Error('Unsupported projection')
      const room =
        scene.room.kind === 'free_field'
          ? undefined
          : reflections(ctx, scene.room, s.position_m, head.position_m)
      const point = emitter(
        { position: webPosition(s.position_m) },
        { source: s, start, rate: scene.sample_rate, room },
      )
      for (const id of s.signal.tracks) {
        if (emitters.has(id)) throw Error('Duplicate scene route ' + id)
        emitters.set(id, point)
      }
    }
    const headPose = (p: Spec) => ({
      position: webPosition(p.position_m),
      ...axes(p.orientation_degrees),
    })
    listenerPose(headPose(head), start, 'set')
    for (const p of head.trajectory ?? [])
      listenerPose(headPose(p), start + p.frame / scene.sample_rate, 'linear')
    return emitters
  }
  return { listener, spatial: { emitter, importScene } }
}
