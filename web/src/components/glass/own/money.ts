// banknotes: one behind, a glass note in front with a coin mark. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(5.5, 3.8, 16.5, 11, 2.6),
  pane: rr(2, 8.2, 16.5, 12, 2.6) + circle(10.25, 14.2, 2.7, true),
}
export default icon
