export type Quarter = readonly [number, number]
type Fields = Readonly<Record<string, unknown>>
export type Instrument = Fields & {
  id: string
  family:
    | 'graph'
    | 'operator'
    | 'resonant'
    | 'spectral'
    | 'granular'
    | 'multisample'
    | 'sample'
    | 'mechanical'
  envelope: Fields
}
export interface Time {
  interpolation: 'linear_seconds_per_quarter'
  knots: readonly { at_q: Quarter; seconds: number; seconds_per_quarter: number }[]
  bar_start_q: readonly Quarter[]
}
export interface ScoreEvent extends Fields {
  id: string
  track: string
  instrument: string
  at_q: Quarter
  duration_q: Quarter
  timing_offset_q: Quarter
  gate: Quarter
  frequency_hz: number
  amplitude: number
  pan: number
  touch: number
  seed: number
}
export interface Bundle {
  format: 'balag-web-bundle'
  bundle_version: '1.0.0'
  schema_version: number
  content_hash: string
  project: {
    title: string
    seed: number
    sample_rate: number
    beats_per_bar: number
    bars: number
    tempo: number
    master_gain_db: number
    master_gain_automation?: readonly (readonly [number, number])[]
  }
  time: Time
  instruments: Readonly<Record<string, Instrument>>
  tracks: readonly (Fields & { id: string; instrument: string; gain_db: number; pan: number })[]
  buses: readonly (Fields & { id: string })[]
  master_effects: readonly (Fields & { op: string })[]
  events: readonly ScoreEvent[]
  sections: readonly { id: string; name: string; bars: readonly [number, number]; intent?: string }[]
  assets: Readonly<
    Record<
      string,
      | { status: 'unbound' }
      | {
          status: 'bound'
          sha256: string
          url: string
        }
    >
  >
}

export type At = 'now' | 'nextBeat' | 'nextBar' | { seconds: number }
type Section = { section: string }
export interface PlayOptions {
  at?: At
  from?: Section | { bar: number }
  loop?: Section | { bars: readonly [number, number] } | false
  gainDb?: number
  fadeInBeats?: number
}
type Ramp = { at?: At; rampBeats?: number }
export type Vec3 = readonly [number, number, number]
export interface Pose {
  position: Vec3
  forward: Vec3
  up: Vec3
}
export interface EmitterOptions {
  position: Vec3
  orientation?: Vec3
  cone?: { innerAngle: number; outerAngle: number; outerGain: number }
  distance?: 'inverse'
}
export interface Emitter {
  setPose(pose: Pick<EmitterOptions, 'position' | 'orientation'>): void
  dispose(): void
}
export interface Performance {
  queueSection(id: string, options?: { at?: At; crossfadeBeats?: number }): void
  setMacro(id: string, value: number, options?: Ramp): void
  setTrackGain(track: string, db: number, options?: Ramp): void
  setSend(track: string, bus: string, db: number, options?: Ramp): void
  stinger(cue: Cue, options?: { at?: At; duck?: { db: number; beats: number } }): Performance
  stop(options?: { at?: At; fadeBeats?: number }): void
  on(
    event: 'beat' | 'bar' | 'section' | 'end',
    handler: (timing: { seconds: number; bar: number; beat: number; section?: string }) => void,
  ): () => void
  routeTrack(id: string, emitter: Emitter | null): void
  routeBus(id: string, emitter: Emitter | null): void
}
export type Report = readonly {
  address: string
  reason: string
  action: 'muted' | 'fallback' | 'blocked'
}[]
export interface Cue {
  readonly capabilities: Report
  play(options?: PlayOptions): Performance
}
export type AssetResolver = (url: string, id: string) => string | Promise<string>
export interface Engine {
  load(bundle: Bundle, options?: { assets?: AssetResolver }): Promise<Cue>
  listener: { setPose(pose: Pose): void }
  spatial: {
    emitter(options: EmitterOptions): Emitter
    importScene(
      scene: Fields,
      bundle: Pick<Bundle, 'content_hash'>,
      poseId?: string,
      start?: number,
    ): Map<string, Emitter>
  }
}
export interface Options {
  quality?: 'auto' | 'low' | 'medium' | 'high'
  fallbacks?: Readonly<Record<string, Instrument>>
}
export interface BalagWebAPI {
  create(
    options: Options & {
      context: AudioContext | OfflineAudioContext
      destination?: AudioNode
    },
  ): Promise<Engine>
  capabilities(bundle: Bundle, options?: Options): Report
  renderOffline(
    bundle: Bundle,
    options?: Options & {
      assets?: AssetResolver
      stems?: boolean
      sampleRate?: number
    },
  ): Promise<{ mix: AudioBuffer; stems: Record<string, AudioBuffer>; capabilities: Report }>
}
