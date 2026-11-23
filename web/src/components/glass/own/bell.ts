// a bell: clapper, crown and lip behind, a glass dome. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 19.4, 2.4) + rr(10.4, 1.8, 3.2, 3, 1.4) + rr(3.4, 14.8, 17.2, 3, 1.5),
  pane: 'M12 3.2Q17.4 3.4 17.9 9L18.3 13.4Q18.5 15.2 19.6 16.2Q20.3 17 19.3 17.4H4.7Q3.7 17 4.4 16.2Q5.5 15.2 5.7 13.4L6.1 9Q6.6 3.4 12 3.2Z',
}
export default icon
