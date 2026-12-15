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
  const fixtures = new Map([
    ['/soak.html', 'text/html'],
    ['/soak.mjs', 'text/javascript'],
    ['/golden/spatial-nrt-study/source.json', 'application/json'],
  ])
  const server = createServer(async (req, res) => {
    const path = req.url
    if (path === '/') {
      res.setHeader('content-type', 'text/html')
      res.end('<!doctype html>')
      return
    }
    if (fixtures.has(path) || /^\/dist\/[a-z0-9_-]+\.js$/.test(path)) {
      try {
        const content = await readFile(new URL('.' + path, import.meta.url))
        res.setHeader('content-type', fixtures.get(path) ?? 'text/javascript')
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
  await spatialSmoke(page)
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
  // Exercise the actual handoff files and the first live section change.
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto(new URL('/soak.html', page.url()).href)
  await page.locator('#start').click()
  await page.waitForFunction(
    () => document.querySelector('#status').textContent.includes('Transitions observed 1 · combat'),
    undefined,
    { timeout: 30000 },
  )
  console.log('Audition', await page.locator('#status').textContent())
  await page.locator('#stop').click()
  await page.waitForFunction(() => document.querySelector('#status').textContent.startsWith('Stopped'))
  assert.deepEqual(errors, [])
}

async function adaptive(page) {
  const b = JSON.parse(
    await readFile(new URL('golden/production-controls-study.json', import.meta.url)),
  )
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

async function spatialSmoke(page) {
  const b = JSON.parse(await readFile(new URL('golden/granular-controls-study.json', import.meta.url)))
  const scene = JSON.parse(
    await readFile(new URL('../examples/spatial-nrt-study/motion.json', import.meta.url)),
  )
  const result = await page.evaluate(
    async ({ b, scene }) => {
      const { BalagWeb } = await import('/dist/index.js')
      const context = new OfflineAudioContext(2, 48000, 24000)
      const engine = await BalagWeb.create({ context, quality: 'low' })
      const wave = new Uint8Array(44 + 4800)
      const view = new DataView(wave.buffer)
      for (const [i, s] of [
        [0, 'RIFF'],
        [8, 'WAVEfmt '],
        [36, 'data'],
      ])
        wave.set(new TextEncoder().encode(s), i)
      for (const [i, n] of [
        [4, wave.length - 8],
        [16, 16],
        [24, 24000],
        [28, 48000],
        [40, 4800],
      ])
        view.setUint32(i, n, true)
      for (const [i, n] of [
        [20, 1],
        [22, 1],
        [32, 2],
        [34, 16],
      ])
        view.setUint16(i, n, true)
      for (let i = 0; i < 2400; i++) view.setInt16(44 + i * 2, Math.sin(i * 0.15) * 3000, true)
      const sha = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', wave)), (x) =>
        x.toString(16).padStart(2, '0'),
      ).join('')
      b.assets['owned-source'] = { status: 'bound', sha256: sha, url: 'assets/' + sha }
      b.schema_version = 23
      b.tracks[0].voices = [
        {
          attack: {
            ...b.events[0],
            id: 'hit',
            frequency: 440,
            note_ids: ['hit'],
            onset_seconds: 0,
            end_seconds: 2,
            updates: [],
            pitch_segments: [],
          },
        },
      ]
      b.master_effects = [
        {
          id: 'space',
          op: 'convolve_ir',
          ir_id: 'owned-source',
          ir_gain_db: -20,
          output_gain_db: 0,
          wet: 0.15,
        },
      ]
      const url = URL.createObjectURL(new Blob([wave], { type: 'audio/wav' }))
      const cue = await engine.load(b, { assets: () => url })
      URL.revokeObjectURL(url)
      const perf = cue.play()
      scene.sources = scene.sources.slice(0, 1)
      scene.sources[0].signal = { source_id: b.content_hash, kind: 'job_tracks', tracks: ['tone'] }
      const points = engine.spatial.importScene(scene, b)
      perf.routeTrack('tone', points.get('tone'))
      const pcm = await context.startRendering()
      const rms = (i) => Math.sqrt(pcm.getChannelData(i).reduce((x, v) => x + v * v, 0) / pcm.length)
      return [rms(0), rms(1)]
    },
    { b, scene },
  )
  console.log('moving source, owned grain and IR', result)
  assert.ok(result.every((x) => Number.isFinite(x) && x > 0) && result[0] !== result[1])
}
