// A link of yours was used: said once, as a fact, with Remove, through the one overlay
// (lib/toast). Said by the panel that made the link while it is open, and by any screen of
// yours whose poll of `/auth/asks` brings `joined`. A use is said once on a screen, then
// marked said on the server so another screen of yours does not say it again. Remove takes
// it back at once: the app's tie and the sign-in it made end; a person is signed out.
import { api } from '../api/client'
import type { Joined } from '../api/types'
import type { HudAction } from './hud'

type Toast = { show: (msg: string, o?: { err?: boolean; action?: HudAction }) => void; error: (e: unknown) => void }

const said = new Set<string>()

export const joinedWords = (j: Joined) =>
  j.for_whom === 'someone' ? `${j.name ?? 'Someone'} joined`
    : j.app ? `Your ${j.label} has the app` : `Your ${j.label} is signed in`

export function sayJoined(list: Joined[] | null | undefined, toast: Toast) {
  for (const j of list ?? []) {
    if (said.has(j.id)) continue
    said.add(j.id)
    const remove = () => {
      api.removeLink(j.id)
        .then(() => toast.show(j.for_whom === 'someone' ? `${j.name ?? 'They'} can’t get in now` : 'Signed out'))
        .catch((e) => toast.error(e))
    }
    toast.show(joinedWords(j), { action: { label: 'Remove', run: remove } })
    void api.toldLink(j.id).catch(() => undefined)
  }
}
