// Chromium is run on CI or a render host, never required by the source checks.
import { chromium } from 'playwright-core'
import { readFile } from 'node:fs/promises'
import { strict as assert } from 'node:assert'

export async function withPage(run) {
  const browser = await chromium.launch({
    channel: process.env.BALAG_CHROME_CHANNEL ?? 'chrome',
    args: ['--autoplay-policy=no-user-gesture-required'],
  })
  try {
    const page = await browser.newPage()
    await page.route('**/*', async (route) => {
      const url = new URL(route.request().url())
      if (url.origin !== 'https://balag.invalid') return route.abort()
      if (url.pathname === '/')
        return route.fulfill({ contentType: 'text/html', body: '<!doctype html>' })
      if (!/^\/dist\/[a-z0-9_-]+\.js$/.test(url.pathname)) return route.abort()
      return route.fulfill({
        contentType: 'text/javascript',
        body: await readFile(new URL('.' + url.pathname, import.meta.url)),
      })
    })
    await page.goto('https://balag.invalid/')
    return await run(page)
  } finally {
    await browser.close()
  }
}

export async function smoke(page) {
  for (const name of [
    'performance-source15',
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
