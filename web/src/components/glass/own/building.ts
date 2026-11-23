// a building: annex and core behind, a glass tower with windows. Our own drawing (MIT).
import { rr } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(13, 9, 7.8, 12.6, 2.2) + rr(5.6, 4.4, 8.4, 16, 1.8),
  pane: rr(4.2, 2.8, 11.2, 18.8, 2.6) + rr(7, 6.4, 2.2, 2.2, 0.7, true) + rr(10.4, 6.4, 2.2, 2.2, 0.7, true) + rr(7, 10.6, 2.2, 2.2, 0.7, true) + rr(10.4, 10.6, 2.2, 2.2, 0.7, true) + rr(8.6, 15.4, 2.4, 4.2, 0.8, true),
}
export default icon
