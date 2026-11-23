// a briefcase: handle and lining behind, a glass case with a clasp. Our own drawing (MIT).
import { rr } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(8.4, 3, 7.2, 6, 2.2) + rr(10.2, 4.7, 3.6, 4.6, 1, true) + rr(4, 7.2, 16, 6.6, 2.4),
  pane: rr(2.5, 9, 19, 11.6, 3.5) + rr(10.5, 12.2, 3, 2.9, 1, true),
}
export default icon
