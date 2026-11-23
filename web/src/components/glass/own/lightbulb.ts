// a light bulb: screw base and filament glow behind, a glass bulb. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(8.6, 16.2, 6.8, 5.4, 1.8) + circle(12, 9.6, 3.2),
  pane: circle(12, 9.4, 7) + rr(8.6, 12.5, 6.8, 5, 2.2),
}
export default icon
