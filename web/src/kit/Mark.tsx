import { Glass, GLASS_NAMES, type GlassName, type GlassTone } from '../components/glass/Glass'
import './kit.css'

/** Where a thing is in its life. `idle` draws the thing's own mark instead. */
export type State = 'idle' | 'running' | 'waiting' | 'done' | 'failed'

const STATE_WORD: Record<Exclude<State, 'idle'>, string> = { running: 'Running', waiting: 'Waiting', done: 'Done', failed: 'Failed' }

/** A mark: one of the app's glass icons (the existing set, by name), or a state.
 *  A name the set does not have (a pack's typo) draws the plain cube. */
export function Mark({ name, tone = 'graphite', state, size = 18 }: { name?: string; tone?: GlassTone; state?: State; size?: number }) {
  if (state && state !== 'idle') return <span className="k-mark" data-state={state} role="img" aria-label={STATE_WORD[state]} />
  if (!name) return null
  const known = (GLASS_NAMES as string[]).includes(name) ? (name as GlassName) : 'cube'
  return <span className="k-mark"><Glass name={known} tone={tone} size={size} /></span>
}
