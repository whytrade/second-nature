// a shield: shield behind, a glass check. Our own drawing (MIT).
import { band } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: 'M12 2.4L19.4 5Q20.2 5.3 20.2 6.2V11Q20.2 17.8 12.6 21.4Q12 21.7 11.4 21.4Q3.8 17.8 3.8 11V6.2Q3.8 5.3 4.6 5Z',
  pane: band([[8.2, 11.8], [11, 14.6], [16, 9.2]], 2.8),
}
export default icon
