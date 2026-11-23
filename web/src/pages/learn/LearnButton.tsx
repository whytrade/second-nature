// The one verb on a session being read: learn the chore it did. Once learning, the same
// verb says where it stands and opens it.
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../../api/client'
import type { LearnStatus } from '../../api/types'
import { refresh, usePoll } from '../../lib/poll'
import { useToast } from '../../lib/toast'
import type { Verb } from '../../kit'

const WHERE: Partial<Record<LearnStatus, string>> = { working: 'Learning', waiting: 'Ready for you', accepted: 'In use', cannot: 'Learned', stopped: 'Stopped' }

/** The session's learn verb (a Sheet's), or nothing while it is being looked up. */
export function useLearn(sessionId: string | null): Verb | null {
  const nav = useNavigate()
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const { data } = usePoll(sessionId ? `learn-of:${sessionId}` : null, () => api.learningOf(sessionId!), 8000)
  if (!sessionId || !data) return null
  const go = (id: string) => nav(`/settings/priors?learn=${encodeURIComponent(id)}`)
  if (data.id && data.status && data.status !== 'dropped') {
    return { label: WHERE[data.status] ?? 'Open', run: () => go(data.id!), testid: 'learn-from-open' }
  }
  const start = async () => {
    setBusy(true)
    try {
      const d = await api.learnFrom(sessionId)
      toast.show('Learning from this session', { action: { label: 'Open', run: () => go(d.id) } })
    } catch (e) { toast.error(e) } finally { setBusy(false); refresh(`learn-of:${sessionId}`); refresh('learn') }
  }
  return { label: 'Learn from this', busy, run: () => { void start() }, testid: 'learn-from' }
}
