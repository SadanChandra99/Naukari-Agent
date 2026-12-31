import { useEffect, useRef, useState } from 'react'
import { getToken } from './api'
import type { AgentEvent } from './types'

/** Live activity feed (Server-Sent Events). Reconnects automatically and catches up using the last event id. */
export function useEvents(profile?: string, max = 300): { events: AgentEvent[]; connected: boolean } {
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [connected, setConnected] = useState(false)
  const last = useRef(0)

  useEffect(() => {
    let es: EventSource | null = null
    let timer: number | undefined
    let stopped = false
    const open = () => {
      const q = new URLSearchParams({ token: getToken(), after: String(last.current) })
      if (profile) q.set('profile', profile)
      es = new EventSource(`/api/v1/events?${q}`)
      es.onopen = () => setConnected(true)
      es.onerror = () => { setConnected(false); es?.close(); if (!stopped) timer = window.setTimeout(open, 3000) }
      const handle = (m: MessageEvent) => {
        const ev = JSON.parse(m.data) as AgentEvent
        last.current = Math.max(last.current, ev.id)
        setEvents((prev) => [...prev, ev].slice(-max))
      }
      for (const t of ['log', 'run', 'apply', 'evaluated', 'qa', 'update', 'error', 'challenge', 'challenge_solved', 'activity', 'agent', 'job', 'browser', 'auto']) es.addEventListener(t, handle as EventListener)
    }
    open()
    return () => { stopped = true; window.clearTimeout(timer); es?.close() }
  }, [profile, max])

  return { events, connected }
}
