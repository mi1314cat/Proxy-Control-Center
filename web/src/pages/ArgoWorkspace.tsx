import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, AlertTriangle, ArrowLeftRight, ChevronLeft, CircleSlash, ExternalLink, Globe2,
  Link2, ListTree, Package, Play, Plus, RefreshCw, RotateCw, ScrollText, ShieldCheck,
  Square, Stethoscope, Trash2, Waypoints, Zap, Share2, FileCode2,
} from 'lucide-react'
import {
  api, ApiError, fmtDuration, type ActionDef, type ArgoDomainMemory, type ArgoLoginStatus,
  type ArgoNamedResult, type Host, type NodeClientConfig as NodeClientConfigData,
  type ProjectDef,
} from '../lib/api'
import { autoTunnelName } from '../lib/actionParams'
import { useStore } from '../lib/store'
import RouteNotice from './RouteNotice'
import {
  Badge, BlankState, Card, CardHeader, CopyButton, EmptyState, KV, LoadingState, Modal,
  PageHeader, ProjectMark, Spinner, useToast,
} from '../components/ui'
import { ActionRunner, TaskDrawer } from '../components/ActionRunner'
import { ArgoLoginCard, argoLoginBadge, isArgoLoggedIn } from '../components/ArgoLoginCard'
import { NodeClientConfig } from '../components/NodeClientConfig'
import { NodeShareDialog } from '../components/NodeShareDialog'

/* ====================================================================== 数据形状
 * 全部来自 `/api/argo/overview`（= argo `kctl tunnels list / links list / journal /
 * version / capabilities` 的转述）。前端**不推导**隧道状态：`state` 与 `stale`
 * 是 argo 的原值，这里只负责翻成一句人话。
 */

interface ArgoInstall {
  available: boolean
  installed: boolean
  kctl: string
  version: string | null
  schema?: number | null
  supervisor: string | null
  cloudflared: { installed: boolean; version: string | null; path: string | null }
  unit: string
  unit_state: string | null
  unit_state_source?: string
  health_timer?: { unit: string; state: string | null; enabled: boolean | null }
  reason: string
}

interface ArgoOrigin { port: number; proto: string; host: string; url?: string }

interface ArgoTunnel {
  name: string
  mode: string | null
  domain: string | null
  state: string
  running?: boolean
  unit?: string
  uptime_s: number
  reconnects: number
  stale: boolean
  origin: ArgoOrigin
  hosts?: string[]
  routes: number
}

interface ArgoLink {
  kind: string
  ref: string
  tunnel: string
  host: string
  path: string
  origin_port: number
  origin?: { proto?: string; host?: string; url?: string }
  service?: string | null
  static_dir?: string | null
  synced_domain?: string | null
  domain?: string | null
  updated_at?: string | null
}

interface ArgoEvent {
  ts?: string
  event?: string
  code?: string
  message?: string
  from?: string
  to?: string
}

interface BlockMeta { available: boolean; reason: string; count?: number; [k: string]: unknown }

interface ArgoOverview {
  ok: boolean
  installed: boolean
  kctl: string
  install: ArgoInstall
  tunnels: ArgoTunnel[]
  tunnels_meta: BlockMeta
  links: ArgoLink[]
  links_meta: BlockMeta
  journal: ArgoEvent[]
  journal_meta: BlockMeta
  capabilities: BlockMeta & {
    commands?: Record<string, { supported?: boolean; reason?: string }>
    notes?: string[]
  }
  /** 登录状态（overview 里是 capabilities 归一化，url 恒 null；url 只在 GET /login 出现） */
  login?: ArgoLoginStatus
  /** 根域名/上次 hostname 的预填记忆；不是 argo 的域名真值 */
  domain_memory?: ArgoDomainMemory
  origin_check?: {
    origin_port: number | null
    listening: boolean
    landing_running: boolean
    landing_port: number | null
    mismatch: boolean
    note: string
  }
  cached?: boolean
  cache_age?: number
}

interface ArgoRouteRow {
  host: string
  path: string
  origin_port: number
  origin_proto: string
  origin_host: string
  service: string
  static?: boolean
  static_dir?: string | null
  updated_at?: string | null
}

interface ArgoRoutesResp {
  available: boolean
  reason: string
  tunnel: string
  count: number
  routes: ArgoRouteRow[]
  ingress_managed?: string | null
}

interface ArgoHealthRow {
  name: string
  running?: boolean
  domain?: string | null
  domain_changed?: boolean
  restarted?: boolean
  actions?: string
}

interface ArgoHealthResp {
  available: boolean
  reason: string
  count: number
  tunnels: ArgoHealthRow[]
}

/* ====================================================================== 公网入口清单
 * 全部来自 `/api/argo/entry-options`：哪个内核 / 协议 / 传输能挂，以及选中传输之后
 * **提交什么参数**（`options[].params` 原样进 `POST /api/nodes/create`）。
 * 前端**不硬编码**任何协议/传输数组 —— 挂不上 CDN 的组合后端根本不会给。
 */
interface ArgoEntryOption {
  label: string
  transport: string
  security: string
  enc: boolean
  fallback: boolean
  params: Record<string, unknown>
}

interface ArgoEntryProtocol {
  id: string
  label: string
  transports: string[]
  enc: boolean
  fallback: boolean
  options: ArgoEntryOption[]
  port: boolean
  domain: boolean
  tier: string
}

interface ArgoEntryKernel {
  id: string
  label: string
  protocols: ArgoEntryProtocol[]
}

interface ArgoEntryTunnel {
  name: string
  mode: string | null
  domain: string | null
  running: boolean
  routes: number
}

interface ArgoEntryOptions {
  ok: boolean
  data: {
    kernel: ArgoEntryKernel[]
    tunnels: ArgoEntryTunnel[]
    landing: { running: boolean; port: number | null; reason?: string }
    notes: string[]
  }
}

interface ArgoEntryReceipt {
  ok: boolean
  node?: string | null
  port?: number | null
  transport?: string | null
  security?: string | null
  /** 挂载回执：失败也带 `reason`（argo 的原文，原样展示，不改写成"失败"） */
  argo?: { ok: boolean; host: string; reason?: string } | null
  /** 入口建好后这个入口自己的客户端配置；挂载失败也照常有，读不到时 ok:false */
  client?: NodeClientConfigData
}

/* ====================================================================== 人话
 * 旧面板的口味（§5.1#5）：状态用人话，不把 `inactive` / `stale=true` 甩给用户。 */
const UNIT_STATE_LABEL: Record<string, string> = {
  active: '运行中', inactive: '已停止', failed: '失败', activating: '启动中',
  'n/a': '未知（这台机器读不到 systemd）',
  deactivating: '停止中', reloading: '重载中', unknown: '未知',
}

function unitStateLabel(state: string | null | undefined): string {
  const s = String(state ?? '').toLowerCase()
  if (!s) return '未知'
  return UNIT_STATE_LABEL[s] ?? state ?? '未知'
}

function unitStateTone(state: string | null | undefined): 'ok' | 'warn' | 'bad' | 'neutral' {
  const s = String(state ?? '').toLowerCase()
  if (s === 'active') return 'ok'
  if (s === 'failed') return 'bad'
  if (s === 'inactive' || s === 'deactivating') return 'warn'
  return 'neutral'
}

/** 隧道状态：argo 的 `state` 只有 running/stopped；`stale` 是"域名可能过期"的
 *  中性说明（不是错误）。 */
function tunnelStateLabel(t: ArgoTunnel): { label: string; tone: 'ok' | 'warn' | 'neutral' } {
  if (String(t.state) === 'running') return { label: '运行中', tone: 'ok' }
  if (String(t.state) === 'stopped') return { label: '已停止', tone: 'warn' }
  return { label: t.state || '未知', tone: 'neutral' }
}

function modeLabel(mode: string | null | undefined): string {
  if (mode === 'named') return 'named · 固定域名'
  if (mode === 'quick') return 'quick · 临时域名'
  return mode || '模式未知'
}

function linkKindLabel(kind: string): string {
  if (kind === 'local-service') return '本机服务'
  if (kind === 'kernel-node') return '内核对象'
  return kind || '—'
}

/** 端口只做轻校验（是否必填、1-65535）；能不能用最终由 argo 自己判。 */
function parsePort(raw: string): number | null {
  const text = raw.trim()
  if (!/^\d+$/.test(text)) return null
  const num = Number(text)
  if (!Number.isInteger(num) || num < 1 || num > 65535) return null
  return num
}

function apiErrorText(e: unknown): string {
  if (e instanceof ApiError) {
    const detail = (e.detail ?? {}) as { reason?: unknown; overwrite_dns_hint?: unknown }
    const reason = typeof detail.reason === 'string' ? detail.reason.trim() : ''
    const hint = typeof detail.overwrite_dns_hint === 'string' ? detail.overwrite_dns_hint.trim() : ''
    const parts = [e.message]
    if (reason && reason !== e.message) parts.push(`原因：${reason}`)
    if (hint) parts.push(hint)
    return parts.join('；')
  }
  return e instanceof Error ? e.message : String(e)
}

function scrollToLoginCard() {
  if (typeof document === 'undefined') return
  document.getElementById('argo-login')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

/** 页面上的动作名：**不让内核模板那套词进 Argo 页面**（P3：那个点了会报
 *  "清单未登记" 的按钮就是内核模板的残留）。清单里动作的 `title` 仍按 argo 语义写，
 *  页面按 id 换成这里的口径 —— Argo 没有"往内核里加东西"这件事。 */
const ACTION_LABELS: Record<string, string> = {
  'argo.install': '安装 / 更新',
  'argo.uninstall': '卸载 Argo',
  'tunnel.start': '启动',
  'tunnel.stop': '停止',
  'tunnel.restart': '重启',
  'tunnel.sync': '同步域名',
  'tunnel.rollback': '回滚域名',
  'tunnel.domain': '查当前域名',
  'tunnel.status': '查状态',
  'tunnel.journal': '日志',
  'route.add': '新增路由',
  'route.remove': '删除路由',
  'tunnel.attach.node': '把服务挂到隧道',
  'tunnel.attach.service': '挂载本机服务',
  'tunnel.route.static': '绑定根路径到 Landing',
  'panel.open': '打开原生面板',
}

function actionLabel(a: ActionDef): string {
  return ACTION_LABELS[a.id] ?? a.title
}

/* ====================================================================== 页面 */
export default function ArgoWorkspace() {
  const { role } = useStore()
  if (role === 'client') {
    return (
      <RouteNotice title="隧道（Argo）仅服务端可用"
        message="当前是客户端实例，没有公网入口/隧道职责。客户端请到「订阅管理」或「客户端状态」查看本机连接。"
        links={[{ to: '/cores', label: '回内核管理' }, { to: '/clients', label: '客户端状态' }]} />
    )
  }
  return <ArgoWorkspaceView />
}

function ArgoWorkspaceView() {
  const { hosts } = useStore()
  const { push } = useToast()
  const [ov, setOv] = useState<ArgoOverview | null>(null)
  const [project, setProject] = useState<ProjectDef | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [taskId, setTaskId] = useState<string | null>(null)
  /** 打开哪个动作（卡片上的按钮 = 这条动作 + 把隧道名预填进去） */
  const [runner, setRunner] = useState<{ action: ActionDef | null; values: Record<string, unknown> }>(
    { action: null, values: {} })
  const [routesTunnel, setRoutesTunnel] = useState('')
  const [routes, setRoutes] = useState<ArgoRoutesResp | null>(null)
  const [routesBusy, setRoutesBusy] = useState(false)
  const [health, setHealth] = useState<ArgoHealthResp | null>(null)
  const [healthBusy, setHealthBusy] = useState(false)
  const [journalOpen, setJournalOpen] = useState(false)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  /* 挂载与路由里，kernel-node 行原位查看客户端配置（从 links 的 project:node 取） */
  const [linkCfg, setLinkCfg] = useState<{ ref: string; project: string; node: string
    loading: boolean; data: NodeClientConfigData | null; error: string } | null>(null)
  /** 挂载行 kernel-node 的「分享」：带有效期/次数，不是只读配置 */
  const [shareTarget, setShareTarget] = useState<{ project: string; node: string } | null>(null)
  /* ---- 「新建公网入口」：清单来自后端，选中的档位决定提交什么参数 ------- */
  const [entry, setEntry] = useState<ArgoEntryOptions | null>(null)
  const [entryBusy, setEntryBusy] = useState(false)
  const [entryErr, setEntryErr] = useState('')
  const [entryFail, setEntryFail] = useState('')
  const [entryBusyCreate, setEntryBusyCreate] = useState(false)
  const [entryResult, setEntryResult] = useState<ArgoEntryReceipt | null>(null)
  const [pick, setPick] = useState<{ kernel: string; proto: string; transport: string
    enc: boolean; tunnel: string; port: string }>(
    { kernel: '', proto: '', transport: '', enc: false, tunnel: '', port: '' })
  /* ---- 「新建隧道」：quick 走 manifest 动作；named 走 POST /api/argo/named ---- */
  const [tunnelMode, setTunnelMode] = useState<'quick' | 'named'>('quick')
  const [quickPort, setQuickPort] = useState('')
  const [quickPortTouched, setQuickPortTouched] = useState(false)
  const [quickErr, setQuickErr] = useState('')
  const [namedName, setNamedName] = useState('')
  const [namedNameTouched, setNamedNameTouched] = useState(false)
  const [namedRootDomain, setNamedRootDomain] = useState('')
  const [namedHostname, setNamedHostname] = useState('')
  const [namedHostnameTouched, setNamedHostnameTouched] = useState(false)
  const [namedHostnameAuto, setNamedHostnameAuto] = useState(false)
  const [namedPort, setNamedPort] = useState('')
  const [namedPortTouched, setNamedPortTouched] = useState(false)
  const [namedOverwriteDns, setNamedOverwriteDns] = useState(false)
  const [namedBusy, setNamedBusy] = useState(false)
  const [namedErr, setNamedErr] = useState('')
  const [namedResult, setNamedResult] = useState<ArgoNamedResult | null>(null)

  const localHost = useMemo<Host | null>(
    () => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])
  const hostId = localHost?.id ?? 'local'

  const load = useCallback(async (fresh = false) => {
    setLoading(true)
    try {
      const [o, p] = await Promise.all([
        api.get<ArgoOverview>(`/api/argo/overview${fresh ? '?fresh=1' : ''}`),
        api.get<ProjectDef>('/api/projects/argo').catch(() => null),
      ])
      setOv(o)
      if (p) setProject(p)
      setErr('')
      const first = (o.tunnels ?? [])[0]?.name ?? ''
      setRoutesTunnel((cur) => cur || first)
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const actions = useMemo<ActionDef[]>(() => project?.actions ?? [], [project])
  const byId = useCallback((id: string) => actions.find((a) => a.id === id) ?? null, [actions])

  const tunnels = ov?.tunnels ?? []
  const links = ov?.links ?? []

  /** 每条隧道挂了几个东西（links 按 tunnel 名聚合，页面不自己算 argo 的语义）。 */
  const linksByTunnel = useMemo(() => {
    const out: Record<string, ArgoLink[]> = {}
    for (const l of links) {
      const key = String(l.tunnel || 'default')
      out[key] = [...(out[key] ?? []), l]
    }
    return out
  }, [links])

  const nextNamedName = useMemo(
    () => autoTunnelName(tunnels.map((t) => String(t.name)), 'named'),
    [tunnels])

  const run = useCallback((id: string, values: Record<string, unknown> = {}) => {
    const act = byId(id)
    if (!act) {
      push('err', `清单里没有动作 ${id}`)
      return
    }
    setRunner({ action: act, values })
  }, [byId, push])

  /* 登录状态以 overview.login 为准；卡片通过这里把 POST/轮询结果写回来，
     页头徽标与 named 按钮于是读到同一份状态。 */
  const applyLogin = useCallback((next: ArgoLoginStatus) => {
    setOv((prev) => (prev ? { ...prev, login: next } : prev))
  }, [])

  const login = ov?.login ?? null
  const loginReady = isArgoLoggedIn(login)
  const realtimeOriginPort = ov?.origin_check?.origin_port
    ?? ov?.origin_check?.landing_port ?? null

  // 端口默认取实测回源端口（origin_port，其次 landing_port）；没有就留空必填。
  // 用户动过输入框后不再跟随刷新覆盖。
  useEffect(() => {
    const p = realtimeOriginPort == null ? '' : String(realtimeOriginPort)
    if (!quickPortTouched) setQuickPort(p)
  }, [realtimeOriginPort, quickPortTouched])
  useEffect(() => {
    const p = realtimeOriginPort == null ? '' : String(realtimeOriginPort)
    if (!namedPortTouched) setNamedPort(p)
  }, [realtimeOriginPort, namedPortTouched])

  // 名称自动编号但可改：用户没编辑过就跟着可用编号走。
  useEffect(() => {
    if (!namedNameTouched) setNamedName(nextNamedName)
  }, [nextNamedName, namedNameTouched])

  // 根域名 / 上次 hostname 只作为预填，不覆盖用户已经输入的值。
  const memoryRoot = ov?.domain_memory?.root_domain ?? null
  const memoryHost = ov?.domain_memory?.last_hostname ?? null
  useEffect(() => {
    if (memoryRoot) setNamedRootDomain((cur) => (cur.trim() ? cur : memoryRoot))
  }, [memoryRoot])
  /* 默认 hostname：<隧道名>.<根域名>（可改）。同名隧道已有 host 时复用它的；
     用户手改过 hostname 后不再自动覆盖。记忆里的 last_hostname 仍作为候选。 */
  useEffect(() => {
    if (namedHostnameTouched) return
    const root = namedRootDomain.trim().replace(/^\.+|\.+$/g, '')
    if (!root) {
      if (namedHostnameAuto) { setNamedHostname(''); setNamedHostnameAuto(false) }
      return
    }
    const name = (namedName.trim() || nextNamedName).replace(/[^A-Za-z0-9._-]/g, '') || 'tunnel'
    const rootLower = `.${root.toLowerCase()}`
    const same = tunnels.find((t) => String(t.name) === (namedName.trim() || nextNamedName))
    const existing = [...(same?.hosts ?? []), same?.domain ?? '']
      .find((h) => String(h || '').trim().toLowerCase().endsWith(rootLower))
    if (existing) {
      setNamedHostname(String(existing).trim())
      setNamedHostnameAuto(false)
      return
    }
    const desired = `${name}.${root}`
    if (namedHostname.trim() !== desired) {
      setNamedHostname(desired)
      setNamedHostnameAuto(true)
    }
  }, [namedRootDomain, namedName, namedHostnameTouched, namedHostnameAuto,
      namedHostname, nextNamedName, tunnels])

  const hostnameCandidates = useMemo(() => {
    const out: string[] = []
    if (memoryHost) out.push(memoryHost)
    for (const t of tunnels) {
      for (const h of (t.hosts ?? [])) {
        const host = String(h || '').trim()
        if (host && !out.includes(host)) out.push(host)
      }
    }
    return out
  }, [memoryHost, tunnels])

  /** 根域名候选只做提示（从已有 hostname 去掉最左一段推一个猜测值）；
   *  多级后缀（如 co.uk）不保证正确，最终仍由用户输入/确认。 */
  const rootCandidates = useMemo(() => {
    const out: string[] = []
    if (memoryRoot) out.push(memoryRoot)
    for (const host of hostnameCandidates) {
      const parts = host.split('.')
      if (parts.length >= 3) {
        const root = parts.slice(1).join('.')
        if (root && !out.includes(root)) out.push(root)
      }
    }
    return out
  }, [memoryRoot, hostnameCandidates])

  const startQuick = useCallback(() => {
    const text = quickPort.trim()
    if (!text) {
      setQuickErr('端口必填：这次没有读到实测回源端口，请填写 cloudflared 要连接的本机回源端口')
      return
    }
    if (parsePort(text) == null) {
      setQuickErr('端口必须是 1-65535 的整数')
      return
    }
    setQuickErr('')
    // 保留 manifest 的确认弹窗：run() 只负责打开 ActionRunner，真正下发仍走 /api/actions。
    run('tunnel.start', { name: 'default', mode: 'quick', port: text })
  }, [quickPort, run])

  const createNamed = useCallback(async () => {
    if (!loginReady) {
      setNamedErr('先登录 Cloudflare：固定 named 隧道需要账号级授权（cert.pem）')
      return
    }
    const name = namedName.trim()
    if (!name) { setNamedErr('名称必填'); return }
    const hostname = namedHostname.trim()
    if (!hostname) { setNamedErr('hostname 必填（例如 app.example.com）'); return }
    const port = parsePort(namedPort)
    if (port == null) { setNamedErr('端口必填，并且必须是 1-65535 的整数'); return }
    const root = namedRootDomain.trim()
    const body: Record<string, unknown> = {
      name,
      hostname,
      origin_port: port,
      overwrite_dns: namedOverwriteDns,
      start: true,
    }
    if (root) body.root_domain = root
    setNamedBusy(true)
    setNamedErr('')
    setNamedResult(null)
    try {
      const res = await api.post<ArgoNamedResult>('/api/argo/named', body)
      setNamedResult(res)
      if (res.partial) {
        // create 成功、start 失败：这是「部分成功」，不是创建失败。
        push('warn', res.message || '固定隧道已创建，但启动失败')
      } else if (res.started) {
        push('ok', `固定隧道已创建并启动：${res.tunnel?.hostname || hostname}`)
      } else {
        push('info', res.message || '固定隧道已创建')
      }
      setNamedNameTouched(false)
      void load(true)
    } catch (e) {
      setNamedErr(apiErrorText(e))
    } finally {
      setNamedBusy(false)
    }
  }, [loginReady, namedName, namedHostname, namedPort, namedRootDomain,
    namedOverwriteDns, push, load])

  const openLinkCfg = useCallback(async (ref: string) => {
    const idx = ref.indexOf(':')
    const project = idx > 0 ? ref.slice(0, idx) : ''
    const node = idx > 0 ? ref.slice(idx + 1) : ref
    if (!project || !node) {
      push('err', `挂载对象 ${ref} 不是 project:node 形态，读不到客户端配置`)
      return
    }
    setLinkCfg({ ref, project, node, loading: true, data: null, error: '' })
    try {
      const data = await api.get<NodeClientConfigData>(
        `/api/argo/link-config?project=${encodeURIComponent(project)}&node=${encodeURIComponent(node)}`)
      setLinkCfg({ ref, project, node, loading: false, data, error: '' })
    } catch (e) {
      setLinkCfg({ ref, project, node, loading: false, data: null,
        error: e instanceof Error ? e.message : String(e) })
    }
  }, [push])

  const openLinkShare = useCallback((ref: string) => {
    const idx = ref.indexOf(':')
    const project = idx > 0 ? ref.slice(0, idx) : ''
    const node = idx > 0 ? ref.slice(idx + 1) : ref
    if (!project || !node) {
      push('err', `挂载对象 ${ref} 不是 project:node 形态，无法分享`)
      return
    }
    setShareTarget({ project, node })
  }, [push])

  const loadRoutes = useCallback(async (name: string) => {
    if (!name) { setRoutes(null); return }
    setRoutesBusy(true)
    try {
      setRoutes(await api.get<ArgoRoutesResp>(`/api/argo/routes?name=${encodeURIComponent(name)}`))
    } catch (e) {
      setRoutes({ available: false, reason: e instanceof Error ? e.message : String(e),
        tunnel: name, count: 0, routes: [] })
    } finally {
      setRoutesBusy(false)
    }
  }, [])

  useEffect(() => {
    if (routesTunnel) void loadRoutes(routesTunnel)
  }, [routesTunnel, loadRoutes])

  const runHealth = useCallback(async () => {
    setHealthBusy(true)
    try {
      setHealth(await api.get<ArgoHealthResp>('/api/argo/health'))
    } catch (e) {
      setHealth({ available: false, reason: e instanceof Error ? e.message : String(e),
        count: 0, tunnels: [] })
    } finally {
      setHealthBusy(false)
    }
  }, [])

  /** 任务落地后重新拉一次 overview（`fresh=1` 绕过去抖缓存：刚执行完动作要看到真状态）。 */
  const onSettled = useCallback(() => { void load(true) }, [load])

  /** 「新建公网入口」的清单：由后端按「能不能过 CDN」筛好，前端只负责选。 */
  const loadEntry = useCallback(async (fresh = false) => {
    setEntryBusy(true)
    try {
      setEntry(await api.get<ArgoEntryOptions>(
        `/api/argo/entry-options${fresh ? '?fresh=1' : ''}`))
      setEntryErr('')
    } catch (e) {
      setEntry(null)
      setEntryErr(e instanceof Error ? e.message : String(e))
    } finally {
      setEntryBusy(false)
    }
  }, [])

  useEffect(() => { void loadEntry() }, [loadEntry])

  /* 选中的内核/协议/传输都是**推导出来的**（选过就用选的，否则用清单里的第一个），
     这样清单刷新后不会停在一个已经消失的组合上。 */
  const entryKernels = entry?.data?.kernel ?? []
  const entryKernel = entryKernels.find((k) => k.id === pick.kernel) ?? entryKernels[0] ?? null
  const entryProtos = entryKernel?.protocols ?? []
  const entryProto = entryProtos.find((p) => p.id === pick.proto) ?? entryProtos[0] ?? null
  const entryTransports = entryProto?.transports ?? []
  const entryTransport2 = entryTransports.includes(pick.transport)
    ? pick.transport : (entryTransports[0] ?? '')
  const encAvailable = Boolean(entryProto?.options
    .some((o) => o.transport === entryTransport2 && o.enc))
  const plainAvailable = Boolean(entryProto?.options
    .some((o) => o.transport === entryTransport2 && !o.enc))
  /** 哪些传输有 ENC 档位，完全由内核清单的 options 推导（不在页面写死传输名）。 */
  const encTransports = (entryProto?.options ?? [])
    .filter((o) => o.enc)
    .map((o) => o.transport)
    .filter((t, i, arr) => arr.indexOf(t) === i)
  const encOn = encAvailable && pick.enc
  const entryOption = entryProto?.options
    .find((o) => o.transport === entryTransport2 && o.enc === encOn) ?? null
  const entryTunnels = entry?.data?.tunnels ?? []
  const entryTunnel = entryTunnels.find((t) => t.name === pick.tunnel)
    ?? entryTunnels.find((t) => Boolean(t.domain)) ?? entryTunnels[0] ?? null
  const entryHost = String(entryTunnel?.domain ?? '')

  /** 建一个入口并挂上去：params 来自清单里的档位，attach_argo 带用户选的域名。 */
  const createEntry = useCallback(async () => {
    if (!entryKernel || !entryProto || !entryOption) {
      setEntryFail('先把内核、协议和传输选出来 —— 这三项决定提交给内核的档位')
      return
    }
    if (!entryTunnel || !entryHost) {
      setEntryFail('这条隧道还没有域名：先启动隧道拿到域名，再回来建入口')
      return
    }
    setEntryBusyCreate(true)
    setEntryFail('')
    setEntryResult(null)
    try {
      const params: Record<string, unknown> = { ...entryOption.params }
      // 这三格只有在**内核字段表里真有这一项**时才补（后端给的就是真源，别乱塞，
      // 未知键会被内核字段表校验整单拒掉）
      if (entryProto.port && pick.port.trim()) params.port = pick.port.trim()
      if (entryProto.domain) params.domain = entryHost
      if (entryProto.tier) params.tier = entryProto.tier
      const res = await api.post<ArgoEntryReceipt>('/api/nodes/create', {
        project: entryKernel.id,
        proto: entryProto.id,
        params,
        attach_argo: { tunnel: entryTunnel.name, host: entryHost },
      })
      setEntryResult({ ...res, argo: res.argo ?? null })
      if (res.argo?.ok) {
        push('ok', `入口已建好并挂到 ${res.argo.host || entryHost}`)
      } else {
        push('warn', `入口已建好，但没挂上：${res.argo?.reason || 'Argo 没有给出原因'}`)
      }
      // 挂载会改隧道路由表与 links：立刻重读，回执里的路由数才是真的
      void load(true)
    } catch (e) {
      setEntryFail(e instanceof Error ? e.message : String(e))
    } finally {
      setEntryBusyCreate(false)
    }
  }, [entryKernel, entryProto, entryOption, entryTunnel, entryHost, pick.port, push, load])

  if (loading && !ov) {
    return <LoadingState label="正在读取 Argo 的安装与隧道状态…" />
  }

  const install = ov?.install
  const installed = Boolean(install?.installed)
  const tunnelsAvailable = ov?.tunnels_meta?.available !== false
  const canDeleteTunnel = false // argo 当前版本没有 tunnels remove；UI 如实说明
  const loginBadgeMeta = argoLoginBadge(login)

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2 text-[12px] text-muted">
        <Link to="/cores" className="btn-ghost btn-sm -ml-2"><ChevronLeft size={14} /> 内核与隧道</Link>
      </div>

      <PageHeader
        title={<span className="flex items-center gap-2.5"><ProjectMark projectId="argo" name="Argo 隧道" size="md" /> Argo 隧道</span>}
        subtitle={
          <span className="flex flex-wrap items-center gap-2">
            <span>cloudflared 公网入口：一条隧道 → 多个域名 → 多个本地服务</span>
            {ov?.cached && <span className="text-faint">· 读数为 {ov.cache_age ?? 0}s 前的缓存</span>}
          </span>
        }
        badge={
          <span className="flex flex-wrap items-center gap-1.5">
            {login && (
              <button type="button" className="rounded-md focus-ring" onClick={scrollToLoginCard}
                title="跳到 Cloudflare 授权卡">
                <Badge tone={loginBadgeMeta.tone} dot>{loginBadgeMeta.label}</Badge>
              </button>
            )}
            {install?.available
              ? <Badge tone={unitStateTone(install.unit_state)} dot>{unitStateLabel(install.unit_state)}</Badge>
              : <Badge tone="neutral" dot>{installed ? '半可用' : '未安装'}</Badge>}
          </span>
        }
        actions={
          <>
            <button className="btn-outline btn-sm" onClick={() => void load(true)} title="重新读 argo（不走缓存）">
              <RefreshCw size={13} /> 刷新
            </button>
            <button className="btn-outline btn-sm" onClick={() => void runHealth()} disabled={healthBusy || !installed}
              title="跑 kctl health --all：逐条探测隧道与域名，把 argo 自己给出的处理建议列出来">
              {healthBusy ? <Spinner size={13} /> : <Stethoscope size={13} />} 自愈检查
            </button>
          </>
        }
      />

      {err && (
        <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[12px]">{err}</div>
      )}

      {/* 回源端口自检：Argo 把公网流量导到 origin_port，那个口上没人听就是 502。
          用户视角最痛的就是"域名打不开但哪里都显示正常"，所以这条放在最上面。 */}
      {ov?.origin_check && !ov.origin_check.listening && (
        <div className="tone-warn tone-panel rounded-lg border px-3 py-2 text-[12px]">
          <b>隧道回源没接通：</b>{ov.origin_check.note}
          <span className="text-faint">（回源端口 {ov.origin_check.origin_port ?? '—'}；
            伪装页 {ov.origin_check.landing_running ? `${ov.origin_check.landing_port} 上在跑` : '未启动'}）</span>
        </div>
      )}

      {/* ============================================================ ① 安装与版本 */}
      <Card>
        <CardHeader
          title={<span className="flex items-center gap-2"><Package size={15} className="text-accent" /> 安装与版本</span>}
          subtitle="Argo 自己的代码、cloudflared 二进制与 systemd 单元（装没装都能看见这一块）"
          right={
            <div className="flex flex-wrap items-center gap-2">
              <button className="btn-outline btn-sm" onClick={() => run('argo.install')}>
                <Package size={13} /> {installed ? '更新' : '安装'}
              </button>
              <button className="btn-outline btn-sm" onClick={() => setJournalOpen(true)}>
                <ScrollText size={13} /> 查看日志
              </button>
            </div>
          }
        />
        <div className="px-3 pb-3">
          {!installed ? (
            <BlankState
              icon={<Package size={18} />}
              title="这台机器还没有 Argo"
              reason={install?.reason || `没有找到 ${ov?.kctl || '/opt/argo/kctl.sh'}`}
              next="点上面的「安装」会装 cloudflared 并落 argo-tunnel.service（装完这里就有版本与单元状态）"
            />
          ) : (
            <div className="grid gap-x-6 gap-y-0 sm:grid-cols-2">
              <KV k="Argo 版本" v={<span className="font-mono">{install?.version || '—'}</span>} />
              <KV k="cloudflared" v={
                install?.cloudflared?.installed
                  ? <span className="font-mono" title={install?.cloudflared?.path || ''}>
                    {install?.cloudflared?.version || '已安装（版本读不到）'}
                  </span>
                  : <Badge tone="bad">未安装</Badge>
              } />
              <KV k="单元" v={
                <span className="flex items-center justify-end gap-1.5">
                  <span className="font-mono text-[11px]">{install?.unit || '—'}</span>
                  <Badge tone={unitStateTone(install?.unit_state)} dot>{unitStateLabel(install?.unit_state)}</Badge>
                </span>
              } />
              <KV k="自愈定时器" v={
                install?.health_timer?.state
                  ? <span className="flex items-center justify-end gap-1.5">
                    <span className="font-mono text-[11px]">{install?.health_timer?.unit}</span>
                    <Badge tone={unitStateTone(install?.health_timer?.state)} dot>
                      {unitStateLabel(install?.health_timer?.state)}
                    </Badge>
                    {install?.health_timer?.enabled ? <Badge tone="ok">已启用</Badge>
                      : <Badge tone="warn">未启用</Badge>}
                  </span>
                  : <span className="text-faint">{install?.health_timer?.unit || 'argo-health.timer'} 读不到</span>
              } />
              <KV k="安装根" v={<span className="font-mono text-[11px]">{install?.kctl || ov?.kctl || '—'}</span>} />
              <KV k="单元状态来源" v={<span className="text-faint">systemd（不是 PCC 猜的）</span>} />
            </div>
          )}
          {install && !install.available && installed && (
            <div className="tone-warn tone-panel mt-2 flex items-start gap-2 rounded-lg border px-3 py-2 text-[11.5px]">
              <AlertTriangle size={13} className="mt-0.5 shrink-0" />
              <div>{install.reason || '安装块读不到（argo 的 version 没有正常返回）'}</div>
            </div>
          )}
        </div>
      </Card>

      {/* ============================================================ ② Cloudflare 授权 */}
      <ArgoLoginCard
        login={login}
        fallbackAccount={ov?.domain_memory?.account ?? null}
        fallbackZone={ov?.domain_memory?.zone ?? null}
        onChange={applyLogin}
      />

      {/* ============================================================ ③ 隧道卡片 */}
      <Card>
        <CardHeader
          title={<span className="flex items-center gap-2"><Waypoints size={15} className="text-accent" /> 隧道</span>}
          subtitle="一条隧道一张卡：状态 / 域名 / 回源端口 / 路由数 / 挂载 —— 按钮只作用于这一条"
          right={<div className="flex items-center gap-2">
            <span className="text-[11.5px] text-faint">{tunnels.length} 条</span>
            {!canDeleteTunnel && (
              <span className="text-[11px] text-faint" title="argo 当前版本的 kctl 只有 tunnels list，没有 remove">
                当前版本不支持删除隧道，用停止
              </span>
            )}
          </div>}
        />
        <div className="px-3 pb-3">
          {!tunnelsAvailable ? (
            <BlankState
              icon={<CircleSlash size={18} />}
              title="隧道列表读不到"
              reason={String(ov?.tunnels_meta?.reason || 'argo 的 tunnels list 没有正常返回')}
              next="安装块与能力表仍然可用；修好 kctl 后点「刷新」"
            />
          ) : tunnels.length === 0 ? (
            <EmptyState icon={<Waypoints size={18} />} title="还没有隧道"
              hint="下面「新建隧道」只需要一个端口：名字留空就是 default" />
          ) : (
            <div className="grid gap-3 lg:grid-cols-2">
              {tunnels.map((t) => {
                const st = tunnelStateLabel(t)
                const mine = linksByTunnel[String(t.name)] ?? []
                return (
                  <div key={t.name} className="rounded-lg border border-line bg-elevated/40 p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[13px] font-semibold">{t.name}</span>
                      <Badge tone={t.mode === 'named' ? 'ok' : 'info'}>{modeLabel(t.mode)}</Badge>
                      <Badge tone={st.tone} dot>{st.label}</Badge>
                      {t.stale && <Badge tone="warn">域名可能已过期</Badge>}
                    </div>

                    <div className="mt-2 space-y-1.5 text-[11.5px]">
                      <div className="flex items-start gap-2">
                        <Globe2 size={12} className="mt-0.5 shrink-0 text-muted" />
                        <div className="min-w-0 flex-1">
                          {t.domain ? (
                            <div className="flex flex-wrap items-center gap-1.5">
                              <a className="break-all font-mono text-[11.5px] text-accent hover:underline"
                                href={`https://${t.domain}`} target="_blank" rel="noreferrer">
                                {t.domain}
                              </a>
                              <CopyButton text={t.domain} label="复制" />
                            </div>
                          ) : (
                            <span className="text-faint">还没有域名（启动后由 cloudflared 分配）</span>
                          )}
                          {t.mode === 'quick' && (
                            <div className="mt-0.5 text-[11px] text-faint">
                              quick 域名每次重建都会变；要固定域名请用「新建隧道」里的固定 named（先登录 Cloudflare）
                            </div>
                          )}
                          {t.mode === 'named' && (
                            <div className="mt-0.5 text-[11px] text-faint">
                              固定域名：hostname 由 Cloudflare DNS 指向这条隧道，重启不会换域名
                            </div>
                          )}
                          {t.stale && (
                            <div className="mt-0.5 text-[11px] text-warn">
                              这条域名是上一次拿到的，可能已经失效 —— 重启一次或点「同步域名」再确认
                            </div>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted">
                        <span className="flex items-center gap-1">
                          <ArrowLeftRight size={11} /> 回源 {t.origin?.proto || 'http'}://
                          {t.origin?.host || '127.0.0.1'}:{t.origin?.port ?? '—'}
                        </span>
                        <span className="flex items-center gap-1">
                          <Activity size={11} /> 已运行 {t.uptime_s ? fmtDuration(t.uptime_s) : '—'}
                        </span>
                        <span>重连 {t.reconnects ?? 0} 次</span>
                        <span className="flex items-center gap-1">
                          <ListTree size={11} /> 路由 {t.routes ?? 0}
                        </span>
                        <span className="flex items-center gap-1">
                          <Link2 size={11} /> 挂载 {mine.length}
                        </span>
                      </div>

                      {(t.hosts?.length ?? 0) > 0 && (
                        <div className="text-[11px] text-faint">
                          hostname（本机 ingress）：<span className="font-mono">{(t.hosts ?? []).join('、')}</span>
                        </div>
                      )}
                    </div>

                    <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                      {String(t.state) === 'running' ? (
                        <button className="btn-outline btn-sm" onClick={() => run('tunnel.stop', { name: t.name })}>
                          <Square size={12} /> 停止
                        </button>
                      ) : (
                        <button className="btn-outline btn-sm"
                          onClick={() => run('tunnel.start', { name: t.name, mode: t.mode || 'quick' })}>
                          <Play size={12} /> 启动
                        </button>
                      )}
                      <button className="btn-outline btn-sm" onClick={() => run('tunnel.restart', { name: t.name })}>
                        <RotateCw size={12} /> 重启
                      </button>
                      <button className="btn-outline btn-sm" onClick={() => run('tunnel.sync', { name: t.name })}>
                        <RefreshCw size={12} /> 同步域名
                      </button>
                      <button className="btn-outline btn-sm" onClick={() => run('tunnel.rollback', { name: t.name })}>
                        <Zap size={12} /> 回滚
                      </button>
                      <button className="btn-outline btn-sm" onClick={() => run('tunnel.journal', { name: t.name })}>
                        <ScrollText size={12} /> 日志
                      </button>
                      <button className="btn-ghost btn-sm" onClick={() => setRoutesTunnel(String(t.name))}
                        title="在下面「挂载与路由」里看这条隧道的 ingress">
                        <ListTree size={12} /> 路由表
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </Card>

      {/* ============================================================ ④ 新建 */}
      <Card>
        <CardHeader
          title={<span className="flex items-center gap-2"><Plus size={15} className="text-accent" /> 新建隧道</span>}
          subtitle="临时 quick 只允许 default、只要一个端口；固定 named 用 Cloudflare 授权创建固定域名"
        />
        <div className="space-y-3 px-3 pb-3">
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex cursor-pointer items-center gap-1.5 text-[12px]">
              <input type="radio" name="argo-tunnel-mode" className="h-3 w-3 accent-[var(--accent)]"
                checked={tunnelMode === 'quick'} onChange={() => setTunnelMode('quick')} />
              <b className="text-ink">临时 quick</b>
              <span className="text-faint">只允许 default；域名重建即变</span>
            </label>
            <label className="flex cursor-pointer items-center gap-1.5 text-[12px]">
              <input type="radio" name="argo-tunnel-mode" className="h-3 w-3 accent-[var(--accent)]"
                checked={tunnelMode === 'named'} onChange={() => setTunnelMode('named')} />
              <b className="text-ink">固定 named</b>
              <span className="text-faint">Cloudflare DNS + 证书；hostname 固定</span>
            </label>
          </div>

          {tunnelMode === 'quick' ? (
            <div className="space-y-2 rounded-lg border border-line p-3">
              <div className="flex flex-wrap items-end gap-2">
                <div className="min-w-[180px] flex-1">
                  <div className="mb-1 text-[11.5px] font-medium text-muted">
                    本机回源端口 <span className="text-danger">*</span>
                  </div>
                  <input className="input" inputMode="numeric"
                    placeholder={realtimeOriginPort == null ? '回源端口没读到实测值，请填写' : `默认 ${realtimeOriginPort}`}
                    value={quickPort}
                    onChange={(e) => {
                      setQuickPort(e.target.value)
                      setQuickPortTouched(true)
                      setQuickErr('')
                    }} />
                </div>
                <button className="btn-primary btn-sm" onClick={startQuick} title="新建 quick 隧道（default）">
                  <Play size={13} /> 创建并启动
                </button>
              </div>
              <div className="text-[11px] leading-relaxed text-faint">
                默认端口取自当前回源实测值
                {realtimeOriginPort != null ? `（${realtimeOriginPort}）` : '；这次没有读到实测值，必须手填'}。
                会先停掉同名进程再拉起（短暂断流），点下去还有一次确认。
              </div>
              {quickErr && (
                <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px]">{quickErr}</div>
              )}
            </div>
          ) : (
            <div className="space-y-2 rounded-lg border border-line p-3">
              {!loginReady && (
                <div className="tone-warn tone-panel flex flex-wrap items-center gap-2 rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
                  <AlertTriangle size={13} className="shrink-0" />
                  <span>先登录 Cloudflare：固定隧道需要账号级授权（cert.pem）。</span>
                  <button className="btn-outline btn-sm" onClick={scrollToLoginCard}>先登录</button>
                </div>
              )}
              <div className="grid gap-2 sm:grid-cols-2">
                <div className="min-w-0">
                  <div className="mb-1 text-[11.5px] font-medium text-muted">根域名</div>
                  <input className="input" placeholder="例如 example.com" value={namedRootDomain}
                    onChange={(e) => {
                      setNamedRootDomain(e.target.value)
                      setNamedErr('')
                    }} />
                  {rootCandidates.length > 0 && (
                    <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-faint">
                      <span>候选：</span>
                      {rootCandidates.map((c) => (
                        <button type="button" key={c}
                          className="btn-ghost btn-sm rounded-md px-1.5 py-0.5 text-[11px] font-mono"
                          onClick={() => setNamedRootDomain(c)}>{c}</button>
                      ))}
                    </div>
                  )}
                </div>
                <div className="min-w-0">
                  <div className="mb-1 text-[11.5px] font-medium text-muted">hostname <span className="text-danger">*</span></div>
                  <input className="input" placeholder="例如 app.example.com" value={namedHostname}
                    onChange={(e) => {
                      setNamedHostname(e.target.value)
                      setNamedHostnameTouched(true)
                      setNamedHostnameAuto(false)
                      setNamedErr('')
                    }} />
                  {hostnameCandidates.length > 0 && (
                    <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-faint">
                      <span>候选：</span>
                      {hostnameCandidates.map((h) => (
                        <button type="button" key={h}
                          className="btn-ghost btn-sm rounded-md px-1.5 py-0.5 text-[11px] font-mono"
                          onClick={() => { setNamedHostname(h); setNamedHostnameTouched(true); setNamedHostnameAuto(false) }}>{h}</button>
                      ))}
                    </div>
                  )}
                  <div className="mt-1 text-[11px] text-faint">
                    输入根域名会自动给出默认 hostname（隧道名.根域名），可改。
                  </div>
                </div>
                <div className="min-w-0">
                  <div className="mb-1 text-[11.5px] font-medium text-muted">名称 <span className="text-danger">*</span></div>
                  <input className="input font-mono" value={namedName}
                    onChange={(e) => { setNamedName(e.target.value); setNamedNameTouched(true); setNamedErr('') }} />
                  <div className="mt-1 text-[11px] text-faint">自动编号，可改；字母数字 . _ -，最长 32 个字符</div>
                </div>
                <div className="min-w-0">
                  <div className="mb-1 text-[11.5px] font-medium text-muted">端口 <span className="text-danger">*</span></div>
                  <input className="input" inputMode="numeric"
                    placeholder={realtimeOriginPort == null ? '回源端口没读到实测值，请填写' : `默认 ${realtimeOriginPort}`}
                    value={namedPort}
                    onChange={(e) => {
                      setNamedPort(e.target.value)
                      setNamedPortTouched(true)
                      setNamedErr('')
                    }} />
                  <div className="mt-1 text-[11px] text-faint">
                    {realtimeOriginPort != null
                      ? `默认取当前回源实测值 ${realtimeOriginPort}`
                      : '回源端口没读到实测值，必须手填'}
                  </div>
                  {realtimeOriginPort != null && parsePort(namedPort) != null
                    && parsePort(namedPort) !== realtimeOriginPort && (
                    <div className="tone-warn tone-panel mt-1 rounded-md border px-2.5 py-2 text-[11px] leading-relaxed">
                      Argo 回源通常应是当前伪装页端口 {realtimeOriginPort}；填成别的服务（例如 8788 是 PCC 面板）会把那个服务暴露到公网，确认是你想要的服务再提交。
                    </div>
                  )}
                </div>
              </div>
              <label className="flex cursor-pointer items-start gap-2 text-[11.5px] leading-relaxed">
                <input type="checkbox" className="mt-0.5 h-3 w-3 accent-[var(--accent)]"
                  checked={namedOverwriteDns} onChange={(e) => setNamedOverwriteDns(e.target.checked)} />
                <span>
                  <b className="text-ink">覆盖已有 DNS 记录</b>
                  <span className="text-muted">：hostname 已被其它记录占用时允许覆盖；不确定就别勾。</span>
                </span>
              </label>
              <div className="flex flex-wrap items-center gap-2">
                <button className="btn-primary btn-sm" onClick={() => void createNamed()}
                  disabled={namedBusy || !loginReady}
                  title={!loginReady ? '先登录 Cloudflare' : undefined}>
                  {namedBusy ? <Spinner size={13} /> : <Plus size={13} />} 创建并启动固定隧道
                </button>
                <span className="text-[11px] text-faint">
                  提交 POST /api/argo/named：先创建或复用 named 隧道并写 DNS，再启动
                </span>
              </div>
              {namedErr && (
                <div className="tone-danger tone-panel rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
                  {namedErr}
                </div>
              )}
              {namedResult && (
                <div className={clsx('rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed',
                  namedResult.partial ? 'tone-warn tone-panel border-warn/30' : 'border-line')}>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone={namedResult.partial ? 'warn' : 'ok'} dot>
                      {namedResult.partial ? '部分成功' : (namedResult.started ? '已创建并启动' : '已创建')}
                    </Badge>
                    <span className="font-mono">{namedResult.tunnel?.name || namedName}</span>
                    <span className="break-all font-mono text-muted">
                      {namedResult.tunnel?.hostname || namedHostname}
                    </span>
                    {namedResult.created && <Badge tone="info">新建</Badge>}
                    {namedResult.reused && <Badge tone="info">复用已有隧道</Badge>}
                  </div>
                  <div className="mt-1 space-y-0.5 text-muted">
                    <div>
                      创建：{namedResult.created ? '已新建' : namedResult.reused ? '已复用' : '—'}；
                      启动：{namedResult.started ? '已启动' : namedResult.partial ? '未启动（部分成功）' : '未启动'}
                    </div>
                    {namedResult.message && <div>{namedResult.message}</div>}
                    {(namedResult.warnings ?? []).length > 0 && (
                      <ul className="list-disc space-y-0.5 pl-4">
                        {(namedResult.warnings ?? []).map((w, i) => (
                          <li key={i}>
                            {w.code && <span className="font-mono">{w.code}</span>}
                            {w.code && w.message ? '：' : ''}
                            {w.message}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="space-y-1.5 text-[11.5px] leading-relaxed text-muted">
            <div>
              名字的规矩来自 argo 本身：<b className="text-ink">default 只能有一条</b>（quick 的域名是随机的，
              挂不了第二个域名）；要多条就用固定 named，名字自动编号为
              <span className="font-mono"> tunnel-01、tunnel-02…</span>，可以改。
            </div>
            <div className="text-faint">
              固定 named 用 Cloudflare 网页授权（cert.pem）创建；token 模式仍收在「高级参数」里，作为逃生门。
            </div>
          </div>
        </div>
      </Card>

      {/* ============================================================ ⑤ 新建公网入口
          用户要的就是这一块：Argo 自己的"联动"区域 —— 选内核 → 选协议 → 选传输 →
          域名/端口/ENC，点一下就把入口建出来并挂到隧道上。
          清单**全由后端给**（/api/argo/entry-options）：reality / Hysteria2 / 裸 TCP
          这些挂不上的组合在数据源上就不存在，页面不靠"灰掉按钮"来假装。 */}
      <Card>
        <CardHeader
          title={<span className="flex items-center gap-2"><Globe2 size={15} className="text-accent" /> 新建公网入口</span>}
          subtitle="选内核 → 选协议 → 选传输 → 填域名：清单是后端按「能不能过 CDN」筛过的，挂不上的组合不会出现"
          right={<div className="flex items-center gap-2">
            {entryBusy && <Spinner size={12} />}
            <button className="btn-ghost btn-sm" onClick={() => void loadEntry(true)} disabled={entryBusy}
              title="重读能挂的档位（内核升级/字段表变化后点这里）">
              <RefreshCw size={12} /> 刷新清单
            </button>
          </div>}
        />
        <div className="space-y-3 px-3 pb-3">
          {entryErr && (
            <div className="tone-warn tone-panel rounded-lg border px-3 py-2 text-[11.5px]">
              读不到能挂的清单：{entryErr}
            </div>
          )}

          {entryKernels.length === 0 ? (
            <BlankState
              icon={<CircleSlash size={18} />}
              title="现在没有能挂 Argo 的组合"
              reason={entryErr || (entry ? '' : '正在读内核字段表…')}
              next="装好内核（Xray / Mihomo / Sing-box）后再点「刷新清单」；Hysteria2 走 UDP，永远挂不上 CDN"
            />
          ) : (
            <>
              {/* ---- ① 内核 ------------------------------------------------ */}
              <div>
                <div className="mb-1 text-[11.5px] font-medium text-muted">① 内核</div>
                <div className="flex flex-wrap gap-1.5">
                  {entryKernels.map((k) => (
                    <button key={k.id}
                      className={clsx('btn-sm rounded-md px-2.5 py-1 text-[11.5px]',
                        k.id === entryKernel?.id ? 'btn-primary' : 'btn-outline')}
                      onClick={() => setPick((p) => ({ ...p, kernel: k.id, proto: '', transport: '' }))}>
                      {k.label}
                    </button>
                  ))}
                </div>
              </div>

              {/* ---- ② 协议（只列这个内核能挂的） -------------------------- */}
              <div>
                <div className="mb-1 text-[11.5px] font-medium text-muted">② 协议</div>
                <div className="flex flex-wrap gap-1.5">
                  {entryProtos.map((p) => (
                    <button key={p.id}
                      className={clsx('btn-sm rounded-md px-2.5 py-1 text-[11.5px]',
                        p.id === entryProto?.id ? 'btn-primary' : 'btn-outline')}
                      onClick={() => setPick((prev) => ({ ...prev, proto: p.id, transport: '' }))}>
                      {p.label || p.id}
                    </button>
                  ))}
                </div>
              </div>

              {/* ---- ③ 传输（只列这个内核+协议允许的） -------------------- */}
              <div>
                <div className="mb-1 text-[11.5px] font-medium text-muted">③ 传输</div>
                <div className="flex flex-wrap gap-1.5">
                  {entryTransports.map((t) => (
                    <button key={t}
                      className={clsx('btn-sm rounded-md px-2.5 py-1 text-[11.5px] font-mono',
                        t === entryTransport2 ? 'btn-primary' : 'btn-outline')}
                      onClick={() => setPick((prev) => ({ ...prev, transport: t }))}>
                      {t}
                    </button>
                  ))}
                </div>
                {entryOption && (
                  <div className="mt-1 text-[11px] text-faint">
                    档位：{entryOption.label}
                    <span className="ml-1">
                      （{entryOption.transport}
                      {entryOption.security ? ` / ${entryOption.security}` : ''}
                      {entryOption.enc ? ' / ENC' : ''}）
                    </span>
                  </div>
                )}
              </div>

              {/* ---- ④ 域名 / 端口 / ENC ---------------------------------- */}
              <div className="grid gap-2 sm:grid-cols-2">
                <div>
                  <div className="mb-1 text-[11.5px] font-medium text-muted">④ 域名（来自隧道）</div>
                  <div className="flex flex-wrap gap-1.5">
                    {entryTunnels.map((t) => (
                      <button key={t.name}
                        className={clsx('btn-sm rounded-md px-2 py-0.5 text-[11px]',
                          t.name === entryTunnel?.name ? 'btn-primary' : 'btn-ghost')}
                        disabled={!t.domain}
                        title={t.domain || '这条隧道还没有域名（先启动隧道）'}
                        onClick={() => setPick((p) => ({ ...p, tunnel: t.name }))}>
                        {t.name}
                      </button>
                    ))}
                  </div>
                  <div className="mt-1 flex items-center gap-1.5 text-[11.5px]">
                    {entryHost ? (
                      <>
                        <span className="break-all font-mono text-[11.5px] text-accent">{entryHost}</span>
                        <CopyButton text={entryHost} label="复制" />
                      </>
                    ) : (
                      <span className="text-warn">
                        这条隧道还没有域名：先启动隧道（或同步域名）拿到它，再回来建入口
                      </span>
                    )}
                  </div>
                </div>

                <div>
                  <div className="mb-1 text-[11.5px] font-medium text-muted">④ 端口（可留空）</div>
                  <input className="input" inputMode="numeric" placeholder="留空 = 内核自动挑一个空闲端口"
                    value={pick.port} disabled={!entryProto?.port}
                    onChange={(e) => setPick((p) => ({ ...p, port: e.target.value }))} />
                  {entryProto && !entryProto.port && (
                    <div className="mt-1 text-[11px] text-faint">
                      这个协议的字段表里没有端口项：端口由内核自己决定
                    </div>
                  )}
                </div>
              </div>

              {/* ENC：只有"这条传输真有带 ENC 的档位"时才出现；与回落互斥写清原因 */}
              {encAvailable && (
                <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-line px-3 py-2">
                  <input type="checkbox" className="mt-0.5 h-3 w-3 accent-[var(--accent)]"
                    checked={encOn}
                    onChange={(e) => setPick((p) => ({ ...p, enc: e.target.checked }))} />
                  <span className="text-[11.5px] leading-relaxed">
                    <b className="text-ink">开 ENC（ML-KEM 会话加密）</b>
                    <span className="text-muted">
                      ：VLESS 的内层后量子加密，经 CDN 照样生效。
                      它和回落（fallbacks）在内核里硬互斥 —— 开了 ENC 就不能再配回落，
                      需要回落就别勾这一项（换同一传输里不带 ENC 的档位）。
                    </span>
                  </span>
                </label>
              )}
              {entryProto?.enc && (
                <div className="text-[11px] leading-relaxed text-faint">
                  带 ENC 档位的传输（来自内核清单）：
                  <span className="font-mono">{encTransports.length > 0 ? encTransports.join('、') : '当前没有'}</span>。
                  ws + ML-KEM 是旧 Argo 兼容档；内核预置生效后清单里出现带 ENC 的档位，这个开关会自动出现。
                </div>
              )}
              {entryProto?.enc && !encAvailable && (
                <div className="text-[11px] leading-relaxed text-faint">
                  当前传输 <span className="font-mono">{entryTransport2}</span> 没有 ENC 档位；
                  换到有 ENC 的传输（<span className="font-mono">{encTransports.join('、') || '暂无'}</span>）才会出现这个开关。
                </div>
              )}
              {plainAvailable && encAvailable && (
                <div className="text-[11px] text-faint">
                  不勾 ENC 时用的是不带后量子加密的档位，这个档位<b className="text-muted">可以</b>再配回落。
                </div>
              )}

              {/* ---- 提交 ------------------------------------------------- */}
              <div className="flex flex-wrap items-center gap-2">
                <button className="btn-primary btn-sm" onClick={() => void createEntry()}
                  disabled={entryBusyCreate || !entryOption || !entryHost}>
                  {entryBusyCreate ? <Spinner size={13} /> : <Plus size={13} />} 创建并挂上
                </button>
                <span className="text-[11px] text-faint">
                  创建走 POST /api/nodes/create（params 来自上面的档位），再让 Argo 把这个入口
                  指到隧道域名上
                </span>
              </div>

              {entryFail && (
                <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
                  {entryFail}
                </div>
              )}

              {/* 回执：建了什么 / 挂到哪个域名 / 那条隧道现在有几条路由；失败照原文展示 */}
              {entryResult && (
                <div className="rounded-lg border border-line px-3 py-2 text-[11.5px] leading-relaxed">
                  <div>
                    入口已创建：
                    <b className="font-mono">{entryResult.node || '（内核没有给名字）'}</b>
                    {entryResult.port ? ` · 端口 ${entryResult.port}` : ''}
                    {entryResult.transport ? ` · 传输 ${entryResult.transport}` : ''}
                    {entryResult.security ? ` · 安全层 ${entryResult.security}` : ''}
                  </div>
                  {entryResult.argo?.ok ? (
                    <div className="mt-0.5 text-ok">
                      已挂到 {entryResult.argo.host || entryHost}
                      {(() => {
                        const row = tunnels.find((t) => t.name === (entryTunnel?.name || 'default'))
                        return row ? `；这条隧道现有 ${row.routes ?? 0} 条 ingress 路由` : ''
                      })()}
                    </div>
                  ) : entryResult.argo ? (
                    <div className="tone-danger mt-0.5">
                      没挂上（入口本身已经建好）：{entryResult.argo.reason || 'Argo 没有给出原因'}
                    </div>
                  ) : (
                    <div className="mt-0.5 text-faint">没有挂载回执</div>
                  )}
                  <div className="mt-2">
                    <div className="mb-1 text-[11px] text-faint">
                      这个入口的客户端配置（建好就能直接复制，不用再去统一订阅页找）
                    </div>
                    <NodeClientConfig config={entryResult.client} />
                  </div>
                </div>
              )}

              {/* 约束说明：为什么清单里没有某些组合（后端给的说法，不是页面编的） */}
              {(entry?.data?.notes ?? []).length > 0 && (
                <details className="rounded-lg border border-line px-3 py-2">
                  <summary className="cursor-pointer text-[11.5px] text-muted">
                    为什么有些组合不在这里（限制说明）
                  </summary>
                  <ul className="mt-1.5 list-disc space-y-1 pl-4 text-[11px] leading-relaxed text-faint">
                    {(entry?.data?.notes ?? []).map((n, i) => <li key={i}>{n}</li>)}
                  </ul>
                </details>
              )}
            </>
          )}
        </div>
      </Card>

      {/* ============================================================ ⑥ 挂载与路由 */}
      <Card>
        <CardHeader
          title={<span className="flex items-center gap-2"><Link2 size={15} className="text-accent" /> 挂载与路由</span>}
          subtitle="本机服务 ↔ 隧道 ↔ 域名：挂载关系（links）与这条隧道的 ingress（routes）"
          right={<div className="flex flex-wrap items-center gap-2">
            <button className="btn-outline btn-sm" onClick={() => run('tunnel.attach.service', { name: routesTunnel || 'default' })}>
              <Plus size={13} /> 新增挂载
            </button>
            <button className="btn-outline btn-sm" onClick={() => run('route.add', { name: routesTunnel || 'default' })}>
              <Plus size={13} /> 新增路由
            </button>
          </div>}
        />
        <div className="space-y-3 px-3 pb-3">
          {ov?.links_meta?.available === false ? (
            <BlankState icon={<CircleSlash size={18} />} title="挂载关系读不到"
              reason={String(ov?.links_meta?.reason || 'argo 的 links list 没有正常返回')}
              next="点上面「刷新」重试；路由表仍然可以单独看" />
          ) : links.length === 0 ? (
            <EmptyState icon={<Link2 size={18} />} title="还没有挂载"
              hint="点『新增挂载』把某个本机服务挂到隧道域名下（argo 会同时补一条 ingress 路由）" />
          ) : (
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th>类型</th><th>对象</th><th>隧道</th><th>域名</th>
                    <th>路径</th><th>回源</th><th>同步</th><th className="text-right">分享</th>
                  </tr>
                </thead>
                <tbody>
                  {links.map((l, i) => (
                    <tr key={`${l.kind}-${l.ref}-${l.host}-${i}`}>
                      <td><Badge tone={l.kind === 'local-service' ? 'info' : 'accent'}>{linkKindLabel(l.kind)}</Badge></td>
                      <td className="font-mono text-[11px]">{l.ref || '—'}</td>
                      <td className="font-mono text-[11px]">{l.tunnel || '—'}</td>
                      <td className="font-mono text-[11px]">{l.host || l.domain || '—'}</td>
                      <td className="font-mono text-[11px]">{l.path || '/'}</td>
                      <td className="font-mono text-[11px]">{l.origin?.url || l.service || `127.0.0.1:${l.origin_port}`}</td>
                      <td className="text-[11px] text-muted">{l.synced_domain || l.updated_at || '—'}</td>
                      <td className="text-right">
                        {l.kind === 'kernel-node' ? (
                          <div className="flex flex-wrap justify-end gap-1">
                            <button className="btn-primary btn-sm" title="生成带有效期和次数的分享链接"
                              onClick={() => openLinkShare(l.ref)}>
                              <Share2 size={12} /> 分享
                            </button>
                            <button className="btn-outline btn-sm" title="查看这个节点的客户端配置并复制"
                              onClick={() => void openLinkCfg(l.ref)}>
                              <FileCode2 size={12} /> 配置
                            </button>
                          </div>
                        ) : <span className="text-[11px] text-faint">—</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* ---- 路由表（单条隧道） ---------------------------------------- */}
          <div className="rounded-lg border border-line">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <ListTree size={13} className="text-muted" />
                <span className="text-[12px] font-medium">ingress 路由</span>
                {tunnels.map((t) => (
                  <button key={t.name}
                    className={clsx('btn-sm rounded-md px-2 py-0.5 text-[11px]',
                      String(t.name) === routesTunnel ? 'btn-primary' : 'btn-ghost')}
                    onClick={() => setRoutesTunnel(String(t.name))}>
                    {t.name}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-2 text-[11px] text-faint">
                {routesBusy && <Spinner size={12} />}
                {routes?.ingress_managed && <span>ingress：{routes.ingress_managed}</span>}
                <button className="btn-ghost btn-sm" onClick={() => void loadRoutes(routesTunnel)}>刷新</button>
              </div>
            </div>
            <div className="px-3 py-2">
              {routes && !routes.available ? (
                <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px]">{routes.reason}</div>
              ) : !routes || (routes.routes ?? []).length === 0 ? (
                <div className="py-2 text-[11.5px] text-muted">
                  这条隧道还没有 ingress 路由。quick 隧道只有一个随机域名，没有第二个可挂的域名；
                  要多域名请用 named 隧道。
                </div>
              ) : (
                <table className="table">
                  <thead>
                    <tr><th>域名</th><th>路径</th><th>回源</th><th>更新</th><th /></tr>
                  </thead>
                  <tbody>
                    {(routes.routes ?? []).map((r) => (
                      <tr key={`${r.host}${r.path}`}>
                        <td className="font-mono text-[11px]">{r.host}</td>
                        <td className="font-mono text-[11px]">{r.path || '/'}</td>
                        <td className="font-mono text-[11px]">
                          {r.service || `${r.origin_proto}://${r.origin_host}:${r.origin_port}`}
                        </td>
                        <td className="text-[11px] text-muted">{r.updated_at || '—'}</td>
                        <td className="text-right">
                          <button className="btn-ghost btn-sm tone-danger"
                            onClick={() => run('route.remove', { name: routesTunnel, host: r.host })}>
                            <Trash2 size={12} /> 删除
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      </Card>

      {/* ============================================================ 高级 / 逃生门 */}
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
          <button className="flex items-center gap-1.5 text-[12px] font-medium text-muted"
            onClick={() => setAdvancedOpen((v) => !v)}>
            <ShieldCheck size={14} />
            {advancedOpen ? '收起高级 / 逃生门' : '高级 / 逃生门（原生面板、卸载）'}
            <span className="text-[11px] text-faint">{advancedOpen ? '▾' : '▸'}</span>
          </button>
          <span className="text-[11px] text-faint">
            页面上的按钮都在网页里执行；这里只放"确实要离开网页"的两件事
          </span>
        </div>
        {advancedOpen && (
          <div className="grid gap-2 px-3 pb-3 sm:grid-cols-2">
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">原生面板（逃生门）</div>
              <div className="mt-1 text-[11.5px] leading-relaxed text-muted">
                argo 自带的原生面板。日常不需要它 —— 上面的按钮走的是同一个 kctl 入口。
              </div>
              <button className="btn-outline btn-sm mt-2" onClick={() => run('panel.open')}>
                <ExternalLink size={13} /> 打开原生面板
              </button>
            </div>
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">卸载 Argo</div>
              <div className="mt-1 text-[11.5px] leading-relaxed text-muted">
                停止隧道并删单元/代码；默认保留 /etc/argo 与状态目录（勾选 purge 才一起删）。
              </div>
              <button className="btn-outline btn-sm mt-2" onClick={() => run('argo.uninstall')}>
                <Trash2 size={13} /> 卸载
              </button>
            </div>
          </div>
        )}
      </Card>

      {/* ============================================================ 自愈检查结果 */}
      {health && (
        <Card>
          <CardHeader
            title={<span className="flex items-center gap-2"><Stethoscope size={15} className="text-accent" /> 自愈检查</span>}
            subtitle="kctl health --all：argo 自己逐条探测后给出的判断与处理建议"
            right={<button className="btn-ghost btn-sm" onClick={() => setHealth(null)}>关闭</button>}
          />
          <div className="px-3 pb-3">
            {!health.available ? (
              <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px]">{health.reason}</div>
            ) : (health.tunnels ?? []).length === 0 ? (
              <div className="text-[11.5px] text-muted">没有可检查的隧道。</div>
            ) : (
              <div className="space-y-2">
                {(health.tunnels ?? []).map((h) => (
                  <div key={h.name} className="rounded-lg border border-line px-3 py-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[12px] font-medium">{h.name}</span>
                      <Badge tone={h.running === true ? 'ok' : h.running === false ? 'warn' : 'neutral'} dot>
                        {h.running === true ? '运行中' : h.running === false ? '已停止' : '未知'}
                      </Badge>
                      {h.domain_changed && <Badge tone="info">域名变了</Badge>}
                      {h.restarted && <Badge tone="info">已自动拉起</Badge>}
                      {h.domain && <span className="font-mono text-[11px] text-muted">{h.domain}</span>}
                    </div>
                    {h.actions && (
                      <div className="mt-1 text-[11.5px] leading-relaxed text-muted">建议：{h.actions}</div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </Card>
      )}

      {/* ============================================================ 挂载节点的客户端配置 */}
      <Modal open={!!linkCfg} onClose={() => setLinkCfg(null)}
        title={`客户端配置 · ${linkCfg?.node || ''}`} width="lg"
        footer={<button className="btn-outline" onClick={() => setLinkCfg(null)}>关闭</button>}>
        {linkCfg?.loading ? <LoadingState label="正在读取该节点的客户端配置…" />
          : linkCfg?.error ? (
            <div className="tone-danger tone-panel rounded-md border px-2.5 py-2 text-[11.5px]">
              {linkCfg.error}
            </div>
          ) : linkCfg?.data ? (
            <NodeClientConfig config={linkCfg.data} />
          ) : null}
      </Modal>

      {/* ============================================================ 单节点分享（挂载行） */}
      <NodeShareDialog open={!!shareTarget} onClose={() => setShareTarget(null)}
        project={shareTarget?.project || ''} node={shareTarget?.node}
        label={shareTarget?.node} />

      {/* ============================================================ 日志（最近 20 条） */}
      <Modal open={journalOpen} onClose={() => setJournalOpen(false)} title="Argo 事件日志" width="lg"
        footer={<button className="btn-outline" onClick={() => setJournalOpen(false)}>关闭</button>}>
        <div className="space-y-2">
          <div className="text-[11.5px] text-muted">
            最近 {(ov?.journal ?? []).length} 条（argo 保留最近 {String(ov?.journal_meta?.keep ?? 200)} 条）；
            来源是 argo 自己的 journal，不是 PCC 记的。
          </div>
          {ov?.journal_meta?.available === false ? (
            <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px]">
              {String(ov?.journal_meta?.reason || '日志读不到')}
            </div>
          ) : (ov?.journal ?? []).length === 0 ? (
            <div className="text-[11.5px] text-muted">还没有事件。</div>
          ) : (
            <div className="code-block max-h-[420px] overflow-auto scroll-thin px-3 py-2 text-[11.5px] leading-[1.6]">
              {(ov?.journal ?? []).slice().reverse().map((e, i) => (
                <div key={i} className="whitespace-pre-wrap break-all">
                  <span className="mr-2 text-code-dim">{e.ts || '—'}</span>
                  <span className={clsx('mr-2',
                    e.code && /^(OK|SYNCED|STARTED|RUNNING)$/i.test(e.code)
                      ? 'text-code-ok' : e.code ? 'text-code-err' : 'text-code-meta')}>
                    {e.event || e.code || 'event'}
                  </span>
                  {e.message && <span className="text-code-ink">{e.message}</span>}
                  {e.to && <span className="ml-1 text-code-dim">→ {e.to}</span>}
                </div>
              ))}
            </div>
          )}
        </div>
      </Modal>

      <ActionRunner
        open={Boolean(runner.action)}
        onClose={() => setRunner({ action: null, values: {} })}
        action={runner.action}
        projectId="argo"
        role="server"
        hosts={hosts}
        defaultHostId={hostId}
        initialValues={runner.values}
        onDispatched={(id) => setTaskId(id)}
      />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} onSettled={onSettled} />
    </div>
  )
}
