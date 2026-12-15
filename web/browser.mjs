// Chromium is run on CI or a render host, never required by the source checks.
import { createServer } from 'node:http'
import { once } from 'node:events'
import { chromium } from 'playwright-core'
import { readFile } from 'node:fs/promises'
import { strict as assert } from 'node:assert'

export async function withPage(run) {
  const browser = await chromium.launch({
    channel: process.env.BALAG_CHROME_CHANNEL ?? 'chrome',
    args: ['--autoplay-policy=no-user-gesture-required'],
  })
  const server = createServer(async (req, res) => {
    const path = req.url
    if (path === '/') {
      res.setHeader('content-type', 'text/html')
      res.end('<!doctype html>')
      return
    }
    if (/^\/dist\/[a-z0-9_-]+\.js$/.test(path)) {
      try {
        const content = await readFile(new URL('.' + path, import.meta.url))
        res.setHeader('content-type', 'text/javascript')
        res.end(content)
        return
      } catch {}
    }
    res.writeHead(404).end()
  })
  try {
    server.listen(0, '127.0.0.1')
    await once(server, 'listening')
    const page = await browser.newPage()
    await page.goto('http://127.0.0.1:' + server.address().port + '/')
    return await run(page)
  } finally {
    server.close()
    await browser.close()
  }
}

export async function smoke(page) {
  await adaptive(page)
  for (const name of [
    'performance-source15',
    'operator-controls-study',
    'resonant-controls-study',
    'waveform-controls-study',
    'dynamics-controls-study',
    'production-controls-study',
    'expression-controls-study',
  ]) {
    const b = JSON.parse(await readFile(new URL('golden/' + name + '.json', import.meta.url)))
    const result = await page.evaluate(async (b) => {
      const { BalagWeb } = await import('/dist/index.js')
      const { mix, stems, capabilities } = await BalagWeb.renderOffline(b, { stems: true })
      const peak = (audio) => audio.getChannelData(0).reduce((p, s) => Math.max(p, Math.abs(s)), 0)
      return { frames: mix.length, peaks: [peak(mix), ...Object.values(stems).map(peak)], capabilities }
    }, b)
    console.log(name, result)
    assert.equal(result.frames, Math.round(b.time.knots.at(-1).seconds * b.project.sample_rate))
    assert.deepEqual(result.capabilities, [])
    assert.ok(result.peaks.every((p) => p > 0 && p < 1))
  }
}

async function adaptive(page) {
  const b = JSON.parse(await readFile(new URL('golden/production-controls-study.json', import.meta.url)))
  const result = await page.evaluate(async (b) => {
    const { BalagWeb } = await import('/dist/index.js')
    b.sections = [
      { id: 'explore', name: 'Explore', bars: [1, 1] },
      { id: 'combat', name: 'Combat', bars: [2, 2] },
    ]
    const context = new OfflineAudioContext(2, 24000 * 7, 24000)
    const engine = await BalagWeb.create({ context })
    const cue = await engine.load(b)
    const perf = cue.play({
      from: { section: 'explore' },
      loop: { section: 'explore' },
      fadeInBeats: 0.2,
    })
    perf.setTrackGain('glass', -2, { rampBeats: 1 })
    perf.setSend('glass', 'glass', -3, { at: 'nextBeat' })
    perf.queueSection('combat', { at: 'nextBar', crossfadeBeats: 0.5 })
    perf.stop({ at: { seconds: 5 }, fadeBeats: 1 })
    const pcm = (await context.startRendering()).getChannelData(0)
    const peaks = [0, 2, 4, 6].map((t) =>
      pcm.slice(t * 24000, (t + 1) * 24000).reduce((p, x) => Math.max(p, Math.abs(x)), 0),
    )
    const live = new AudioContext()
    await live.resume()
    try {
      const liveEngine = await BalagWeb.create({ context: live })
      const playing = (await liveEngine.load(b)).play({ gainDb: -30 })
      const done = new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(Error('Missing end callback')), 5000)
        playing.on('end', () => {
          clearTimeout(timeout)
          resolve()
        })
      })
      playing.stop({ at: { seconds: live.currentTime + 0.15 } })
      await done
    } finally {
      await live.close()
    }
    return peaks
  }, b)
  console.log('adaptive playback', result)
  assert.ok(result.slice(0, 3).every((x) => x > 0 && x < 1))
  assert.equal(result[3], 0)
}
