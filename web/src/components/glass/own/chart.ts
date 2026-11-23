// a bar chart: card behind, glass bars. Our own drawing (MIT).
import { rr } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3, 3, 18, 18, 4),
  pane: rr(6.2, 11.2, 3.4, 6.8, 1.5) + rr(10.3, 6.4, 3.4, 11.6, 1.5) + rr(14.4, 9, 3.4, 9, 1.5),
}
export default icon
