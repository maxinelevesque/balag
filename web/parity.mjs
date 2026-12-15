// Run from the repository root on a Chrome + scsynth render host.
import { spawnSync } from 'node:child_process'
import { appendFileSync, readFileSync, readdirSync } from 'node:fs'
import { capabilities } from './dist/index.js'

const results = []
let failed = false
for (const file of readdirSync('web/golden', { recursive: true }).sort()) {
  if (!file.endsWith('.json')) continue
  const project = file.slice(0, -5)
  const bundle = JSON.parse(readFileSync('web/golden/' + file))
  const reasons = [...new Set(capabilities(bundle).map((entry) => entry.reason))]
  if (reasons.length) {
    results.push([project, 'Unavailable', reasons.join(', ')])
    continue
  }
  const run = spawnSync(
    'balag',
    ['--project', 'examples/' + project, 'compare', '--backends', 'python,web', '--json'],
    { encoding: 'utf8', timeout: 600000 },
  )
  console.log(project, run.stdout, run.stderr)
  if (run.status !== 0) {
    failed = true
    results.push([project, 'Render error', run.error?.message ?? 'See job log'])
    continue
  }
  const report = JSON.parse(run.stdout)
  const misses = Object.entries(report.results)
    .filter(([, result]) => !result.pass)
    .map(([name]) => name)
  results.push([project, report.pass ? 'Pass' : 'Outside tolerance', misses.join(', ')])
}
const table = [
  '| Example | Result | Unavailable features or failing outputs |',
  '|---|---|---|',
  ...results.map((row) => '| ' + row.join(' | ') + ' |'),
].join('\n')
console.log(table)
if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, table + '\n')
if (failed) process.exitCode = 1
