import Ajv from 'ajv/dist/2020.js'
import standalone from 'ajv/dist/standalone/index.js'
import { build } from 'esbuild'
import { readFileSync } from 'node:fs'

const ajv = new Ajv({ code: { source: true }, strictRequired: false })
const schema = JSON.parse(readFileSync('bundle.schema.json'))
await build({
  stdin: { contents: standalone(ajv, ajv.compile(schema)), resolveDir: process.cwd() },
  bundle: true,
  format: 'esm',
  outfile: 'dist/validate.js',
})
