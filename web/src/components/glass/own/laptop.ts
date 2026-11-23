// a laptop: base and display behind, a glass screen. Our own drawing (MIT).
import { rr } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(1.6, 16.4, 20.8, 4, 1.6) + rr(5.4, 5.4, 13.2, 10.4, 1.6),
  pane: rr(4, 4, 16, 13.4, 2.6),
}
export default icon
