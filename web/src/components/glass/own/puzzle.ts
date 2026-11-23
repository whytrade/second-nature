// puzzle pieces: one behind, a glass piece with two knobs in front. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(9, 2.8, 11.8, 11.8, 3),
  pane: rr(3.6, 8, 12.6, 12.6, 3) + circle(9.9, 7.2, 2.6) + circle(17, 14.3, 2.6),
}
export default icon
