// a padlock: shackle and keyhole behind, a glass body. Our own drawing (MIT).
import { rr, circle, capsule, band, arcPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: band([[7.5, 13], ...arcPts(12, 8.6, 4.5, 180, 360, 10), [16.5, 13]], 2.5) + rr(9.6, 12.4, 4.8, 7, 1.6),
  pane: rr(4.5, 10, 15, 11.2, 3.5) + circle(12, 14.6, 1.6, true) + capsule(12, 15, 12, 17.6, 1.5, true),
}
export default icon
