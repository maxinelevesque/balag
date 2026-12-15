import { BalagWeb } from './dist/index.js'
const start = document.querySelector('#start'),
  stop = document.querySelector('#stop'),
  status = document.querySelector('#status')
start.onclick = async () => {
  start.disabled = true
  status.textContent = 'Preparing audio…'
  let context, timer, perf, point
  async function finish(message) {
    clearInterval(timer)
    stop.disabled = true
    perf?.stop()
    point?.dispose()
    if (context && context.state !== 'closed') await context.close()
    status.textContent = message
    start.disabled = false
  }
  try {
    context = new AudioContext()
    await context.resume()
    const engine = await BalagWeb.create({ context, quality: 'auto' })
    const bundle = await (await fetch('./golden/spatial-nrt-study/source.json')).json()
    bundle.sections = [
      { id: 'explore', name: 'Explore', bars: [1, 5] },
      { id: 'combat', name: 'Combat', bars: [6, 10] },
    ]
    const cue = await engine.load(bundle)
    if (cue.capabilities.length) throw Error(JSON.stringify(cue.capabilities))
    const origin = context.currentTime
    perf = cue.play({ loop: { section: 'explore' }, gainDb: -12, fadeInBeats: 0.5 })
    point = engine.spatial.emitter({ position: [0, 0, -1.5] })
    perf.routeTrack('lead', point)
    let changes = 0,
      transitions = 0,
      current = 'explore',
      beats = 0,
      interruptions = 0,
      previous = origin,
      maxGap = 0
    const wall = performance.now()
    context.onstatechange = () => {
      if (!['running', 'closed'].includes(context.state)) interruptions++
    }
    perf.on('beat', () => beats++)
    perf.on('section', ({ section }) => {
      if (section && section !== current) {
        current = section
        transitions++
      }
    })
    stop.disabled = false
    stop.onclick = () => finish('Stopped\n' + status.textContent)
    timer = setInterval(() => {
      try {
        const now = context.currentTime,
          t = now - origin
        maxGap = Math.max(maxGap, now - previous)
        previous = now
        point.setPose({ position: [1.8 * Math.sin(t * 0.65), 0, -1.5] })
        if (t >= (changes + 1) * 15) {
          changes++
          perf.queueSection(changes % 2 ? 'combat' : 'explore', { at: 'nextBar', crossfadeBeats: 1 })
          perf.setMacro('brightness', changes % 2 ? 0.8 : 0.25, { rampBeats: 2 })
          perf.setTrackGain('kick', changes % 2 ? 0 : -6, { at: 'nextBeat', rampBeats: 0.5 })
        }
        status.textContent = [
          context.state + ' · ' + context.sampleRate + ' Hz',
          t.toFixed(1) + ' / 600 audio seconds',
          ((performance.now() - wall) / 1000).toFixed(1) + ' wall seconds',
          'Beats ' + beats + ' · Transitions requested ' + changes,
          'Transitions observed ' + transitions + ' · ' + current,
          interruptions + ' context interruptions',
          Math.round(maxGap * 1000) + ' ms largest UI tick gap',
        ].join('\n')
        if (t >= 600) finish('Finished\n' + status.textContent)
      } catch (error) {
        finish(String(error))
      }
    }, 33)
  } catch (error) {
    await finish(String(error))
  }
}
