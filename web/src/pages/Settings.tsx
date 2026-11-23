// Settings, from the kit (web/src/kit): four tabs, each one short page of sections whose rows
// open in place. Connections (first: the model, your own agents, devices, channels); People (you, the workspace and who is in it); Learned; Tools (packs, and tool servers linked from outside). Nothing is open
// until pressed (a link for another device is made only then). What only the server's own
// setup turns on is not shown until it is on.
import { useState } from 'react'
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useTheme, type ThemePref } from '../lib/theme'
import { Button, Page, Pick, Row, Section, Sheet } from '../kit'
import { WorkspaceRow, YouRow } from './settings/Identity'
import { DeviceRows, PeopleRows } from './settings/People'
import { FoldersRow, useFolders } from './settings/Workspace'
import { ChannelRows, WhereLead, useChannels } from './settings/Connections'
import { ModelRow, unset, useLlm } from './settings/Model'
import { ToolsRow } from './settings/Tools'
import { AgentsRow } from './settings/Agents'
import Priors from './Priors'
import Packs from './Packs'

const TABS = [{ value: '', label: 'Connections' }, { value: 'people', label: 'People' }, { value: 'priors', label: 'Learned' }, { value: 'packs', label: 'Tools' }]

/** The tabs: where you are in Settings, and the way to the rest of it. */
function Tabs() {
  const nav = useNavigate()
  const at = useLocation().pathname.replace(/^\/settings\/?/, '').split('/')[0]
  return <Pick options={TABS} value={at} onChange={(v) => nav(v ? `/settings/${v}` : '/settings')} testid="set-tab" />
}

export default function Settings() {
  return (
    <div data-testid="settings-page">
      <Routes>
        <Route index element={<Connections />} />
        <Route path="people" element={<People />} />
        <Route path="priors" element={<Priors lead={<Tabs />} />} />
        <Route path="packs" element={<Packs lead={<Tabs />} more={<Servers />} />} />
        <Route path="*" element={<Navigate to="/settings" replace />} />
      </Routes>
    </div>
  )
}

const THEMES: { value: ThemePref; label: string }[] = [{ value: 'system', label: 'System' }, { value: 'light', label: 'Light' }, { value: 'dark', label: 'Dark' }]

function useOpen() {
  const [open, setOpen] = useState<string | null>(null)
  const toggle = (k: string) => setOpen((o) => (o === k ? null : k))
  return { open, toggle, at: (k: string) => ({ open: open === k, onOpen: () => toggle(k) }) }
}

function Connections() {
  const { open, toggle, at } = useOpen()
  const llm = useLlm()
  const channels = useChannels() ?? []
  const shown = channels.filter((c) => c.enabled || c.configured)
  return (
    <Page title="Settings" testid="settings-main">
      <Tabs />
      <Section title="Model" mark="sparkle" tone="accent" testid="set-model">
        <ModelRow own focused={unset(llm)} {...at('model')} />
      </Section>
      <Section title="Agents" mark="bot" tone="accent" testid="set-agents">
        <AgentsRow {...at('agents')} />
      </Section>
      <Section title="Devices" mark="laptop" testid="set-devices">
        <WhereLead />
        <DeviceRows open={open} toggle={toggle} />
      </Section>
      {shown.length > 0 && <Section title="Channels" mark="message" testid="set-channels"><ChannelRows list={channels} /></Section>}
    </Page>
  )
}

/** Tool servers linked from outside: with the other tools. */
function Servers() {
  const { at } = useOpen()
  return <Section title="From outside" mark="plug" testid="set-servers"><ToolsRow {...at('tools')} /></Section>
}

function People() {
  const theme = useTheme()
  const { open, toggle, at } = useOpen()
  const [adding, setAdding] = useState(false)
  const folders = useFolders()
  return (
    <Page title="Settings" testid="settings-people">
      <Tabs />
      <Section title="You" mark="person" tone="accent" testid="set-you">
        <YouRow {...at('you')} />
        <Row mark="palette" title="Theme" facts={[THEMES.find((t) => t.value === theme.pref)?.label]} testid="theme-row" {...at('theme')}>
          <Sheet><Pick options={THEMES} value={theme.pref} onChange={(v) => theme.set(v as ThemePref)} testid="theme" /></Sheet>
        </Row>
      </Section>
      <Section title="Workspace" mark="building" testid="set-workspace"
        control={<Button onClick={() => setAdding((a) => !a)} pressed={adding} testid="person-new">Add person</Button>}>
        <WorkspaceRow {...at('workspace')} />
        <PeopleRows open={open} toggle={toggle} adding={adding} onAdded={() => setAdding(false)} />
        {folders?.enabled && <FoldersRow ws={folders} {...at('folders')} />}
      </Section>
    </Page>
  )
}
