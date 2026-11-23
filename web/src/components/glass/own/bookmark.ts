// bookmarks: one behind, a glass one in front. Our own drawing (MIT).
import { roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[8.4, 2], [19.6, 2], [19.6, 19], [14, 15.2], [8.4, 19]], 1.8),
  pane: roundedPoly([[4.6, 4.2], [15.6, 4.2], [15.6, 21.4], [10.1, 17.2], [4.6, 21.4]], 1.8),
}
export default icon
