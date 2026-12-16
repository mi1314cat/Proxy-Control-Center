import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError, setCsrf, type Appearance, type Host, type ProjectDef, type PccRole, type SiteInfo } from './api'
import { withBase } from './base'
import { notifyInventoryChanged } from './nodesChanged'
import {
  DEFAULT_BRAND, FALLBACK_APPEARANCE, applyAppearance, readOverride, resolveMode,
  watchSystemMode, writeOverride, type ModeOverride, type ResolvedMode,
} from './theme'

export interface Me {
  user: { id: number; username: string; role: string }
  csrf: string
  version: { version: string; codename: string; commit: string; protocol_version: number
    release?: string; pin?: string }
  demo_mode?: boolean
  session_expires_at?: number
  role: PccRole
  capabilities: string[]
  base_path?: string
  must_change_password?: boolean
  session_count?: number
  avatar?: { preset: string; text: string }
}

/** 外观补丁：只带要改的字段；`primary`/`primary_hex` 走同一接口。 */
export interface AppearancePatch {
  primary?: string
  primary_hex?: string
  mode?: Appearance['mode']
  brand?: string
  tagline?: string
  login_ambient?: boolean
}

interface Store {
  me: Me | null
  loading: boolean
  /** 会话失效/保存失败时给登录页的一句人话（空 = 没有）。 */
  authNotice: string
  /** 清掉本机浏览器缓存并重载（登录页「清除本地缓存并重试」用）。 */
  clearLocalCache: () => void
  role: PccRole | null
  site: SiteInfo
  appearance: Appearance
  projects: ProjectDef[]
  hosts: Host[]
  manifestErrors: string[]
  connected: boolean
  events: { seq: number; event: string; data: unknown }[]
  can: (capability: string) => boolean
  login: (u: string, p: string) => Promise<void>
  setup: (u: string, p: string) => Promise<void>
  logout: () => Promise<void>
  /** `notify=true` 才把 401 写成登录页可见的提示；首屏匿名访问用 false。 */
  refreshMe: (notify?: boolean) => Promise<Me | null>
  refreshProjects: () => Promise<void>
  refreshHosts: () => Promise<void>
  refreshAll: () => Promise<void>
  refreshSite: () => Promise<void>
  /** 保存外观：乐观生效；失败回滚到上一个值并抛出（调用方提示）。返回后端 warning。 */
  updateAppearance: (patch: AppearancePatch) => Promise<string | null>
  setLocalAppearance: (a: Appearance) => void
}

const Ctx = createContext<Store>({} as Store)
export const useStore = () => useContext(Ctx)

const FALLBACK_SITE: SiteInfo = {
  title: DEFAULT_BRAND,
  subtitle: '统一代理基础设施',
  appearance: FALLBACK_APPEARANCE,
}

/** 品牌名/副标题/模式/氛围开关可以在本地立刻生效；主色变量要等后端算好。 */
function optimisticAppearance(prev: Appearance, patch: AppearancePatch): Appearance | null {
  const next: Appearance = { ...prev }
  let touched = false
  if (patch.brand !== undefined) { next.brand = patch.brand.trim() || DEFAULT_BRAND; touched = true }
  if (patch.tagline !== undefined) { next.tagline = patch.tagline; touched = true }
  if (patch.mode !== undefined) { next.mode = patch.mode; touched = true }
  if (patch.login_ambient !== undefined) { next.login_ambient = patch.login_ambient; touched = true }
  return touched ? next : null
}

export function StoreProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null>(null)
  const [loading, setLoading] = useState(true)
  const [authNotice, setAuthNotice] = useState('')
  const [projects, setProjects] = useState<ProjectDef[]>([])
  const [hosts, setHosts] = useState<Host[]>([])
  const [manifestErrors, setManifestErrors] = useState<string[]>([])
  const [connected, setConnected] = useState(false)
  const [events, setEvents] = useState<Store['events']>([])
  const [site, setSite] = useState<SiteInfo>(FALLBACK_SITE)
  const siteRef = useRef<SiteInfo>(FALLBACK_SITE)
  const esRef = useRef<EventSource | null>(null)

  const commitSite = useCallback((next: SiteInfo, override: ModeOverride = readOverride()) => {
    siteRef.current = next
    setSite(next)
    applyAppearance(next.appearance, override)
  }, [])

  const refreshMe = useCallback(async (notify = false): Promise<Me | null> => {
    try {
      const data = await api.get<Me>('/api/me')
      setCsrf(data.csrf)
      setMe(data)
      setAuthNotice('')
      return data
    } catch (e) {
      setMe(null)
      const status = e instanceof ApiError ? e.status : 0
      // 只有"用户主动登录"或"用着用着会话失效"才提示。首屏匿名访问（没有 Cookie）
      // 本来就会 401，那是正常登录页，不能一进来就甩一条"会话没有建立"。
      if (notify) {
        setAuthNotice(status === 401
          ? '会话没有建立：登录可能已成功，但浏览器没有把会话 Cookie 带上。请重新登录；仍不行就点「清除本地缓存并重试」。'
          : (e instanceof Error && e.message
            ? `读取登录状态失败：${e.message}`
            : '读取登录状态失败，请稍后重试'))
      }
      return null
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
    // 关键：**登录接口 200 不等于登录成功**。必须再拉一次 /api/me 确认浏览器
    // 真的带上了会话 Cookie；否则旧实现会弹「登录成功」然后静默停在登录页。
    const who = await refreshMe(true)
    if (!who) {
      throw new Error('登录请求成功了，但浏览器没有保存/回传会话 Cookie。'
        + '常见原因：浏览器里残留了一条旧的 Secure 同名 Cookie（旧版本 https 部署留下的），'
        + '明文 http 无法覆盖它。请点「清除本地缓存并重试」；仍不行就手动清除本站 Cookie。')
    }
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
    setAuthNotice('')
  }, [])

  const clearLocalCache = useCallback(() => {
    try { localStorage.clear() } catch { /* 隐私模式 */ }
    try { sessionStorage.clear() } catch { /* 隐私模式 */ }
    try { location.reload() } catch { /* 无法重载时至少已清缓存 */ }
  }, [])

  const refreshSite = useCallback(async () => {
    try {
      const s = await api.get<SiteInfo>('/api/site')
      const merged: SiteInfo = {
        title: s.title || DEFAULT_BRAND,
        subtitle: s.subtitle || '',
        public_url: s.public_url ?? '',
        appearance: s.appearance ?? FALLBACK_APPEARANCE,
      }
      commitSite(merged)
    } catch { /* 站点信息失败不影响使用 */ }
  }, [commitSite])

  const setLocalAppearance = useCallback((a: Appearance) => {
    const next: SiteInfo = { ...siteRef.current, title: a.brand, subtitle: a.tagline,
      appearance: a }
    commitSite(next)
  }, [commitSite])

  const updateAppearance = useCallback(async (patch: AppearancePatch) => {
    const prev = siteRef.current
    const optimistic = optimisticAppearance(prev.appearance, patch)
    const overrideNext = patch.mode !== undefined ? null : readOverride()
    if (optimistic) {
      // 品牌/模式/氛围立刻生效（不用等网络），失败再整体回滚
      if (overrideNext === null) writeOverride(null)
      commitSite({ ...prev, title: optimistic.brand, subtitle: optimistic.tagline,
        appearance: optimistic }, overrideNext)
    }
    try {
      const r = await api.put<{ appearance: Appearance; warning: string | null }>(
        '/api/system/appearance', patch)
      if (patch.mode !== undefined) writeOverride(null)
      commitSite({ ...prev, title: r.appearance.brand, subtitle: r.appearance.tagline,
        appearance: r.appearance }, patch.mode !== undefined ? null : readOverride())
      return r.warning ?? null
    } catch (e) {
      commitSite(prev, readOverride())
      throw e
    }
  }, [commitSite])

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

  // 跟随系统：系统切换时重算并重落变量
  useEffect(() => {
    return watchSystemMode(() => {
      if (siteRef.current.appearance.mode === 'system' && !readOverride()) {
        applyAppearance(siteRef.current.appearance, null)
      }
    })
  }, [])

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
            setTimeout(() => {
              void refreshHosts()
              // 审计 ❌-6 / P1：装/卸内核、删节点后 `/api/cores` 与 `/api/nodes`
              // 都要失效重拉。后端 `post_action` 已在任务终态后自动清点，
              // 这里只是**通知**订阅方（内核卡 / 节点页 / 仪表盘）重拉 DB 快照。
              notifyInventoryChanged()
            }, 1200)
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
    const h = () => {
      setMe(null)
      setAuthNotice('会话已失效，请重新登录')
    }
    window.addEventListener('pcc:unauthorized', h)
    return () => window.removeEventListener('pcc:unauthorized', h)
  }, [])

  const value = useMemo<Store>(() => ({
    me, loading, authNotice, clearLocalCache,
    role: me?.role ?? null,
    site,
    appearance: site.appearance,
    projects, hosts, manifestErrors, connected, events,
    can: (capability: string) => Boolean(me?.capabilities?.includes(capability)),
    login, setup, logout, refreshMe, refreshProjects, refreshHosts, refreshAll,
    refreshSite, updateAppearance, setLocalAppearance,
  }), [me, loading, authNotice, clearLocalCache, site, projects, hosts,
    manifestErrors, connected, events,
    login, setup, logout, refreshMe, refreshProjects, refreshHosts, refreshAll,
    refreshSite, updateAppearance, setLocalAppearance])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

/* ------------------------------------------------------------------ theme */
/**
 * 设备级主题开关（侧栏）。
 *
 * - 站点默认值来自 admin 的「主题模式」（`appearance.mode`）；
 * - 侧栏开关写 localStorage 覆盖，只影响这台设备的浏览器；
 * - `system` 时跟随 `prefers-color-scheme` 实时变化。
 */
export function useTheme() {
  const { appearance } = useStore()
  const [override, setOverride] = useState<ModeOverride>(() => readOverride())
  const [tick, setTick] = useState(0)

  const theme: ResolvedMode = resolveMode(appearance.mode, override)

  useEffect(() => {
    applyAppearance(appearance, override)
  }, [appearance, override, tick])

  useEffect(() => {
    if (appearance.mode !== 'system' || override) return
    return watchSystemMode(() => setTick((v) => v + 1))
  }, [appearance.mode, override])

  const setMode = useCallback((mode: ModeOverride) => {
    writeOverride(mode)
    setOverride(mode)
  }, [])

  const toggle = useCallback(() => {
    setOverride((cur) => {
      const now = resolveMode(appearance.mode, cur)
      const next: ModeOverride = now === 'dark' ? 'light' : 'dark'
      writeOverride(next)
      return next
    })
  }, [appearance.mode])

  return { theme, mode: appearance.mode, setMode, toggle, following: !override }
}
