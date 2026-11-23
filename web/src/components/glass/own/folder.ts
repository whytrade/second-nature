// a folder: tab and back panel behind, a glass front flap. Our own drawing (MIT).
import { rr } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(2.5, 3.8, 9, 6, 2.2) + rr(2.5, 6, 19, 13, 3),
  pane: rr(2.5, 9.6, 19, 10.8, 3),
}
export default icon
