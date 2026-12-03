import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { api, setCsrf, type Host, type ProjectDef, type PccRole, type SiteInfo } from './api'
import { withBase } from './base'

export interface Me {
  user: { id: number; username: string; role: string }
  csrf: string
  version: { version: string; codename: string; commit: string; protocol_version: number }
  demo_mode?: boolean
  session_expires_at?: number
  role: PccRole
  capabilities: string[]
  base_path?: string
  must_change_password?: boolean
  session_count?: number
  avatar?: { preset: string; text: string }
}

interface Store {
  me: Me | null
  loading: boolean
  role: PccRole | null
  site: SiteInfo
  projects: ProjectDef[]
  hosts: Host[]
  manifestErrors: string[]
  connected: boolean
  events: { seq: number; event: string; data: unknown }[]
  can: (capability: string) => boolean
  login: (u: string, p: string) => Promise<void>
  setup: (u: string, p: string) => Promise<void>
  logout: () => Promise<void>
  refreshMe: () => Promise<void>
  refreshProjects: () => Promise<void>
  refreshHosts: () => Promise<void>
  refreshAll: () => Promise<void>
}

const Ctx = createContext<Store>({} as Store)
export const useStore = () => useContext(Ctx)

export function StoreProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null>(null)
  const [loading, setLoading] = useState(true)
  const [projects, setProjects] = useState<ProjectDef[]>([])
  const [hosts, setHosts] = useState<Host[]>([])
  const [manifestErrors, setManifestErrors] = useState<string[]>([])
  const [connected, setConnected] = useState(false)
  const [events, setEvents] = useState<Store['events']>([])
  const [site, setSite] = useState<SiteInfo>({ title: 'Proxy Control Center', subtitle: '统一代理基础设施' })
  const esRef = useRef<EventSource | null>(null)

  const refreshMe = useCallback(async () => {
    try {
      const data = await api.get<Me>('/api/me')
      setCsrf(data.csrf)
      setMe(data)
    } catch {
      setMe(null)
    }
  }, [])

  const refreshProjects = useCallback(async () => {
    try {
      const data = await api.get<{ projects: ProjectDef[]; manifest_errors: string[] }>('/api/projects')
      setProjects(data.projects ?? [])
      setManifestErrors(data.manifest_errors ?? [])
    } catch { /* surfaced by callers */ }
  }, [])

  const refreshHosts = useCallback(async () => {
    try {
      const data = await api.get<{ hosts: Host[] }>('/api/hosts')
      setHosts(data.hosts ?? [])
    } catch { /* ignore */ }
  }, [])

  const refreshAll = useCallback(async () => {
    await Promise.all([refreshProjects(), refreshHosts()])
  }, [refreshProjects, refreshHosts])

  const login = useCallback(async (u: string, p: string) => {
    const r = await api.post<{ csrf: string }>('/api/auth/login', { username: u, password: p })
    setCsrf(r.csrf)
    await refreshMe()
    await refreshAll()
  }, [refreshMe, refreshAll])

  const setup = useCallback(async (u: string, p: string) => {
    const r = await api.post<{ csrf: string }>('/api/setup', { username: u, password: p })
    setCsrf(r.csrf)
    await refreshMe()
    await refreshAll()
  }, [refreshMe, refreshAll])

  const logout = useCallback(async () => {
    try { await api.post('/api/auth/logout') } catch { /* ignore */ }
    setMe(null)
  }, [])

  const refreshSite = useCallback(async () => {
    try {
      const s = await api.get<SiteInfo>('/api/site')
      setSite(s)
      document.title = s.title || 'Proxy Control Center'
    } catch { /* 站点信息失败不影响使用 */ }
  }, [])

  // boot
  useEffect(() => {
    ;(async () => {
      await refreshSite()
      await refreshMe()
      setLoading(false)
    })()
  }, [refreshMe, refreshSite])

  // load data once authenticated
  useEffect(() => {
    if (!me) return
    void refreshAll()
  }, [me, refreshAll])

  // live event stream
  useEffect(() => {
    if (!me) return
    let stopped = false
    const connect = () => {
      if (stopped) return
      const es = new EventSource(withBase('/api/events'))
      esRef.current = es
      es.onopen = () => setConnected(true)
      es.onerror = () => {
        setConnected(false)
        es.close()
        if (!stopped) setTimeout(connect, 3000)
      }
      const onTask = (e: MessageEvent) => {
        try {
          const data = JSON.parse(e.data)
          setEvents((v) => [...v.slice(-60), { seq: Date.now(), event: 'task', data }])
          // a task finishing changes inventory shortly after
          if (['succeeded', 'failed', 'cancelled', 'timeout'].includes(data.state)) {
            setTimeout(() => { void refreshHosts() }, 1200)
          }
        } catch { /* ignore */ }
      }
      es.addEventListener('task', onTask as EventListener)
      es.addEventListener('task_log', ((e: MessageEvent) => {
        try {
          const data = JSON.parse(e.data)
          setEvents((v) => [...v.slice(-60), { seq: Date.now(), event: 'task_log', data }])
        } catch { /* ignore */ }
      }) as EventListener)
    }
    connect()
    return () => { stopped = true; esRef.current?.close(); setConnected(false) }
  }, [me, refreshHosts])

  useEffect(() => {
    const h = () => setMe(null)
    window.addEventListener('pcc:unauthorized', h)
    return () => window.removeEventListener('pcc:unauthorized', h)
  }, [])

  const value = useMemo<Store>(() => ({
    me, loading,
    role: me?.role ?? null,
    site,
    projects, hosts, manifestErrors, connected, events,
    can: (capability: string) => Boolean(me?.capabilities?.includes(capability)),
    login, setup, logout, refreshMe, refreshProjects, refreshHosts, refreshAll,
  }), [me, loading, site, projects, hosts, manifestErrors, connected, events,
    login, setup, logout, refreshMe, refreshProjects, refreshHosts, refreshAll])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

/* ------------------------------------------------------------------ theme */
export function useTheme() {
  const [theme, setTheme] = useState<'dark' | 'light'>(() =>
    (localStorage.getItem('pcc-theme') as 'dark' | 'light') ?? 'light')
  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark')
    localStorage.setItem('pcc-theme', theme)
  }, [theme])
  return { theme, setTheme, toggle: () => setTheme((t) => (t === 'dark' ? 'light' : 'dark')) }
}
