/* Identity glyphs + the product mark.
   A glyph is ONE glass icon from our own set (components/glass), chosen by meaning
   (a project about film gets a clapperboard) and tinted from the seed so two
   neighbours with the same icon still differ. No tiles, no patterns.
     project — keyword match on the name (`hint`) → icon; one of six hues from the seed
     person  — one silhouette for everyone; hue from the seed
     agent   — a bot, in the accent
     pack    — by pack key (media → clapperboard, research → search, core → cube, else puzzle)
     source  — by type (web → globe, mail, chat → message, tool → wrench, file …), graphite
     option  — 1–6 plain dots in die order: order without letters or numerals          */
import type { CSSProperties, ReactNode } from 'react'
import { Glass, type GlassName } from './glass/Glass'

export type GlyphKind = 'project' | 'person' | 'option' | 'pack' | 'source' | 'agent'

type GlyphProps = {
  seed: string; kind: GlyphKind; size?: number; title?: string; className?: string; style?: CSSProperties
  /** Words that say what the thing is (a project's name). Picks the icon; the seed picks the colour. */
  hint?: string
}

function fnv(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619) }
  return h >>> 0
}

/** Six hues (oklch) for things that need telling apart: projects, people, packs. */
export const HUES = [255, 195, 150, 80, 20, 300] as const
export const hueOf = (seed: string) => HUES[fnv(seed) % HUES.length]

type Rule = [RegExp, GlassName]
const match = (rules: Rule[], text: string, fallback: GlassName) => rules.find(([re]) => re.test(text))?.[1] ?? fallback

const PROJECT_RULES: Rule[] = [
  [/\b(film|video|clip|cut|cuts|trailer|teaser|promo|reel|footage|movie|edit)/, 'clapperboard'],
  [/\b(podcast|audio|episode|sound|voice|mix)/, 'mic'],
  [/\b(music|song|album)/, 'music'],
  [/\b(doc|docs|documentation|handbook|guide|writing|copy|blog|article)/, 'file'],
  [/\b(website|web ?site|site|web|landing|homepage|seo)\b/, 'globe'],
  [/\b(inbox)\b/, 'inbox'],
  [/\b(research|study|survey|interview|investigat|explor)/, 'search'],
  [/\b(newsletter|email|mail)\b/, 'mail'],
  [/\b(launch|release|ship|go-live)/, 'rocket'],
  [/\b(pricing|price|finance|budget|invoice|billing|revenue|cost|tax|accounts?)\b/, 'money'],
  [/\b(brand|design|logo|visual|identity)/, 'palette'],
  [/\b(hiring|recruit|team|people|onboard)/, 'people'],
  [/\b(report|metrics|analytics|dashboard|kpi|quarter|q[1-4])\b/, 'chart'],
  [/\b(data|database|migration|server|infra)\b/, 'server'],
  [/\b(mobile|app|ios|android|beta|laptop)\b/, 'laptop'],
  [/\b(event|community|meetup|conference|day|calendar)\b/, 'calendar'],
  [/\b(support|help|ticket|customer)\b/, 'message'],
  [/\b(marketing|campaign|ads?|social)\b/, 'megaphone'],
  [/\b(course|training|lesson|class|book)\b/, 'book'],
  [/\b(shop|store|ecommerce|product)\b/, 'cube'],
  [/\b(client|sales|deal|pitch)\b/, 'briefcase'],
  [/\b(code|api|backend|frontend|engineering|build|cli)\b/, 'terminal'],
  [/\b(bug|fix|incident)\b/, 'bug'],
  [/\b(photo|image|picture|thumbnail)/, 'camera'],
  [/\b(security|auth|access)\b/, 'shield'],
  [/\b(award|win|goal)\b/, 'trophy'],
]
const PACK_RULES: Rule[] = [
  [/^(media|video|film)/, 'clapperboard'], [/^(research|search|web-?search)/, 'search'], [/^core$/, 'cube'], [/^(web|browser|http)/, 'globe'],
  [/^(docs?|pdf|text)/, 'file'], [/^(mail|email)/, 'mail'], [/^(calendar)/, 'calendar'], [/^(code|git|dev|cli)/, 'terminal'],
  [/^(image|images|photo)/, 'image'], [/^(audio|speech|voice)/, 'mic'], [/^(data|sql|sheets?)/, 'server'],
]
const SOURCE_RULES: Rule[] = [
  [/(web|http|url|site|browser|rss)/, 'globe'], [/(mail|email)/, 'mail'], [/(chat|channel|slack|message|call|sms|phone)/, 'message'],
  [/(tool|cli|api|webhook)/, 'wrench'], [/(analytics|metric|chart)/, 'chart'], [/(file|upload|export|pdf|csv|doc|notes?|drive|sheet)/, 'file'],
  [/(research|search)/, 'search'], [/(book|paper|study)/, 'book'], [/(cloud|hosted)/, 'cloud'],
]

/** The die arrangement for 1–6. */
const PIPS: Record<number, [number, number][]> = {
  1: [[12, 12]],
  2: [[8, 16], [16, 8]],
  3: [[6.5, 17.5], [12, 12], [17.5, 6.5]],
  4: [[7.5, 7.5], [16.5, 7.5], [7.5, 16.5], [16.5, 16.5]],
  5: [[6.5, 6.5], [17.5, 6.5], [12, 12], [6.5, 17.5], [17.5, 17.5]],
  6: [[7.5, 6], [16.5, 6], [7.5, 12], [16.5, 12], [7.5, 18], [16.5, 18]],
}
export function optionOrder(seed: string): number {
  const s = seed.trim().toLowerCase()
  if (/^\d+$/.test(s)) return Math.max(1, Math.min(6, parseInt(s, 10) || 1))
  if (/^[a-z]$/.test(s)) return Math.min(6, s.charCodeAt(0) - 96)
  return (fnv(s) % 6) + 1
}

/** Which glass icon a glyph uses (exported for pages that want the same choice). */
export function glyphIcon(kind: Exclude<GlyphKind, 'option'>, seed: string, hint?: string): GlassName {
  const text = `${hint ?? ''} ${seed}`.toLowerCase()
  if (kind === 'project') return match(PROJECT_RULES, text, 'folder')
  if (kind === 'pack') return match(PACK_RULES, seed.toLowerCase(), 'puzzle')
  if (kind === 'source') return match(SOURCE_RULES, text, 'file')
  return kind === 'person' ? 'person' : 'bot'
}

export function Glyph({ seed, kind, size = 16, title, className, style, hint }: GlyphProps) {
  const cls = `gl gl-${kind}${className ? ` ${className}` : ''}`
  if (kind === 'option') {
    const n = optionOrder(seed)
    const r = n === 1 ? 2.8 : n <= 3 ? 2.4 : 2.1
    return (
      <svg className={cls} width={size} height={size} viewBox="0 0 24 24" data-glyph={kind} style={{ flexShrink: 0, display: 'inline-block', verticalAlign: 'middle', ...style }}
        {...(title ? { role: 'img', 'aria-label': title } : { 'aria-hidden': true })}>
        {title && <title>{title}</title>}
        {PIPS[n].map(([x, y], i) => <circle key={i} cx={x} cy={y} r={r} fill="currentColor" />)}
      </svg>
    )
  }
  const name = glyphIcon(kind, seed, hint)
  const tone = kind === 'agent' ? 'accent' : kind === 'source' ? 'graphite' : 'hue'
  return <Glass name={name} size={size} tone={tone} hue={tone === 'hue' ? hueOf(seed) : undefined} title={title} className={cls} style={style} />
}

/* ── the mark ─────────────────────────────────────────────────────────────────
   Two passes: the first bar (amber, derived) and the second that echoes it, shifted
   along (indigo, confirmed). `echo` is the mark; the other candidates stay for reference. */
export type LogoVariant = 'echo' | 'chevrons' | 'settle' | 'overlap' | 'half'
export const LOGO_DEFAULT: LogoVariant = 'echo'
const A = 'var(--logo-amber)'
const N = 'var(--logo-indigo)'
export const LOGO_PATHS: Record<LogoVariant, ReactNode> = {
  // 1 — a second bar echoing the first. Edges sit on whole pixels at 16px (1.5 units = 1px).
  echo: (<><rect x={3} y={4.5} width={13.5} height={6} rx={3} fill={A} /><rect x={7.5} y={13.5} width={13.5} height={6} rx={3} fill={N} /></>),
  // 2 — a doubled chevron: the second stroke follows the first
  chevrons: (<><path d="M5.5 5.5L12 12L5.5 18.5" fill="none" stroke={A} strokeWidth={3} strokeLinecap="round" strokeLinejoin="round" /><path d="M12 5.5L18.5 12L12 18.5" fill="none" stroke={N} strokeWidth={3} strokeLinecap="round" strokeLinejoin="round" /></>),
  // 3 — a dot settling into a ring
  settle: (<><circle cx={12} cy={12} r={8} fill="none" stroke={N} strokeWidth={3} /><circle cx={12} cy={12} r={3.4} fill={A} /></>),
  // 4 — two rounded squares; where they overlap is what holds
  overlap: (<><rect x={3} y={3} width={12.5} height={12.5} rx={3.5} fill="none" stroke={A} strokeWidth={2.4} /><rect x={8.5} y={8.5} width={12.5} height={12.5} rx={3.5} fill="none" stroke={N} strokeWidth={2.4} /><rect x={8.5} y={8.5} width={7} height={7} rx={1.6} fill={N} /></>),
  // 5 — a circle half filled: half derived, half confirmed
  half: (<><circle cx={12} cy={12} r={8} fill="none" stroke={N} strokeWidth={2.6} /><path d="M12 4A8 8 0 0 1 12 20Z" fill={N} /><path d="M12 4A8 8 0 0 0 12 20" fill="none" stroke={A} strokeWidth={2.6} /></>),
}

export function Logo({ size = 20, title = 'second-self', className, variant = LOGO_DEFAULT }: { size?: number; title?: string; className?: string; variant?: LogoVariant }) {
  return (
    <svg className={`logo${className ? ` ${className}` : ''}`} width={size} height={size} viewBox="0 0 24 24" role="img" aria-label={title} style={{ flexShrink: 0, display: 'inline-block' }}>
      <title>{title}</title>
      {LOGO_PATHS[variant]}
    </svg>
  )
}
