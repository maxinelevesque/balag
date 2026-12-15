import { withPage } from './browser.mjs'
import { readFile, appendFile } from 'node:fs/promises'
import { join } from 'node:path'
const root = process.argv[2]
const request = JSON.parse(await readFile(join(root, 'request.json')))
await withPage(async (page) => {
  const origin = new URL(page.url()).origin
  await page.route(origin + '/assets/*', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (!/^\/assets\/[0-9a-f]{64}$/.test(path)) return route.abort()
    return route.fulfill({ path: join(root, path) })
  })
  await page.exposeFunction('saveAudio', async (name, encoded) => {
    if (!/^(mix|(?:track|bus):[a-z][a-z0-9_-]{0,47})$/.test(name)) throw Error('Unexpected stem')
    await appendFile(join(root, name + '.f32'), Buffer.from(encoded, 'base64'))
  })
  const info = await page.evaluate(async ({ bundle, stems }) => {
    const { BalagWeb } = await import('/dist/index.js')
    const report = BalagWeb.capabilities(bundle)
    if (report.length) throw Error(JSON.stringify(report))
    const audio = await BalagWeb.renderOffline(bundle, { stems })
    for (const [id, buffer] of Object.entries({ mix: audio.mix, ...audio.stems })) {
      const l = buffer.getChannelData(0),
        r = buffer.getChannelData(1)
      for (let start = 0; start < l.length; start += 32768) {
        const block = new Float32Array(2 * Math.min(32768, l.length - start))
        for (let i = 0; i < block.length / 2; i++) {
          block[i * 2] = l[start + i]
          block[i * 2 + 1] = r[start + i]
        }
        const bytes = new Uint8Array(block.buffer)
        let raw = ''
        for (let i = 0; i < bytes.length; i += 8192)
          raw += String.fromCharCode(...bytes.subarray(i, i + 8192))
        await window.saveAudio(id, btoa(raw))
      }
    }
    return {
      browser: navigator.userAgentData?.brands,
      frames: audio.mix.length,
      rate: audio.mix.sampleRate,
    }
  }, request)
  console.log(JSON.stringify({ ...info, version: page.context().browser().version() }))
})
