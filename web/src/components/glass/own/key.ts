// a key: blade and teeth behind, a glass bow. Our own drawing (MIT).
import { rr, circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(8, 12, 20.5, 12, 2.8) + rr(15.4, 12, 2.2, 4.2, 0.9) + rr(18.4, 12, 2.2, 3.4, 0.9),
  pane: circle(7.8, 12, 5.4) + circle(7.8, 12, 2, true),
}
export default icon
