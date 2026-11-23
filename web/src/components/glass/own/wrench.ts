// a spanner: handle behind, a glass open-jaw head. Our own drawing (MIT).
import { capsule, band, arcPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(10.6, 10.6, 19.8, 19.8, 3.4),
  pane: band(arcPts(8.2, 8.2, 3.6, 280, 530, 14), 3.6),
}
export default icon
