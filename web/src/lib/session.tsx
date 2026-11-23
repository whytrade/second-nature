import { createContext, useCallback, useContext } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type Me } from '../api/client'
import { appSignedOut, forgetNamed } from './app'
import { useToast } from './toast'

export type SessionCtx = { me: Me | null; reload: () => Promise<Me | null> }
export const Session = createContext<SessionCtx>({ me: null, reload: async () => null })
export const useSession = () => useContext(Session)

/** Sign this device out, by the person's own choice (the app does not open a workspace for them again). */
export function useSignOut() {
  const { reload } = useSession()
  const toast = useToast()
  const nav = useNavigate()
  return useCallback(async () => {
    appSignedOut.set(true)
    forgetNamed()
    try { await api.logout() } catch (e) { toast.error(e) }
    await reload()
    nav('/welcome')
  }, [reload, toast, nav])
}
