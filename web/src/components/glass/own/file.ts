// documents: a page behind, a glass page in front with two lines of text. Our own drawing (MIT).
import { rr, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(7.6, 2.4, 13, 16.6, 3),
  pane: rr(3.4, 5, 13, 16.6, 3) + capsule(6.8, 11, 13, 11, 1.5, true) + capsule(6.8, 14.8, 11.2, 14.8, 1.5, true),
}
export default icon
