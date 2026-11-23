// usePoll — the one polling hook. Subscribers sharing a key share one timer and
// one cache entry; local mutations bump a version so in-flight responses that
// started before the mutation are dropped (keeps optimistic updates stable).
import { useCallback, useEffect, useSyncExternalStore } from 'react'

type Entry = {
  data: unknown
  error: Error | null
  loaded: boolean
  subs: Set<() => void>
  fn: () => Promise<unknown>
  ms: number
  timer: number | null
  ver: number
  inflight: boolean
  snap: { data: unknown; error: Error | null; loaded: boolean }
}

const store = new Map<string, Entry>()

function emit(e: Entry) {
  e.snap = { data: e.data, error: e.error, loaded: e.loaded }
  e.subs.forEach((s) => s())
}

async function run(key: string) {
  const e = store.get(key)
  if (!e || e.inflight) return
  e.inflight = true
  const ver = e.ver
  try {
    const data = await e.fn()
    if (e.ver === ver) {
      e.data = data
      e.error = null
      e.loaded = true
      emit(e)
    }
  } catch (err) {
    if (e.ver === ver) {
      e.error = err as Error
      e.loaded = true
      emit(e)
    }
  } finally {
    e.inflight = false
  }
}

function schedule(key: string) {
  const e = store.get(key)
  if (!e || e.subs.size === 0) return
  if (e.timer) window.clearTimeout(e.timer)
  e.timer = window.setTimeout(async () => {
    if (!document.hidden) await run(key)
    schedule(key)
  }, e.ms)
}

/** Re-fetch now (e.g. after a mutation). */
export function refresh(key: string | RegExp) {
  for (const k of store.keys()) if (typeof key === 'string' ? k === key : key.test(k)) {
    const e = store.get(k)!
    e.ver++
    e.inflight = false
    void run(k)
  }
}

/** Optimistic local update; drops responses that were in flight. */
export function mutate<T>(key: string, fn: (d: T) => T) {
  const e = store.get(key)
  if (!e || e.data === undefined) return
  e.ver++
  e.inflight = false
  e.data = fn(e.data as T)
  emit(e)
}

const EMPTY = { data: undefined, error: null, loaded: false }

export function usePoll<T>(key: string | null, fn: () => Promise<T>, ms = 3000) {
  if (key && !store.has(key)) {
    const e: Entry = { data: undefined, error: null, loaded: false, subs: new Set(), fn, ms, timer: null, ver: 0, inflight: false, snap: EMPTY }
    store.set(key, e)
  }
  // the latest fetcher and pace (a screen may poll faster while something is under way)
  if (key) { const e = store.get(key)!; e.fn = fn; e.ms = ms }

  const subscribe = useCallback((cb: () => void) => {
    if (!key) return () => {}
    const e = store.get(key)!
    e.subs.add(cb)
    if (e.subs.size === 1) {
      void run(key)
      schedule(key)
    }
    return () => {
      e.subs.delete(cb)
      if (e.subs.size === 0 && e.timer) {
        window.clearTimeout(e.timer)
        e.timer = null
      }
    }
  }, [key])
  const snap = useSyncExternalStore(subscribe, () => (key ? store.get(key)!.snap : EMPTY))

  useEffect(() => {
    const onVis = () => { if (!document.hidden && key) refresh(key) }
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [key])

  return {
    data: snap.data as T | undefined,
    error: snap.error,
    loading: !snap.loaded,
    refresh: useCallback(() => { if (key) refresh(key) }, [key]),
  }
}
