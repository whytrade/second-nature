// a terminal: window behind, a glass prompt. Our own drawing (MIT).
import { rr, capsule, band } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(2.5, 3.8, 19, 16.4, 3.5),
  pane: band([[7, 8.8], [10.6, 12], [7, 15.2]], 2.5) + capsule(12.6, 15.4, 17, 15.4, 2.5),
}
export default icon
