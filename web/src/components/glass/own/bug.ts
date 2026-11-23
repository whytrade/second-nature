// a beetle: head, legs and body behind, a glass shell split down the middle. Our own drawing (MIT).
import { rr, circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 6.4, 3.2) + rr(7.6, 8.6, 8.8, 12, 4.4) + capsule(4, 9, 7.6, 11, 1.7) + capsule(3.4, 14.2, 7.4, 14.2, 1.7) + capsule(4, 19.4, 7.6, 17.4, 1.7) + capsule(20, 9, 16.4, 11, 1.7) + capsule(20.6, 14.2, 16.6, 14.2, 1.7) + capsule(20, 19.4, 16.4, 17.4, 1.7),
  pane: rr(6.8, 7.6, 10.4, 14, 5.2) + capsule(12, 10.6, 12, 19.2, 1.2, true),
}
export default icon
