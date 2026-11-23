import { useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'

/** Open a task where it sits (`?task=<id>`), optionally at one artifact (`&artifact=<id>`). Opening the open one closes it. */
export function useOpenTask() {
  const [, setParams] = useSearchParams()
  return useCallback((id: string | null, artifactId?: string | null) => {
    setParams((prev) => {
      const n = new URLSearchParams(prev)
      if (id && !artifactId && prev.get('task') === id) id = null
      if (id) n.set('task', id)
      else n.delete('task')
      if (id && artifactId) n.set('artifact', artifactId)
      else n.delete('artifact')
      return n
    })
  }, [setParams])
}
