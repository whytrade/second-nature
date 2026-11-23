// a microphone: holder, stem and foot behind, a glass capsule. Our own drawing (MIT).
import { rr, capsule, band, arcPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: band(arcPts(12, 11, 6.3, 0, 180, 12), 2.2) + capsule(12, 17.4, 12, 20.6, 2.2) + capsule(8.6, 20.8, 15.4, 20.8, 2.2) + rr(9.4, 4.6, 5.2, 8.4, 2.6),
  pane: rr(8, 2.4, 8, 12.6, 4),
}
export default icon
