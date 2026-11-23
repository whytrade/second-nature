// a calendar: binder and rings behind, a glass page with day dots. Our own drawing (MIT).
import { rr, circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3, 4.4, 18, 16.8, 3) + capsule(8, 2.6, 8, 6.4, 2.2) + capsule(16, 2.6, 16, 6.4, 2.2),
  pane: rr(3, 8.6, 18, 12.6, 3) + circle(8, 12.8, 1.15, true) + circle(12, 12.8, 1.15, true) + circle(16, 12.8, 1.15, true) + circle(8, 16.8, 1.15, true) + circle(12, 16.8, 1.15, true),
}
export default icon
