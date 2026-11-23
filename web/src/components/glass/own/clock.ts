// a clock: rim and hands behind, a glass face with the hands showing. Our own drawing (MIT).
import { circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 12, 9.6),
  pane: circle(12, 12, 7.6) + capsule(12, 12.4, 12, 7.4, 1.7, true) + capsule(12, 12.4, 15.2, 14.2, 1.7, true),
}
export default icon
