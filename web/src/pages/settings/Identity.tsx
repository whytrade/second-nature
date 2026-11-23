// Who you are and which workspace, one row each. You: your mark in your colour and your name,
// and Sign out (this device); opened, name and colour change in place. The workspace: its
// logo once given (traced to glass, as every mark is; until then the plain building mark) and
// its name; opened, the owner changes them.
import { useState } from 'react'
import { api } from '../../api/client'
import { useSession, useSignOut } from '../../lib/session'
import { useToast } from '../../lib/toast'
import { refresh } from '../../lib/poll'
import { SWATCHES, colourOf, learnColours, type Colour } from '../../lib/marks'
import { prepareLogo } from '../../lib/logo'
import { PersonMark } from '../../components/bits'
import { OrgMark, logoUrl } from '../../components/OrgMark'
import { Button, Field, Pick, Row, Sheet } from '../../kit'

const NAMES: Record<Colour, string> = { blue: 'Blue', teal: 'Teal', green: 'Green', amber: 'Amber', coral: 'Coral', violet: 'Violet', graphite: 'Graphite' }
const COLOURS = SWATCHES.map((s) => ({ value: s.key, label: NAMES[s.key] }))
const tidy = (s: string) => s.split(/\s+/).filter(Boolean).join(' ')

type Pending = { name?: string; color?: Colour }

/** You: your mark in your colour, your name, Sign out; opened, your name and your colour. */
export function YouRow({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  const { me, reload } = useSession()
  const toast = useToast()
  const signOut = useSignOut()
  // what was just chosen, shown at once; the server's answer replaces it
  const [mine, setMine] = useState<Pending | null>(null)
  const [typed, setTyped] = useState<string | null>(null)
  if (!me) return null
  const name = mine?.name ?? me.user.name
  const colour = mine?.color ?? colourOf(me.user.name, me.user.color)
  const save = async (b: Pending) => {
    // a new name keeps the colour you see (none chosen: the one your old name gave)
    const body = b.name && !b.color && !me.user.color ? { ...b, color: colour } : b
    setMine(body)
    if (body.color) learnColours([{ name: body.name ?? me.user.name, color: body.color }])
    try { await api.putMe(body); await reload(); refresh('people') } catch (e) { toast.error(e) } finally { setMine(null) }
  }
  const next = tidy(typed ?? name)
  const rename = () => { if (next && next !== name) void save({ name: next }); setTyped(null) }
  return (
    <Row mark={<PersonMark name={name} color={colour} size={18} />} title={<span data-testid="me-name">{name}</span>}
      facts={[NAMES[colour]]} open={open} onOpen={onOpen} testid="id-you"
      verb={{ label: 'Sign out', run: () => void signOut(), testid: 'sign-out' }}>
      <Sheet verbs={next && next !== name ? [{ label: 'Save', run: rename, testid: 'me-name-save' }] : []}>
        <Field label="Name" value={typed ?? name} onChange={setTyped} onEnter={rename} testid="me-name-input" />
        <Pick label="Colour" options={COLOURS} value={colour} onChange={(c) => { if (c !== colour) void save({ color: c as Colour }) }} testid="me-colour" />
      </Sheet>
    </Row>
  )
}

/** The workspace: its logo once given, its name; opened (the owner), both change. */
export function WorkspaceRow({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  const { me, reload } = useSession()
  const toast = useToast()
  const [named, setNamed] = useState<string | null>(null)
  const [typed, setTyped] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  if (!me) return null
  const owner = me.user.role === 'owner'
  const name = named ?? me.tenant.name
  const logo = logoUrl(me.tenant.logo)
  const next = tidy(typed ?? name)
  const rename = async () => {
    setTyped(null)
    if (!next || next === name) return
    setNamed(next)
    try { await api.putWorkspace({ name: next }); await reload() } catch (e) { toast.error(e) } finally { setNamed(null) }
  }
  const take = async (file: File | undefined) => {
    if (!file || busy) return
    setBusy(true)
    try { await api.putLogo(await prepareLogo(file)); await reload() } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  const remove = async () => {
    setBusy(true)
    try { await api.removeLogo(); await reload() } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  return (
    <Row mark={logo ? <OrgMark logo={logo} height={20} maxWidth={20} name={name} /> : 'building'} title={<span data-testid="ws-name">{name}</span>}
      facts={[owner ? null : 'Member']} open={open} onOpen={owner ? onOpen : undefined} testid="id-workspace">
      <Sheet show={logo ? <OrgMark logo={logo} height={48} maxWidth={200} name={name} /> : null}
        verbs={next && next !== name ? [{ label: 'Save', run: () => void rename(), testid: 'ws-name-save' }] : []}>
        <Field label="Name" value={typed ?? name} onChange={setTyped} onEnter={() => void rename()} testid="ws-name-input" />
        <Button onFiles={(f) => void take(f[0])} busy={busy} testid="logo-change">{logo ? 'Change logo' : 'Add logo'}</Button>
        {logo && <Button onClick={() => void remove()} busy={busy} testid="logo-remove">Remove logo</Button>}
      </Sheet>
    </Row>
  )
}
