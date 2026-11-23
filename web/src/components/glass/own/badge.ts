// a check badge: scalloped seal behind, a glass check. Our own drawing (MIT).
import { band, scallop } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: scallop(12, 12, 9.8, 9, 1.6),
  pane: band([[7.6, 12.3], [10.8, 15.4], [16.6, 9.2]], 2.9),
}
export default icon
