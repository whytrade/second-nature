// a closed book: page block behind, a glass cover with a spine line. Our own drawing (MIT).
import { rr, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(5, 3, 15.5, 18.6, 2.8),
  pane: rr(3.5, 2.4, 14.6, 16.2, 2.8) + capsule(6.8, 5.2, 6.8, 15.8, 1.2, true),
}
export default icon
