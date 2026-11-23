// a person: head and shoulders behind, a glass torso plate. Our own drawing (MIT).
import { circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 7.4, 4.4) + 'M5.4 20Q5.4 13.2 12 13.2Q18.6 13.2 18.6 20Z',
  pane: 'M5.6 21.6Q3.9 21.6 4.2 19.8Q5 15.2 12 15.2Q19 15.2 19.8 19.8Q20.1 21.6 18.4 21.6Z',
}
export default icon
