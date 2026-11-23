// a plan: card behind, glass list lines. Our own drawing (MIT).
import { rr, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3.4, 3, 17.2, 18, 3.6),
  pane: capsule(7.4, 8, 16.6, 8, 2.4) + capsule(7.4, 12, 16.6, 12, 2.4) + capsule(7.4, 16, 13.2, 16, 2.4),
}
export default icon
