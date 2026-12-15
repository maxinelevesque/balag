import { automate, gain, inserts, type Window } from './mix.js'
import { db, type Part, type Spec } from './dsp.js'
export function schedule(w: Window, parts: Part[], destination: AudioNode, stem?: string) {
  const { ctx, bundle: b, start, end } = w
  const master = gain(ctx),
    volume = gain(ctx),
    output = gain(ctx)
  const processors: AudioWorkletNode[] = []
  w.detectors = new Map(parts.map((p) => [p.track.id, gain(ctx)]))
  w.effects = []
  const controls = new Map<string, AudioParam>()
  const routes = new Map<string, AudioNode>()
  const buses = new Map<string, GainNode>()
  for (const bus of b.buses as readonly Spec[]) {
    const input = gain(ctx),
      level = gain(ctx)
    buses.set(bus.id, input)
    automate(w, level.gain, bus.gain_db ?? 0, bus.return_automation, db)
    inserts(w, input, bus.effects).connect(level)
    routes.set('bus:' + bus.id, level)
    if (!stem || stem === 'bus:' + bus.id) level.connect(master)
  }
  for (const part of parts) {
    const t = part.track
    const node = new AudioWorkletNode(ctx, 'balag-track-v1', {
      numberOfInputs: 0,
      numberOfOutputs: 1,
      outputChannelCount: [part.patch.multisample ? 2 : (part.patch.granular?.output_channels ?? 1)],
      processorOptions: { start, from: w.from, until: w.until, end, part },
    })
    processors.push(node)
    const pan = ctx.createStereoPanner()
    pan.pan.value = t.pan
    const strip = gain(ctx)
    node.connect(pan)
    inserts(w, pan, t.effects).connect(w.detectors.get(t.id)!).connect(strip)
    routes.set('track:' + t.id, strip)
    controls.set('track:' + t.id, strip.gain)
    if (!stem || stem === 'track:' + t.id) strip.connect(master)
    for (const id of Object.keys(t.sends ?? {})) {
      const send = gain(ctx)
      automate(w, send.gain, t.sends[id], t.send_automation?.[id], db)
      const trim = gain(ctx)
      controls.set('send:' + t.id + '/' + id, trim.gain)
      strip.connect(send).connect(trim).connect(buses.get(id)!)
    }
  }
  master.connect(volume)
  automate(w, volume.gain, b.project.master_gain_db, b.project.master_gain_automation, db)
  const final = stem ? volume : inserts(w, volume, b.master_effects)
  final.connect(output).connect(destination)
  output.gain.setValueAtTime(0, end)
  processors.push(...w.effects)
  function stop(at = ctx.currentTime) {
    output.gain.cancelScheduledValues(at).setValueAtTime(0, at)
    for (const node of processors) node.port.postMessage({ stop: at })
  }
  return { stop, processors, output, controls, routes, master }
}
