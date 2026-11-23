// Style names outside the kit may only go down. Counts distinct class names in every
// style sheet under src/ except the kit's own, and fails when the count is above the
// number kept in style-budget.json. `--lower` writes the new, smaller number.
import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

const root = new URL('../src/', import.meta.url).pathname
const kept = new URL('../style-budget.json', import.meta.url).pathname
const sheets = (dir) => readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
  e.isDirectory() ? sheets(join(dir, e.name)) : e.name.endsWith('.css') ? [join(dir, e.name)] : [])
const names = new Set()
for (const f of sheets(root)) {
  if (f.endsWith('/kit/kit.css')) continue
  const css = readFileSync(f, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\{[^{}]*\}/g, '{}')
  for (const m of css.matchAll(/\.(-?[a-zA-Z_][\w-]*)/g)) names.add(m[1])
}
const max = JSON.parse(readFileSync(kept, 'utf8')).max
const n = names.size
if (process.argv.includes('--lower')) {
  if (n < max) writeFileSync(kept, JSON.stringify({ max: n }) + '\n')
  console.log(`style names outside the kit: ${n} (was ${max})`)
} else if (n > max) {
  console.error(`style names outside the kit: ${n}, over the kept ${max}. Build it from the kit's parts instead of adding a style.`)
  process.exit(1)
} else console.log(`style names outside the kit: ${n} of ${max}`)
