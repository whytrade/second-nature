// an eye: iris behind, a glass lid with the iris showing. Our own drawing (MIT).
import { circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 12, 5.4),
  pane: 'M2.4 12Q12 2.6 21.6 12Q12 21.4 2.4 12Z' + circle(12, 12, 3.8, true),
}
export default icon
