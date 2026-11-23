// A new project, named in the one overlay (lib/hud.ts): it holds the bottom bar while it is
// open, as dictation does, and the page under it stays as it is. Its name, and a goal if
// there is one; Create, or Cancel (Escape) to leave it.
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { refreshAll } from '../lib/actions'
import { useHotkeys } from '../lib/hotkeys'
import { useHudClaim } from '../lib/hud'
import { useToast } from '../lib/toast'
import { Button, Field } from '../kit'

export function NewProjectDialog({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState('')
  const [goal, setGoal] = useState('')
  const [busy, setBusy] = useState(false)
  const toast = useToast()
  const nav = useNavigate()
  const host = useHudClaim('new-project', 'doing', true, { kind: 'mic', live: false })
  const first = useRef<HTMLInputElement>(null)
  useEffect(() => { if (host) first.current?.focus() }, [host])
  useHotkeys({ Escape: onClose })

  const submit = async () => {
    if (!name.trim() || busy) return
    setBusy(true)
    try {
      const r = await api.createProject({ name: name.trim(), goal: goal.trim() })
      toast.show('Created · plan in Needs you')
      refreshAll()
      onClose()
      nav(`/p/${r.project.id}`)
    } catch (e) {
      toast.error(e)
      setBusy(false)
    }
  }

  if (!host) return null
  return createPortal(
    <div data-testid="new-project-dialog">
      <div className="hud-row">
        <Field value={name} onChange={setName} placeholder="New project" describe="Project name" inputRef={first} onEnter={() => void submit()} testid="new-project-name" />
      </div>
      <div className="hud-row">
        <Field value={goal} onChange={setGoal} placeholder="Goal" onEnter={() => void submit()} testid="new-project-goal" />
        <span className="hud-ctl">
          {name.trim() && <Button primary busy={busy} onClick={() => void submit()} testid="new-project-submit">Create</Button>}
          <Button onClick={onClose} testid="new-project-cancel">Cancel</Button>
        </span>
      </div>
    </div>,
    host,
  )
}
