import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, ChevronDown, ChevronLeft, ChevronRight, Copy, Eraser, Lock, Maximize2,
  Minimize2, Play, RefreshCw, RotateCcw, ShieldAlert, Square, SquareTerminal, Type, Unplug,
} from 'lucide-react'
import { api, type Role } from '../lib/api'
import { CONSOLE_INTENT_MENU } from '../lib/consoleNav'
import { useStore } from '../lib/store'
import { Badge, ProjectMark, Spinner } from '../components/ui'
import { ImpactPreview } from '../components/ActionRunner'
import Terminal, {
  type PtyHello, type TerminalHandle, type TerminalStatus,
} from '../components/Terminal'

/* ------------------------------------------------------------------ 局部接口（不写入 api.ts） */
interface PtyHost {
  id: string
  name: string
  kind?: string
  enabled?: boolean
  online: boolean
  address?: string | null
  ipv4?: string | null
  os?: string | null
  exec?: { transport?: string; reachable_via?: string; detail?: string } | null
}
/** 交互动作按新规范不需要参数；这里只保留「旧清单是否还声明参数」的判断。 */
type PtyParams = Record<string, unknown>
interface PtyAction {
  project_id: string
  project_name: string
  kind: string
  action_id: string
  title: string
  role: string
  risk: string
  requires_confirm?: boolean
  description: string
  /** 影响预览：卸载类动作在开终端之前就把"会删什么 / 保留什么"摊开 */
  impact?: { deletes?: string[]; keeps?: string[] }
  params: PtyParams
}
interface PtySessionCreated {
  session_id: string
  ticket: string
  ws: string
  cols: number
  rows: number
  action: { project_id: string; action_id: string; title: string }
  host: { id: string; name: string }
  where: { supported: boolean; detail: string }
}

type PageStatus = 'idle' | TerminalStatus

const RISK_RANK: Record<string, number> = { low: 0, medium: 1, high: 2, critical: 3 }

const STATUS_TEXT: Record<PageStatus, string> = {
  idle: '未连接',
  connecting: '连接中',
  connected: '已连接',
  closed: '已结束',
}

const STATUS_CLS: Record<PageStatus, string> = {
  idle: 'bg-muted/40',
  connecting: 'bg-amber-400',
  connected: 'bg-emerald-500',
  closed: 'bg-red-500',
}

/* 小控件：顶部工具栏里的「标签 + 下拉」 */
function Picker({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex min-w-0 items-center gap-1.5 text-[11px] text-muted">
      <span className="shrink-0">{label}</span>
      {children}
    </label>
  )
}

const SELECT_CLS =
  'h-7 min-w-0 max-w-full rounded-md border border-line bg-bg px-1.5 text-[12px] text-ink focus-ring'

/* ================================================================== page */
export default function NodeConsole() {
  const { hosts, projects, refreshHosts, role: instanceRole } = useStore()

  /* 入口参数只读取一次：Create / CoreDetail 会带上 host+project+role(+action)。 */
  const [sp, setSp] = useSearchParams()
  const initial = useMemo(() => {
    /* 角色来源优先级：URL（内核工作区点进来时一定带）→ 本实例角色 → server。
       以前缺省写死 server，客户端实例打开 /console 会默认落在服务端菜单上，
       于是"点内核进面板"变成"先让你选服务端还是客户端"。 */
    const fromUrl = sp.get('role')
    const fallback: Role = instanceRole === 'client' ? 'client' : 'server'
    return {
      host: sp.get('host') ?? '',
      project: sp.get('project') ?? '',
      role: (fromUrl === 'client' || fromUrl === 'server' ? fromUrl : fallback) as Role,
      action: sp.get('action') ?? '',
      intent: sp.get('intent') ?? '',
      /** 从内核工作区进来（带 role 或 intent=menu）：本角色已确定，不再提问 */
      rolePinned: fromUrl === 'client' || fromUrl === 'server' || sp.get('intent') === 'menu',
    }
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  const [actions, setActions] = useState<PtyAction[]>([])
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')

  const [hostId, setHostId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [role, setRole] = useState<Role>(initial.role)
  /** 入口已确定角色时锁住选择器（允许手动解锁，但默认不再问） */
  const [rolePinned, setRolePinned] = useState(initial.rolePinned)
  const [actionId, setActionId] = useState('')
  const [confirmed, setConfirmed] = useState(false)

  const [session, setSession] = useState<PtySessionCreated | null>(null)
  const [status, setStatus] = useState<PageStatus>('idle')
  const [pid, setPid] = useState<number | null>(null)
  const [size, setSize] = useState<{ cols: number; rows: number } | null>(null)
  const [exitCode, setExitCode] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [openErr, setOpenErr] = useState('')
  const [isFullscreen, setIsFullscreen] = useState(false)
  /** 局部提示：终端页不用全局 toast，避免浮层盖住终端内容。 */
  const [flash, setFlash] = useState<{ kind: 'ok' | 'err'; msg: string } | null>(null)
  const flashTimer = useRef<number | undefined>(undefined)

  const notify = useCallback((kind: 'ok' | 'err', msg: string) => {
    setFlash({ kind, msg })
    if (flashTimer.current) window.clearTimeout(flashTimer.current)
    flashTimer.current = window.setTimeout(() => setFlash(null), kind === 'err' ? 7000 : 3500)
  }, [])
  useEffect(() => () => {
    if (flashTimer.current) window.clearTimeout(flashTimer.current)
  }, [])

  const terminalRef = useRef<TerminalHandle | null>(null)
  const workspaceRef = useRef<HTMLDivElement | null>(null)

  /* ---------------------------------------------------------------- data */
  const loadActions = useCallback(async () => {
    setLoading(true)
    setLoadErr('')
    try {
      const r = await api.get<{ actions: PtyAction[] }>('/api/pty/actions')
      setActions(r.actions ?? [])
    } catch (e) {
      setLoadErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadActions() }, [loadActions])
  useEffect(() => { void refreshHosts() }, [refreshHosts])

  const usableHosts = useMemo(
    () => (hosts as PtyHost[]).filter((h) => h.enabled !== false && !!h.exec),
    [hosts],
  )
  const kernelProjects = useMemo(
    () => projects.filter((p) => p.kind !== 'service'),
    [projects],
  )

  const host = usableHosts.find((h) => h.id === hostId) ?? null
  const project = kernelProjects.find((p) => p.id === projectId) ?? null

  /* ---------------------------------------------------------------- 选择默认值 */
  useEffect(() => {
    setHostId((cur) => {
      if (cur && usableHosts.some((h) => h.id === cur)) return cur
      if (initial.host && usableHosts.some((h) => h.id === initial.host)) return initial.host
      /* 默认优先在线主机：SSH 主机离线时打开终端会失败。 */
      return (usableHosts.find((h) => h.online) ?? usableHosts[0])?.id ?? ''
    })
  }, [usableHosts, initial.host])

  useEffect(() => {
    setProjectId((cur) => {
      if (cur && kernelProjects.some((p) => p.id === cur)) return cur
      if (initial.project && kernelProjects.some((p) => p.id === initial.project)) return initial.project
      const withMenu = kernelProjects.find((p) => actions.some((a) => a.project_id === p.id))
      return withMenu?.id ?? kernelProjects[0]?.id ?? ''
    })
  }, [kernelProjects, actions, initial.project])

  /* 项目切了但角色不受支持时，自动落到受支持的角色。 */
  useEffect(() => {
    if (!project) return
    const supported = (r: Role) => Boolean(project.roles?.[r]?.supported)
    setRole((cur) => {
      if (supported(cur)) return cur
      if (supported('server')) return 'server'
      if (supported('client')) return 'client'
      return cur
    })
  }, [project])

  const projectActions = useMemo(
    () => actions.filter((a) => a.project_id === projectId && (a.role === role || a.role === 'any')),
    [actions, projectId, role],
  )

  const createAction = useMemo(
    () => projectActions.find((a) => a.action_id === 'node.create')
      ?? projectActions.find((a) => a.action_id === 'node.batch_create')
      ?? null,
    [projectActions],
  )

  useEffect(() => {
    setActionId((cur) => {
      if (cur && projectActions.some((a) => a.action_id === cur)) return cur
      if (initial.action && projectActions.some((a) => a.action_id === initial.action)) {
        return initial.action
      }
      // 从内核工作区点「进入<角色>原生菜单」进来：优先选中该内核自己的面板动作
      if (initial.intent === 'menu') {
        const panelA = projectActions.find((a) => a.action_id.startsWith('panel.open'))
        if (panelA) return panelA.action_id
      }
      if (createAction) return createAction.action_id
      const lowest = [...projectActions].sort(
        (a, b) => (RISK_RANK[a.risk] ?? 9) - (RISK_RANK[b.risk] ?? 9),
      )[0]
      return lowest?.action_id ?? ''
    })
  }, [projectActions, createAction, initial.action, initial.intent])

  const action = useMemo(
    () => actions.find((a) => a.project_id === projectId && a.action_id === actionId) ?? null,
    [actions, projectId, actionId],
  )

  /* 换动作时重置确认状态。交互动作不渲染参数表单：参数由终端里的原项目菜单询问。 */
  useEffect(() => {
    setConfirmed(false)
    setOpenErr('')
  }, [action?.project_id, action?.action_id])   // eslint-disable-line react-hooks/exhaustive-deps

  const needsConfirm = !!action
    && (action.requires_confirm ?? ['high', 'critical'].includes(action.risk))
  const legacyParamCount = Object.keys(action?.params ?? {}).length

  /* ---------------------------------------------------------------- URL / 会话 */
  const writeQuery = useCallback((patch: Record<string, string | null>) => {
    const next = new URLSearchParams(sp)
    for (const [k, v] of Object.entries(patch)) {
      if (v) next.set(k, v)
      else next.delete(k)
    }
    setSp(next, { replace: true })
  }, [sp, setSp])

  const openTerminal = useCallback(async () => {
    if (!host || !action || busy) return
    if (needsConfirm && !confirmed) {
      setOpenErr('这是高风险操作：请先勾选下方确认项。')
      return
    }
    setBusy(true)
    setOpenErr('')
    const oldSid = session?.session_id ?? null
    /* 先卸载旧终端再删会话：旧组件的 WS 回调不会污染新会话状态。 */
    setSession(null)
    setStatus('idle')
    setPid(null)
    setExitCode(null)
    setSize(null)
    try {
      if (oldSid) {
        try { await api.del(`/api/pty/sessions/${oldSid}`) } catch { /* 可能已结束 */ }
      }
      const created = await api.post<PtySessionCreated>('/api/pty/sessions', {
        host_id: host.id,
        project_id: action.project_id,
        action_id: action.action_id,
        params: {},
        cols: 100,
        rows: 30,
        confirm: needsConfirm ? action.action_id : undefined,
      })
      setSession(created)
      setStatus('connecting')
      /* 保留 confirmed：断线后「重新连接」会复用同一次确认。换动作时才重置。
         也**保留 intent=menu**：刷新页面/分享这个 URL 仍然落在直达模式，
         否则一刷新就退回"先选主机 / 项目 / 角色"的旧界面 —— 正是用户抱怨的那个。 */
      writeQuery({
        host: host.id, project: action.project_id, role, action: action.action_id,
        intent: direct ? CONSOLE_INTENT_MENU : null,
      })
      notify('ok', '终端已启动')
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setOpenErr(msg)
      notify('err', msg)
    } finally {
      setBusy(false)
    }
  }, [host, action, busy, needsConfirm, confirmed, session, role, writeQuery, notify])

  const endCurrent = useCallback(async () => {
    if (!session) return
    if (!window.confirm('结束服务端 PTY 会话？终端里正在运行的原项目菜单会被中断。')) return
    try {
      await api.del(`/api/pty/sessions/${session.session_id}`)
      notify('ok', '已请求结束会话')
    } catch (e) {
      notify('err', e instanceof Error ? e.message : String(e))
    }
  }, [session, notify])

  const disconnect = useCallback(() => {
    terminalRef.current?.disconnect()
    notify('ok', '已断开网页终端；服务端 PTY 可能仍在运行')
  }, [notify])

  const copyTerminal = useCallback(async () => {
    const r = await terminalRef.current?.copy()
    if (!r || !r.ok) {
      notify('err', r?.chars ? '浏览器拒绝了剪贴板访问' : '终端里还没有可复制的内容')
      return
    }
    notify('ok', `已复制 ${r.chars} 个字符`)
  }, [notify])

  const clearTerminal = useCallback(() => {
    terminalRef.current?.clear()
  }, [])

  const toggleFullscreen = useCallback(async () => {
    const was = !!document.fullscreenElement
    const ok = await terminalRef.current?.fullscreen()
    const now = !!document.fullscreenElement
    setIsFullscreen(now)
    if (!ok && !was && !now) notify('err', '浏览器拒绝进入全屏')
  }, [notify])

  useEffect(() => {
    const h = () => setIsFullscreen(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', h)
    return () => document.removeEventListener('fullscreenchange', h)
  }, [])

  /* 页面卸载时收尾：终端已经没法再交互，留着只会占服务端会话名额。 */
  const liveSidRef = useRef<string | null>(null)
  useEffect(() => { liveSidRef.current = session?.session_id ?? null }, [session])
  useEffect(() => () => {
    const sid = liveSidRef.current
    if (sid) void api.del(`/api/pty/sessions/${sid}`).catch(() => {})
  }, [])

  const onHello = (h: PtyHello) => setPid(h.pid)
  const onExit = (code: number) => {
    setExitCode(code)
    setStatus('closed')
  }

  /* 从内核工作区点「进入<角色>原生菜单」/「执行某条原生菜单」：自动拉起，省掉两步点击。
   * 两种入口都自动附着：
   *   * 只给了内核 + 角色（intent=menu 无 action）→ 附着本角色的 `panel.open*`；
   *   * 带 action（点了某个 pty 动作，例如安装 / 卸载 / 某个菜单）→ 直接附着它，
   *     否则页面会一直显示"正在附着…"却什么都不发生。
   * 高风险动作仍然过 `needsConfirm`：`openTerminal()` 会先拒一次并显示确认项，
   * 用户勾选后再点「打开终端」才真的跑（自动附着不绕过任何确认）。 */
  const menuIntentRef = useRef(false)
  useEffect(() => {
    if (initial.intent !== 'menu' || menuIntentRef.current) return
    if (!host || !action || busy || session) return
    const explicit = !!initial.action && action.action_id === initial.action
    if (!action.action_id.startsWith('panel.open') && !explicit) return
    menuIntentRef.current = true
    void openTerminal()
  }, [initial.intent, initial.action, host, action, busy, session, openTerminal])

  /* ---------------------------------------------------------------- 直达模式
   * 用户反馈："你就直接给我我的那个 SSH 终端面板就好了。你给了一大堆，功能还是进终端里面，
   * 我自己选。"  所以从内核工作区（intent=menu）进来时：项目/角色由入口确定，**不再让人选**，
   * 直接附着到该内核该角色的面板动作（manifest 的 panel.open*，argv 全部来自清单）；
   * 一堆可选动作收进「其它动作」，默认收起，不挡终端。
   * 直接在 /console 打开（没有 intent）时，保持原来的选择器行为不变。 */
  const direct = initial.intent === 'menu' && !!initial.project
  const panelAction = useMemo(
    () => projectActions.find((a) => a.action_id.startsWith('panel.open')) ?? null,
    [projectActions])
  /** 直达成立：入口给了内核 + 本角色确实登记了 panel.open* */
  const directReady = direct && !!panelAction
  const [moreActions, setMoreActions] = useState(false)

  /* 终端字号：终端的基础能力，默认 13px，记在 localStorage 里，下次进来还是这个大小。 */
  const FONT_KEY = 'pcc.terminal.fontSize'
  const [fontSize, setFontSize] = useState<number>(() => {
    const raw = Number(window.localStorage.getItem(FONT_KEY))
    return Number.isFinite(raw) && raw >= 10 && raw <= 24 ? raw : 13
  })
  useEffect(() => {
    try { window.localStorage.setItem(FONT_KEY, String(fontSize)) } catch { /* 隐私模式 */ }
  }, [fontSize])

  /* 字号控件：直达模式把它收进「更多」，普通模式放在工具栏右侧。 */
  const fontCtl = (
    <span className="flex items-center gap-1 rounded-md border border-line bg-elevated px-1.5 py-0.5"
      title="终端字体大小（只影响本机显示，不影响会话）">
      <Type size={11} className="text-muted" />
      <button type="button" className="px-0.5 text-[12px] leading-none text-muted hover:text-ink"
        onClick={() => setFontSize((v) => Math.max(10, v - 1))} aria-label="减小字号">−</button>
      <span className="min-w-[1.5rem] text-center font-mono text-[10.5px]">{fontSize}</span>
      <button type="button" className="px-0.5 text-[12px] leading-none text-muted hover:text-ink"
        onClick={() => setFontSize((v) => Math.min(24, v + 1))} aria-label="增大字号">+</button>
    </span>
  )

  const createIntent = initial.intent === 'create'
  const showCreateReady = createIntent && !!createAction && actionId === createAction.action_id
  const statusForUi: PageStatus = session ? status : 'idle'
  /* 本地断开时服务端 PTY 可能还在跑，不要显示「已结束」。 */
  const statusLabel = statusForUi === 'closed'
    ? (exitCode !== null ? '已结束' : '已断开')
    : STATUS_TEXT[statusForUi]

  /* ---------------------------------------------------------------- render */
  if (loading) {
    return (
      <div className="flex h-full items-center justify-center gap-3 text-sm text-muted">
        <Spinner /> 正在读取交互菜单…
      </div>
    )
  }

  if (loadErr) {
    return (
      <div className="flex h-full items-center justify-center p-4">
        <div className="w-full max-w-lg rounded-xl border border-line bg-surface p-4">
          <div className="mb-2 text-sm font-semibold">无法加载交互终端</div>
          <div className="mb-3 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12px] leading-relaxed text-red-300">
            {loadErr}
          </div>
          <button className="btn-outline btn-sm" onClick={() => void loadActions()}>
            <RefreshCw size={13} /> 重试
          </button>
        </div>
      </div>
    )
  }

  return (
    <div
      ref={workspaceRef}
      data-terminal-workspace
      data-testid="terminal-workspace"
      className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-bg"
    >
      {/* ============================================================ 顶部工具栏 */}
      <div data-testid="terminal-topbar" className="shrink-0 border-b border-line bg-surface">
        {/* 直达模式（从内核工作区带 intent=menu 进来）：
            页头只留「哪个内核 · 哪个角色 · 哪个菜单 + 连接状态」，
            主机/项目/角色/菜单选择器、字体大小、执行器详情、说明文字全部收进「更多」。
            用户原话："我只要点一下这个内核，它就应该进入它对应的我的那个终端面板……
            你要更简洁更好看一点。" */}
        {directReady ? (
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-2 px-3 py-2">
            <Link to={`/cores/${initial.project}`} className="btn-ghost btn-sm -ml-1"
              title="回到该内核工作区（换菜单 / 看状态 / 进出站与分流）">
              <ChevronLeft size={14} /> 工作区
            </Link>
            <span className="hidden h-4 w-px shrink-0 bg-line sm:block" />
            <ProjectMark projectId={initial.project} name={project?.name ?? initial.project} size="sm" />
            <span className="truncate text-[13px] font-semibold">
              {project?.name ?? initial.project}
            </span>
            <Badge tone="accent">{role === 'server' ? '服务端' : '客户端'}</Badge>
            <span className="min-w-0 max-w-[16rem] truncate text-[11px] text-muted"
              title={action?.description ?? ''}>
              {action?.title ?? '本角色原生面板'}
            </span>

            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              <span className={clsx('h-1.5 w-1.5 shrink-0 rounded-full', STATUS_CLS[statusForUi],
                statusForUi === 'connecting' && 'live-dot')} />
              <span className="text-[11px] text-muted">{statusLabel}</span>
              {session ? (
                <button type="button" className="btn-outline btn-sm"
                  onClick={() => void openTerminal()} disabled={busy || !action}
                  title="结束当前会话并创建一条全新的 PTY 会话">
                  {busy ? <Spinner className="h-3 w-3" /> : <RotateCcw size={12} />} 重开
                </button>
              ) : (
                <button type="button" className="btn-primary btn-sm"
                  onClick={() => void openTerminal()}
                  disabled={busy || !host || !action || (needsConfirm && !confirmed)}>
                  {busy ? <Spinner className="h-3 w-3" /> : <Play size={12} />} 打开终端
                </button>
              )}
              <button type="button" className="btn-ghost btn-sm"
                onClick={() => setMoreActions((v) => !v)} aria-expanded={moreActions}
                title="其它动作 / 显示设置（默认收起，不挡终端）">
                {moreActions ? <ChevronDown size={12} /> : <ChevronRight size={12} />} 更多
              </button>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2">
            <div className="flex shrink-0 items-center gap-1.5">
              <SquareTerminal size={14} className="text-accent" />
              <span className="text-[12.5px] font-semibold">交互终端</span>
              <span className="hidden text-[10.5px] text-muted/80 sm:inline">
                原项目菜单 · 独立工作区
              </span>
            </div>

            <span className="hidden h-4 w-px shrink-0 bg-line md:block" />

            <Picker label="主机">
              <select
                className={clsx(SELECT_CLS, 'max-w-[11rem]')}
                value={hostId}
                onChange={(e) => { setHostId(e.target.value); writeQuery({ host: e.target.value }) }}
                title={host?.exec?.detail ?? '请选择执行器'}
                disabled={usableHosts.length === 0}
              >
                {usableHosts.length === 0 && <option value="">没有可用主机</option>}
                {usableHosts.map((h) => (
                  <option key={h.id} value={h.id}>
                    {h.name}
                    {h.exec?.transport === 'ssh' ? ' · SSH' : ' · 本机'}
                    {h.online ? '' : '（离线）'}
                  </option>
                ))}
              </select>
            </Picker>

            <Picker label="项目">
              <select
                className={clsx(SELECT_CLS, 'max-w-[9rem]')}
                value={projectId}
                onChange={(e) => {
                  setProjectId(e.target.value)
                  setRole((r) => (Boolean(projects.find((p) => p.id === e.target.value)?.roles?.[r]?.supported) ? r : 'server'))
                  writeQuery({ project: e.target.value, role: null, action: null })
                }}
                disabled={kernelProjects.length === 0}
              >
                {kernelProjects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </Picker>

            {rolePinned ? (
              /* 从内核工作区 / 角色入口进来：本机角色已经确定，不再问"服务端还是客户端"。
                 真要切角色仍然可以点「切换」，但默认不打扰。 */
              <Picker label="角色">
                <span
                  className="flex h-7 items-center gap-1.5 rounded-md border border-line bg-elevated px-2 text-[12px]"
                  title="PCC 已按角色部署：这个入口直达本角色菜单"
                >
                  <Lock size={11} className="text-muted" />
                  {role === 'server' ? '服务端' : '客户端'}
                  <button
                    type="button"
                    className="text-[10.5px] text-muted underline-offset-2 hover:text-ink hover:underline"
                    onClick={() => { setRolePinned(false); setMoreActions(true) }}
                  >
                    切换
                  </button>
                </span>
              </Picker>
            ) : (
              <Picker label="角色">
                <select
                  className={clsx(SELECT_CLS, 'w-[4.8rem]')}
                  value={role}
                  onChange={(e) => {
                    setRole(e.target.value as Role)
                    writeQuery({ role: e.target.value, action: null })
                  }}
                >
                  <option value="server" disabled={!project?.roles?.server?.supported}>服务端</option>
                  <option value="client" disabled={!project?.roles?.client?.supported}>客户端</option>
                </select>
              </Picker>
            )}

            <Picker label="菜单">
              <select
                className={clsx(SELECT_CLS, 'max-w-[13rem]')}
                value={actionId}
                onChange={(e) => { setActionId(e.target.value); writeQuery({ action: e.target.value }) }}
                disabled={projectActions.length === 0}
                title={action?.description ?? ''}
              >
                {projectActions.length === 0 && <option value="">没有可用的交互动作</option>}
                {projectActions.map((a) => (
                  <option key={`${a.project_id}/${a.action_id}`} value={a.action_id}>
                    {a.title}
                  </option>
                ))}
              </select>
            </Picker>

            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              {host && (
                <span
                  className="hidden max-w-[13rem] truncate text-[10.5px] text-muted xl:inline"
                  title={host.exec?.detail || (host.online ? '执行器可用' : '执行器不可达')}
                >
                  {host.exec?.transport === 'ssh' ? 'SSH 执行器' : '本机执行器'}
                  {host.online ? '' : ' · 离线'}
                </span>
              )}
              {fontCtl}
              <span className={clsx('h-1.5 w-1.5 shrink-0 rounded-full', STATUS_CLS[statusForUi],
                statusForUi === 'connecting' && 'live-dot')} />
              <span className="text-[11px] text-muted">{statusLabel}</span>
              {session && (
                <button
                  type="button"
                  className="btn-outline btn-sm"
                  onClick={() => void openTerminal()}
                  disabled={busy || !action}
                  title="结束当前会话并创建一条全新的 PTY 会话"
                >
                  {busy ? <Spinner className="h-3 w-3" /> : <RotateCcw size={12} />} 重开
                </button>
              )}
              {!session && (
                <button
                  type="button"
                  className="btn-primary btn-sm"
                  onClick={() => void openTerminal()}
                  disabled={busy || !host || !action || (needsConfirm && !confirmed)}
                >
                  {busy ? <Spinner className="h-3 w-3" /> : <Play size={12} />} 打开终端
                </button>
              )}
            </div>
          </div>
        )}

        {/* 直达模式的「更多」：其它动作（同一条白名单 pty 通道）+ 显示设置 + 执行器详情。
            默认收起，不挡终端；不渲染成实时的"选择器墙"。 */}
        {directReady && moreActions && (
          <div className="border-t border-line/70 bg-bg/40 px-3 py-2">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <Picker label="主机">
                <select
                  className={clsx(SELECT_CLS, 'max-w-[11rem]')}
                  value={hostId}
                  onChange={(e) => { setHostId(e.target.value); writeQuery({ host: e.target.value }) }}
                  disabled={usableHosts.length === 0}
                >
                  {usableHosts.length === 0 && <option value="">没有可用主机</option>}
                  {usableHosts.map((h) => (
                    <option key={h.id} value={h.id}>{h.name}{h.online ? '' : '（离线）'}</option>
                  ))}
                </select>
              </Picker>
              <Picker label="项目">
                <select
                  className={clsx(SELECT_CLS, 'max-w-[9rem]')}
                  value={projectId}
                  onChange={(e) => {
                    setProjectId(e.target.value)
                    setRole((r) => (Boolean(projects.find((p) => p.id === e.target.value)?.roles?.[r]?.supported) ? r : 'server'))
                    writeQuery({ project: e.target.value, role: null, action: null })
                  }}
                  disabled={kernelProjects.length === 0}
                >
                  {kernelProjects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
              </Picker>
              <Picker label="角色">
                <select
                  className={clsx(SELECT_CLS, 'w-[4.8rem]')}
                  value={role}
                  onChange={(e) => {
                    setRole(e.target.value as Role)
                    writeQuery({ role: e.target.value, action: null })
                  }}
                >
                  <option value="server" disabled={!project?.roles?.server?.supported}>服务端</option>
                  <option value="client" disabled={!project?.roles?.client?.supported}>客户端</option>
                </select>
              </Picker>
              <Picker label="菜单">
                <select
                  className={clsx(SELECT_CLS, 'max-w-[15rem]')}
                  value={actionId}
                  onChange={(e) => { setActionId(e.target.value); writeQuery({ action: e.target.value }) }}
                  disabled={projectActions.length === 0}
                  title={action?.description ?? ''}
                >
                  {projectActions.length === 0 && <option value="">没有可用的交互动作</option>}
                  {projectActions.map((a) => (
                    <option key={`${a.project_id}/${a.action_id}`} value={a.action_id}>
                      {a.title}
                    </option>
                  ))}
                </select>
              </Picker>
              {host && (
                <span className="max-w-[16rem] truncate text-[10.5px] text-muted"
                  title={host.exec?.detail || (host.online ? '执行器可用' : '执行器不可达')}>
                  {host.exec?.transport === 'ssh' ? 'SSH 执行器' : '本机执行器'}
                  {host.online ? '' : ' · 离线'}
                </span>
              )}
              {fontCtl}
              <span className="text-[10.5px] text-faint">换成别的菜单后点「重开」生效</span>
            </div>
          </div>
        )}


        {flash && (
          <div
            aria-live="polite"
            className={clsx(
              'flex items-start gap-2 border-t px-3 py-1.5 text-[11.5px] leading-relaxed',
              flash.kind === 'ok'
                ? 'border-emerald-500/20 bg-emerald-500/8 text-emerald-300'
                : 'border-red-500/25 bg-red-500/10 text-red-300',
            )}
          >
            <span className="mt-px shrink-0">{flash.kind === 'ok' ? '✓' : '✕'}</span>
            <span className="min-w-0 break-words">{flash.msg}</span>
            <button
              type="button"
              className="ml-auto shrink-0 text-[11px] opacity-70 hover:opacity-100"
              onClick={() => setFlash(null)}
              aria-label="关闭提示"
            >
              ✕
            </button>
          </div>
        )}

        {/* 交互动作不渲染参数表单：参数由终端里的原项目菜单询问。 */}
        {!session && (needsConfirm || legacyParamCount > 0 || openErr) && (
          <div className="border-t border-line/70 bg-bg/40 px-3 py-2">
            {legacyParamCount > 0 && (
              <div className="mb-2 flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-[11px] leading-relaxed text-amber-300">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                <span className="min-w-0">
                  该交互动作在清单里仍声明了 {legacyParamCount} 个参数。按新规范网页终端不渲染参数表单，
                  交互问题请在终端里回答；如果服务端仍要求参数，请更新项目清单。
                </span>
              </div>
            )}
            {needsConfirm && action && (
              <div className="mb-2">
                <ImpactPreview
                  action={{
                    id: action.action_id, project_id: action.project_id,
                    role: action.role === 'client' ? 'client' : 'server',
                    title: action.title, description: '', risk: 'critical',
                    group: 'lifecycle', scope: 'core', requires_backup: false,
                    requires_confirm: true, confidence: 'verified', timeout: 900,
                    params: {}, impact: action.impact,
                  }}
                />
              </div>
            )}
            {needsConfirm && action && (
              <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/8 px-2.5 py-1.5">
                <input
                  type="checkbox"
                  className="mt-0.5 h-3.5 w-3.5 accent-red-500"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />
                <span className="text-[11px] leading-relaxed">
                  我确认这是 <b>{action.risk === 'critical' ? '极高风险' : '高风险'}</b> 操作，
                  且已核对目标主机、项目与角色。
                </span>
              </label>
            )}
            {openErr && (
              <div className="mt-2 flex items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/10 px-2.5 py-1.5 text-[11.5px] leading-relaxed text-red-300">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                <span className="min-w-0 break-words">{openErr}</span>
              </div>
            )}
          </div>
        )}
      </div>

      {/* ============================================================ 终端区域 */}
      <div data-testid="terminal-area" className="min-h-0 flex-1 overflow-hidden bg-[#0a0c12]">
        {session ? (
          <Terminal
            key={session.session_id}
            ref={terminalRef}
            wsUrl={session.ws}
            onHello={onHello}
            onExit={onExit}
            onStatusChange={setStatus}
            onResize={(cols, rows) => setSize({ cols, rows })}
            onError={(msg) => notify('err', msg)}
            onReconnect={() => void openTerminal()}
            reconnectBusy={busy}
            fullscreenTarget={workspaceRef}
            fontSize={fontSize}
          />
        ) : (
          <div className="flex h-full min-h-0 flex-col items-center justify-center gap-3 px-6 py-6 text-center">
            <div className="rounded-full bg-elevated p-3 text-muted">
              <SquareTerminal size={22} />
            </div>
            <div className="text-sm font-medium">
              {directReady
                ? (openErr ? '终端没有打开（原因见下）'
                  : !host ? '这台主机上还没有可用的执行器'
                    : !action ? '这个内核在这个角色下还没有登记面板菜单'
                      : '正在附着到本角色面板…')
                : host && action ? '还没有打开终端' : '先选择主机、项目与角色'}
            </div>
            {/* 直达模式：**只留一行**。原来这里有一大段"点击打开终端后会发生什么"，
                直达进来的人不需要读（他已经在正确的面板上了）。 */}
            {directReady ? (
              <div className="max-w-md text-[11.5px] leading-relaxed text-muted">
                {openErr ? '具体原因和需要勾选的确认项就在下面。'
                  : '入口已经定位到该内核该角色的面板；主机 / 项目 / 角色都收进了右上角「更多」。'}
              </div>
            ) : (
              <p className="max-w-xl text-xs leading-relaxed text-muted">
                {host && action
                  ? `点击「打开终端」后，会在 ${host.name} 上运行 ${project?.name ?? action.project_name} 的原项目菜单（${action.title}）。创建、填参数、确认等交互全部在终端里完成，控制中心不会代替你回答。`
                  : usableHosts.length === 0
                    ? '没有已配置执行方式的主机。请先到「主机管理」添加本机或 SSH 执行器。'
                    : projectActions.length === 0
                      ? '该项目/角色在清单里还没有登记网页交互菜单。'
                      : '在顶部确认主机与项目，再选择要运行的菜单（本机角色已经确定）。'}
              </p>
            )}

            {host && !host.online && (
              <div className="max-w-xl rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-left text-[11.5px] leading-relaxed text-amber-300">
                <div className="mb-1 flex items-center gap-1.5 font-medium">
                  <AlertTriangle size={12} /> 主机当前标记为不可达
                </div>
                {host.exec?.transport === 'ssh'
                  ? 'SSH 主机需要最近一次成功扫描才算可达；请先在「主机管理」里扫描一次，或打开终端时由服务端再次校验。'
                  : '本机执行器通常恒定可达；如果这里显示离线，请检查控制中心的服务状态。'}
              </div>
            )}

            {usableHosts.length === 0 && (
              <Link className="btn-outline btn-sm" to="/hosts">去配置主机</Link>
            )}

            {createIntent && project && !createAction && (
              <div className="max-w-xl rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-left text-[11.5px] leading-relaxed text-amber-300">
                <div className="mb-1 flex items-center gap-1.5 font-medium">
                  <AlertTriangle size={12} /> 该项目没有登记交互式创建入口
                </div>
                网页终端只能运行清单里登记过的 pty 菜单。当前 {project.name} 的
                <span className="font-mono"> node.create </span>
                是非交互动作，因此这里只能打开其它已登记的菜单；要让「创建节点」也走终端，
                需要在项目清单里补一条 pty 类型的 node.create。
              </div>
            )}

            {showCreateReady && createAction && (
              <div className="max-w-xl rounded-lg border border-emerald-500/25 bg-emerald-500/8 px-3 py-2 text-[11.5px] leading-relaxed text-emerald-300">
                已定位到「{createAction.title}」菜单：打开终端后会直接运行原项目脚本。
              </div>
            )}
          </div>
        )}
      </div>

      {/* ============================================================ 底部操作栏 */}
      <div data-testid="terminal-bottombar" className="shrink-0 border-t border-line bg-surface">
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
          <button
            type="button"
            className="btn-outline btn-sm"
            onClick={disconnect}
            disabled={!session || statusForUi === 'closed'}
            title="只断开网页与 PTY 的连接，服务端进程可能仍在运行"
          >
            <Unplug size={12} /> 断开会话
          </button>
          <button
            type="button"
            className="btn-outline btn-sm text-red-300 hover:bg-red-500/10"
            onClick={() => void endCurrent()}
            disabled={!session}
            title="结束服务端 PTY 会话（中断终端里正在运行的原项目菜单）"
          >
            <Square size={12} /> 结束操作
          </button>
          <span className="mx-0.5 hidden h-4 w-px bg-line sm:block" />
          <button
            type="button"
            className="btn-outline btn-sm"
            onClick={() => void copyTerminal()}
            disabled={!session}
          >
            <Copy size={12} /> 复制终端内容
          </button>
          <button
            type="button"
            className="btn-outline btn-sm"
            onClick={clearTerminal}
            disabled={!session}
          >
            <Eraser size={12} /> 清屏
          </button>
          <button
            type="button"
            className="btn-outline btn-sm"
            onClick={() => void toggleFullscreen()}
            disabled={!session}
            title="全屏终端工作区（工具栏与操作栏保留）"
          >
            {isFullscreen ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
            {isFullscreen ? '退出全屏' : '全屏'}
          </button>

          <div className="ml-auto flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-muted">
            {/* 直达模式的状态在页头已经有一份了，这里不重复（少一行字就少一分噪音） */}
            {!directReady && (
              <span className="flex items-center gap-1.5">
                <span className={clsx('h-1.5 w-1.5 rounded-full', STATUS_CLS[statusForUi])} />
                {statusLabel}
              </span>
            )}
            {session && <span className="font-mono">pid {pid ?? '—'}</span>}
            {size && <span className="font-mono">{size.cols}×{size.rows}</span>}
            {exitCode !== null && (
              <span className={clsx('font-mono', exitCode === 0 ? 'text-emerald-400' : 'text-red-400')}>
                退出码 {exitCode}
              </span>
            )}
            {session && (
              <span className="hidden max-w-[16rem] truncate sm:inline" title={session.where.detail}>
                {session.host.name} · {session.where.detail}
              </span>
            )}
            {session && !session.where.supported && (
              <Badge tone="warn"><ShieldAlert size={10} /> 执行方式受限</Badge>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
