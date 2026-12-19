import { useEffect, useRef, useState } from 'react'

export type OperationalEvent = { type: string; data: Record<string, unknown> }
type Scope = Record<string, string>

const REFRESH_EVENTS = new Set([
  'gps.position',
  'delivery.status.updated',
  'delivery.exception.reported',
  'plan.activated',
  'recovery.proposed',
  'recovery.rejected',
  'plan.recovered',
  'proof.uploaded',
])

const apiBase = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export function useOperationalEvents(
  token: string,
  scopeKey: string,
  onEvent: (event: OperationalEvent) => void,
  refresh: () => void,
) {
  const eventRef = useRef(onEvent)
  const refreshRef = useRef(refresh)
  const [activeSockets, setActiveSockets] = useState(0)
  const [retrying, setRetrying] = useState(false)
  useEffect(() => { eventRef.current = onEvent }, [onEvent])
  useEffect(() => { refreshRef.current = refresh }, [refresh])

  useEffect(() => {
    if (!token || !scopeKey) return
    let stopped = false
    const timers = new Set<number>()
    const sockets = new Set<WebSocket>()
    const scopes = JSON.parse(scopeKey) as Scope[]
    let active = 0
    setActiveSockets(0)
    setRetrying(scopes.length > 0)

    scopes.forEach(scope => {
      let retryDelay = 1000
      let connected = false
      const connect = () => {
        if (stopped) return
        setRetrying(active === 0)
        const wsBase = new URL('/api/v1/ws', apiBase)
        wsBase.protocol = wsBase.protocol === 'https:' ? 'wss:' : 'ws:'
        Object.entries(scope).forEach(([key, value]) => wsBase.searchParams.set(key, value))
        const socket = new WebSocket(wsBase)
        sockets.add(socket)
        socket.onopen = () => {
          if (stopped) { socket.close(); return }
          // Keep the bearer token out of the URL, which may be logged by a proxy.
          socket.send(JSON.stringify({ token }))
        }
        socket.onmessage = message => {
          if (stopped) return
          try {
            const event = JSON.parse(message.data) as OperationalEvent
            if (!event || typeof event.type !== 'string' || !event.data) return
            if (event.type === 'connection.ready') {
              if (!connected) {
                connected = true
                active += 1
                setActiveSockets(active)
                setRetrying(false)
                retryDelay = 1000
                // A reconnect may have missed pushes while offline; fetch current server state.
                refreshRef.current()
              }
              return
            }
            if (!connected) return
            if (REFRESH_EVENTS.has(event.type)) {
              eventRef.current(event)
              refreshRef.current()
            }
          } catch {
            // Ignore malformed frames and keep the connection available for later updates.
          }
        }
        socket.onclose = event => {
          sockets.delete(socket)
          if (stopped) return
          if (event.code === 4401) window.dispatchEvent(new Event('optrroute:session-expired'))
          if (connected) {
            connected = false
            active = Math.max(0, active - 1)
            setActiveSockets(active)
          }
          setRetrying(active === 0)
          const timer = window.setTimeout(() => {
            timers.delete(timer)
            connect()
          }, retryDelay)
          timers.add(timer)
          retryDelay = Math.min(retryDelay * 2, 30000)
        }
        socket.onerror = () => socket.close()
      }
      connect()
    })

    return () => {
      stopped = true
      timers.forEach(timer => window.clearTimeout(timer))
      sockets.forEach(socket => socket.close())
      sockets.clear()
    }
  }, [token, scopeKey])

  return { connected: activeSockets > 0, retrying }
}
