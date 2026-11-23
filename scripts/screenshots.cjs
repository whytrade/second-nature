// Screenshots of the real app (seeded demo tenant) into docs/screens/.
//   make dev   (or: db up, migrate, `uv run python -m backend.seed`, api :8000, web :5173), then
//   node scripts/screenshots.cjs            # BASE=http://localhost:5173 ONLY=home,task to limit
// Needs the preinstalled `playwright` node module and ImageMagick `convert` (optional, shrinks PNGs).
const { chromium } = require('playwright')
const { execFileSync } = require('child_process')
const fs = require('fs')
const path = require('path')

const BASE = process.env.BASE || 'http://localhost:5173'
const OUT = path.join(__dirname, '..', 'docs', 'screens')
const ONLY = process.env.ONLY ? new Set(process.env.ONLY.split(',')) : null
const MAX_BYTES = 600 * 1024
const DESKTOP = { width: 1440, height: 900 }
const MOBILE = { width: 390, height: 844 }

const want = (name) => !ONLY || ONLY.has(name.replace(/-(dark|light|mobile-dark)$/, '')) || ONLY.has(name)

function shrink(file) {
  // Quantise to a 256-colour palette when the PNG is too big for a README.
  if (fs.statSync(file).size <= MAX_BYTES) return
  try {
    execFileSync('convert', [file, '-strip', '-colors', '256', '-define', 'png:compression-level=9', file])
  } catch { /* convert missing: keep the original */ }
}

async function shot(page, name, opts = {}) {
  const file = path.join(OUT, `${name}.png`)
  await page.waitForTimeout(400) // let enter animations settle
  await page.screenshot({ path: file, fullPage: false, ...opts })
  shrink(file)
  console.log(`${name}.png ${Math.round(fs.statSync(file).size / 1024)} KB`)
}

async function newPage(browser, { viewport, scheme }) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2, colorScheme: scheme, reducedMotion: 'reduce' })
  const page = await ctx.newPage()
  return { ctx, page }
}

async function demoLogin(page) {
  const r = await page.request.post(`${BASE}/api/auth/dev-login`, { data: { email: 'demo@example.com' } })
  if (!r.ok()) throw new Error(`dev-login failed: ${r.status()} (run the seed first)`)
}

async function apiGet(page, p) {
  const r = await page.request.get(`${BASE}/api${p}`)
  if (!r.ok()) throw new Error(`GET ${p}: ${r.status()}`)
  return r.json()
}

async function desktopSet(browser, scheme) {
  const { ctx, page } = await newPage(browser, { viewport: DESKTOP, scheme })
  await demoLogin(page)
  const projects = (await apiGet(page, '/projects')).projects
  const slf = projects.find((p) => p.key === 'SLF') || projects.find((p) => !p.is_inbox)

  if (want(`home-${scheme}`)) {
    await page.goto(`${BASE}/`)
    await page.getByTestId('needs-you').locator('.card').first().waitFor()
    await shot(page, `home-${scheme}`)
  }
  if (want(`project-${scheme}`)) {
    await page.goto(`${BASE}/p/${slf.id}`)
    await page.getByTestId('project-page').waitFor()
    await page.waitForLoadState('networkidle')
    await shot(page, `project-${scheme}`)
  }
  if (want(`priors-${scheme}`)) {
    await page.goto(`${BASE}/priors`)
    await page.getByTestId('prior-row').first().waitFor()
    await shot(page, `priors-${scheme}`)
  }
  if (scheme === 'dark' && want('packs-dark')) {
    await page.goto(`${BASE}/packs`)
    await page.locator('[data-testid^=pack-]').first().waitFor()
    await shot(page, 'packs-dark')
  }
  if (scheme === 'dark' && want('task-dark')) {
    // The demo's transcode task carries a real video artifact.
    const detail = await apiGet(page, `/projects/${slf.id}`)
    const tasks = detail.milestones.flatMap((m) => m.tasks)
    let target = null
    for (const t of tasks) {
      const d = await apiGet(page, `/tasks/${t.id}`)
      if (d.artifacts.some((a) => (a.mime || '').startsWith('video/'))) { target = t; break }
    }
    if (!target) throw new Error('no task with a video artifact in the demo data')
    await page.goto(`${BASE}/p/${slf.id}?task=${target.id}`)
    await page.getByTestId('task-drawer').waitFor()
    await page.getByTestId('artifact-video').waitFor()
    await page.waitForFunction(() => {
      const v = document.querySelector('[data-testid=artifact-video]')
      return v && v.readyState >= 2
    }, null, { timeout: 10000 }).catch(() => {})
    await shot(page, 'task-dark')
  }
  await ctx.close()
}

async function onboarding(browser, { viewport, scheme, name }) {
  if (!want(name)) return
  const { ctx, page } = await newPage(browser, { viewport, scheme })
  const stamp = Date.now().toString(36)
  await page.goto(`${BASE}/welcome`)
  await page.getByTestId('onb-name').fill('Ada Moreno')
  // the email field is only there when the server needs one (not on a local install)
  if (await page.getByTestId('onb-email').count()) await page.getByTestId('onb-email').fill(`ada+${stamp}@example.com`)
  await page.getByTestId('onb-next').click()
  // drop: the bundled clip (a dropped folder keeps its relative paths the same way)
  await page.getByTestId('onb-file-input').setInputFiles(path.join(__dirname, '..', 'packs', 'media', 'samples', 'sample.mp4'))
  await page.getByTestId('drop-tree').waitFor()
  await page.getByTestId('onb-next').click()
  await page.getByTestId('onb-skip').click()
  // the guess beat: guesses that cite the files (or, with no model, what the files show)
  await page.locator('[data-testid=onb-guess], [data-testid=onb-guess-plain]').first().waitFor()
  await page.waitForTimeout(600)
  await shot(page, name)
  await ctx.close()
}

async function mobileSet(browser) {
  const { ctx, page } = await newPage(browser, { viewport: MOBILE, scheme: 'dark' })
  await demoLogin(page)
  const projects = (await apiGet(page, '/projects')).projects
  const slf = projects.find((p) => p.key === 'SLF') || projects.find((p) => !p.is_inbox)
  if (want('home-mobile-dark')) {
    await page.goto(`${BASE}/`)
    await page.getByTestId('needs-you').locator('.card').first().waitFor()
    await shot(page, 'home-mobile-dark')
  }
  if (want('project-mobile-dark')) {
    await page.goto(`${BASE}/p/${slf.id}`)
    await page.getByTestId('project-page').waitFor()
    await page.waitForLoadState('networkidle')
    await shot(page, 'project-mobile-dark')
  }
  if (want('priors-mobile-dark')) {
    await page.goto(`${BASE}/priors`)
    await page.getByTestId('prior-row').first().waitFor()
    await shot(page, 'priors-mobile-dark')
  }
  await ctx.close()
}

;(async () => {
  fs.mkdirSync(OUT, { recursive: true })
  const browser = await chromium.launch()
  try {
    await desktopSet(browser, 'dark')
    await desktopSet(browser, 'light')
    await mobileSet(browser)
    await onboarding(browser, { viewport: DESKTOP, scheme: 'dark', name: 'onboarding-dark' })
    await onboarding(browser, { viewport: DESKTOP, scheme: 'light', name: 'onboarding-light' })
    await onboarding(browser, { viewport: MOBILE, scheme: 'dark', name: 'onboarding-mobile-dark' })
  } finally {
    await browser.close()
  }
})().catch((e) => { console.error(e); process.exit(1) })
