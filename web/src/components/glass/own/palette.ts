// a paint palette: paint behind, a glass palette with wells and a thumb hole. Our own drawing (MIT).
import { circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(7.6, 10, 2.2) + circle(11.6, 6.8, 2.2) + circle(16, 8.6, 2.2),
  pane: 'M12 2.5Q21.5 2.5 21.5 11Q21.5 14.6 18.2 14.6H16.2Q14.4 14.6 14.6 16.6Q14.9 18.6 14.3 19.8Q13.4 21.5 11.6 21.5Q2.5 21.2 2.5 12Q2.5 2.5 12 2.5Z' + circle(7.6, 10, 1.7, true) + circle(11.6, 6.8, 1.7, true) + circle(16, 8.6, 1.7, true),
}
export default icon
