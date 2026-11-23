// a question: disc behind, a glass question mark. Our own drawing (MIT).
import { circle, band, arcPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 12, 9.6),
  pane: band([...arcPts(12, 9.2, 3.1, 200, 400, 10), [12, 12.9], [12, 13.8]], 2.8) + circle(12, 17.4, 1.7),
}
export default icon
