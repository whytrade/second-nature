// two people: one behind to the right, a glass one in front. Our own drawing (MIT).
import { circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(16.6, 7.2, 3.6) + 'M13.4 12.6Q14.6 11.6 16.6 11.6Q21.8 11.6 22.2 17.2Q22.3 18.4 21.2 18.4H15.2Q15 14.6 13.4 12.6Z',
  pane: circle(9, 8.4, 4) + 'M3.6 21.4Q2.1 21.4 2.3 19.8Q3 14.4 9 14.4Q15 14.4 15.7 19.8Q15.9 21.4 14.4 21.4Z',
}
export default icon
