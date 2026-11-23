// a sparkle: a small star behind, a glass star in front. Our own drawing (MIT).
import { star4 } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: star4(16.4, 7.6, 5.4, 0.22),
  pane: star4(10.2, 13.8, 8.4, 0.2),
}
export default icon
