// sliders: tracks behind, glass knobs. Our own drawing (MIT).
import { circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(3.4, 6.6, 20.6, 6.6, 2) + capsule(3.4, 12, 20.6, 12, 2) + capsule(3.4, 17.4, 20.6, 17.4, 2),
  pane: circle(8.4, 6.6, 3.1) + circle(15.6, 12, 3.1) + circle(10.4, 17.4, 3.1),
}
export default icon
