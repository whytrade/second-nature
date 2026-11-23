// a magnifier: rim and handle behind, a glass lens. Our own drawing (MIT).
import { circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(10.4, 10.4, 7.6) + circle(10.4, 10.4, 5.4, true) + capsule(15.6, 15.6, 20.6, 20.6, 3.4),
  pane: circle(10.4, 10.4, 6),
}
export default icon
