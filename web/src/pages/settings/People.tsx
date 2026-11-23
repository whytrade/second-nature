// Settings → people and devices, from the kit. People: the others, each in their mark (you are under You); the owner signs a
// member out everywhere (asked once, in the row); one more by name; someone new by a link.
// Devices (under where it runs): your computers with the app, another device by a link. A link is made only when
// its row is opened, and is all it takes: no step here, no code to type.
import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { AppDevice, Person } from '../../api/types'
import { mutate, refresh, usePoll } from '../../lib/poll'
import { useSession } from '../../lib/session'
import { useToast } from '../../lib/toast'
import { learnColours } from '../../lib/marks'
import { PersonMark } from '../../components/bits'
import { LinkSheet, useReach } from '../../components/DeviceCode'
import { Field, Row, Sheet } from '../../kit'

type Open = { open: string | null; toggle: (k: string) => void }

/** Who can be asked, assigned or waited on, each in their mark; one more by name (`adding`);
 *  someone new by a link (owner). */
export function PeopleRows({ open, toggle, adding, onAdded }: Open & { adding: boolean; onAdded: () => void }) {
  const { data } = usePoll<{ people: Person[] }>('people', api.people, 15000)
  const people = data?.people
  const { me } = useSession()
  const owner = me?.user.role === 'owner'
  useEffect(() => { if (people) learnColours(people) }, [people])
  return (
    <>
      {adding && <AddPerson onDone={onAdded} />}
      {(people ?? []).filter((p) => !(p.user_id && p.user_id === me?.user.id)).map((p) => (
        <PersonRow key={p.id} p={p} owner={owner}
          open={open === `p:${p.id}`} onOpen={() => toggle(`p:${p.id}`)} />
      ))}
      {owner && <LinkRow whom="someone" mark="send" title="Invite someone" open={open === 'invite'} onOpen={() => toggle('invite')} testid="invite" />}
    </>
  )
}

/** A person: their mark, name and title. The owner signs a member out everywhere: every
 *  sign-in ends, their unused links and their agents' keys stop. Not undone, so it asks. */
function PersonRow({ p, owner, open, onOpen }: { p: Person; owner: boolean; open: boolean; onOpen: () => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const member = owner && p.role === 'member' && !!p.user_id
  const go = async () => {
    setBusy(true)
    try { await api.signOutMember(p.user_id!); toast.show(`${p.name} is signed out everywhere`); onOpen() } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  return (
    <Row mark={p.kind === 'agent' ? 'bot' : <PersonMark name={p.name} color={p.color} size={18} />} tone={p.kind === 'agent' ? 'accent' : undefined}
      title={p.name} facts={[p.title]} testid="person"
      verb={member ? { label: 'Sign out', run: onOpen, testid: 'person-sign-out' } : undefined} open={open} onOpen={member ? onOpen : undefined}>
      <Sheet text={`Every sign-in of ${p.name} ends; their unused links and their agents’ keys stop.`}
        verbs={[{ label: 'Sign out everywhere', run: () => void go(), busy, testid: 'person-sign-out-confirm' }, { label: 'Cancel', run: onOpen }]} />
    </Row>
  )
}

function AddPerson({ onDone }: { onDone: () => void }) {
  const toast = useToast()
  const [name, setName] = useState('')
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const add = async () => {
    if (!name.trim() || busy) return
    setBusy(true)
    try {
      const r = await api.addPerson({ name: name.trim(), title: title.trim() || undefined })
      mutate<{ people: Person[] }>('people', () => r)
      setName(''); setTitle('')
    } catch (err) { toast.error(err) } finally { setBusy(false); refresh('people') }
  }
  return (
    <Row mark="person" title="New person" open onOpen={onDone} testid="person-add-row">
      <Sheet verbs={[{ label: 'Add', run: () => void add(), disabled: !name.trim(), busy, testid: 'person-add' }, { label: 'Done', run: onDone }]}>
        <Field label="Name" value={name} onChange={setName} onEnter={() => void add()} testid="person-name" />
        <Field label="Title" value={title} onChange={setTitle} onEnter={() => void add()} testid="person-title" />
      </Sheet>
    </Row>
  )
}

/** Your other computers with the app (each Sign out), and another device by a link. */
export function DeviceRows({ open, toggle }: Open) {
  const toast = useToast()
  const [list, setList] = useState<AppDevice[]>([])
  useEffect(() => {
    let live = true
    const load = () => api.appDevices().then((r) => { if (live) setList(r.devices) }).catch(() => undefined)
    void load()
    const t = window.setInterval(load, 15000)
    return () => { live = false; window.clearInterval(t) }
  }, [])
  const out = async (id: string) => {
    try { setList((await api.appSignOut(id)).devices) } catch (e) { toast.error(e) }
  }
  return (
    <>
      {list.filter((d) => !d.this).map((d) => (
        <Row key={d.id} mark="laptop" title={d.name} facts={[d.label]} testid="computer"
          verb={{ label: 'Sign out', run: () => void out(d.id), testid: 'computer-sign-out' }} />
      ))}
      <LinkRow whom="me" mark="send" title="Another device" open={open === 'device'} onOpen={() => toggle('device')} testid="join-device" />
    </>
  )
}

/** A device or a person in by a link: the row; opened, the link. Absent where only this
 *  computer can reach the server (no link could be used). */
function LinkRow({ whom, mark, title, open, onOpen, testid }: {
  whom: 'me' | 'someone'; mark: string; title: string; open: boolean; onOpen: () => void; testid: string
}) {
  const reach = useReach()
  if (!reach || reach.shut) return null
  return (
    <Row mark={mark} title={title} open={open} onOpen={onOpen} testid={testid}>
      <LinkSheet whom={whom} origin={reach.origin} />
    </Row>
  )
}
