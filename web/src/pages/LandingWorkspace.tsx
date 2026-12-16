import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRight, Cloud, Download, FileText, Globe, Layers, Play, Plus,
  RefreshCw, ShieldCheck, Square, Trash2, Upload, Waypoints, X,
} from 'lucide-react'
import {
  api, ApiError, fmtBytes, fmtTime,
} from '../lib/api'
import { useStore } from '../lib/store'
import RouteNotice from './RouteNotice'
import {
  Badge, BlankState, Card, CardHeader, Field, IconAction, LoadingState, Modal,
  PageHeader, SectionTitle, Spinner, StatCard, useToast,
} from '../components/ui'

/* ====================================================================== 数据形状
 * 全部来自 `/api/landing/*`（服务端是真源，前端不推导状态）：
 *   status   —— 单例服务的运行态 + 端口回避 + 页面/规则快照；
 *   pages    —— 页面列表（与 status.pages 同源，单独刷新用）；
 *   pages/{name} —— **只读**取某一页的字节（预览 / 「切换默认页」复制内容）；
 *   overview —— 只读 Argo 的 `origin_check`（回源端口 vs 伪装页端口）。
 */
interface LandingOwner { pid: number; comm: string; cmdline: string }

interface LandingPage {
  page: string
  bytes: number
  size?: number
  sha256: string
  mtime: number
  hosts: string[]
  paths: string[]
}

interface LandingHostDir {
  host: string
  files: LandingPage[]
  bytes: number
  index: boolean
}

interface LandingStatus {
  ok: boolean
  running: boolean
  bind: string
  host: string
  port: number
  requested: number
  bound: number
  fallback_used: boolean
  occupied_by: LandingOwner | null
  port_source: 'settings' | 'fallback' | 'ephemeral'
  page_count: number
  requests_total: number
  last_request_at: number
  last_error: string
  autostart: boolean
  reason?: string
  pages: LandingPage[]
  host_dirs: LandingHostDir[]
  routes: Record<string, string>
  paths: Record<string, string>
  templates: string[]
  default_page: string
  /** `_resolve()` 派生：没有 Host 规则时 `/` 实际返回哪一页（index.html / 内置模板） */
  default_effective?: string
  default_source?: 'page' | 'builtin'
  total_bytes: number
  max_file_bytes: number
  max_total_bytes: number
  allowed_ext: string[]
  dir: string
}

interface LandingPageContent {
  ok: boolean
  page: string
  bytes: number
  sha256: string
  mime: string
  text: boolean
  content_b64: string
  content?: string
}

interface ArgoOriginCheck {
  origin_port: number | null
  listening: boolean
  landing_running: boolean
  landing_port: number | null
  mismatch: boolean
  note: string
}

interface ArgoTunnelLite {
  name: string
  mode?: string | null
  domain?: string | null
  state?: string
  hosts?: string[]
  origin?: { port?: number }
  routes?: number
}

interface ArgoOverviewLite {
  ok: boolean
  installed: boolean
  install?: { installed?: boolean; reason?: string }
  tunnels?: ArgoTunnelLite[]
  tunnels_meta?: { available?: boolean; reason?: string }
  links?: Array<{ host?: string; path?: string; origin_port?: number }>
  origin_check?: ArgoOriginCheck
}

interface NodeLite {
  node_key: string
  name: string
  protocol: string | null
  port: number | null
  status?: string | null
}

const SOURCE_LABEL: Record<LandingStatus['port_source'], string> = {
  settings: '首选端口',
  fallback: '自动回避（+1..+9）',
  ephemeral: '系统临时端口',
}

/*: 「谁能用它」能力矩阵 —— 每一行的**证据**来自本任务已核实的原生实现，
 *  不是前端猜测。支持度只有三档：full（可一键挂载）/ partial（能力缺一半）/
 *  none（没有这条路，只能靠 Argo 前置）。 */
type Support = 'full' | 'partial' | 'none'
interface CapabilityRow {
  key: 'xray' | 'argo' | 'hysteria2' | 'sing-box' | 'mihomo'
  label: string
  support: Support
  summary: string
  evidence: string
  /** 一键挂载面板：xray 走 use-for-node；argo 走 attach-tunnel；其余没有可点动作 */
  mount: 'xray' | 'argo' | null
}

const CAPABILITIES: CapabilityRow[] = [
  {
    key: 'xray', label: 'Xray', support: 'full',
    summary: '原生 fallbacks，可回落本机端口',
    evidence: 'conf/lib/node_build.py 里 fallbacks 41 处；dest 可写 127.0.0.1:18080。'
      + '注意：PCC 现在只在建节点时写（use-for-node 对已存在节点回 409，要求重建）。',
    mount: 'xray',
  },
  {
    key: 'argo', label: 'Argo 隧道', support: 'full',
    summary: 'ingress 根路径回源到 landing（默认就是它）',
    evidence: 'kctl route add --host <域名> --origin-port <landing 端口>；'
      + 'PCC 的 attach-tunnel 直接调它，默认回源 127.0.0.1:18080。',
    mount: 'argo',
  },
  {
    key: 'hysteria2', label: 'Hysteria2', support: 'partial',
    summary: '内核还不支持 type:file（现在只能反代外站）',
    evidence: 'hy2-panel-b.sh 的 masquerade 只生成 type: proxy（反代 bing 这类外站）；'
      + '缺 masquerade: type: file，所以暂时不能指向本地伪装页目录，需要内核侧补。',
    mount: null,
  },
  {
    key: 'sing-box', label: 'sing-box', support: 'none',
    summary: '没有 fallbacks，只能靠 Argo 前置',
    evidence: 'inbound 类型里没有 fallbacks 字段（conf 源码搜 fallbacks = 0 处）；'
      + '要伪装只能在前面放 Argo / nginx，由它们回源到本服务。',
    mount: null,
  },
  {
    key: 'mihomo', label: 'Mihomo', support: 'none',
    summary: '没有通用 fallback，只能靠 Argo 前置',
    evidence: '只有 REALITY 的 dest 与 shadow-tls 的 handshake dest，'
      + '那是握手目标不是回退落点；没有通用的 fallback 字段。',
    mount: null,
  },
]

const SUPPORT_BADGE: Record<Support, { tone: 'ok' | 'warn' | 'neutral'; text: string }> = {
  full: { tone: 'ok', text: '可挂载' },
  partial: { tone: 'warn', text: '能力缺一半' },
  none: { tone: 'neutral', text: '没有这条路' },
}

/* ------------------------------------------------------------------ 小工具 */
/** 把 ApiError 的 message/detail **原样**摊开：409 的 rebuild 参数要让人看得到。 */
function errText(e: unknown): string {
  if (e instanceof ApiError) {
    const detail = e.detail == null ? '' : `\n${JSON.stringify(e.detail, null, 2)}`
    return `${e.status} ${e.code}：${e.message}${detail}`
  }
  return e instanceof Error ? e.message : String(e)
}

/** File → base64（走 data URL 再截掉前缀：二进制/文本都安全，不猜编码）。 */
function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const fr = new FileReader()
    fr.onerror = () => reject(new Error(`读取文件失败：${file.name}`))
    fr.onload = () => {
      const s = String(fr.result || '')
      const i = s.indexOf(',')
      resolve(i >= 0 ? s.slice(i + 1) : s)
    }
    fr.readAsDataURL(file)
  })
}

function extOf(name: string): string {
  const i = name.lastIndexOf('.')
  return i >= 0 ? name.slice(i).toLowerCase() : ''
}

export default function LandingWorkspace() {
  const { role } = useStore()
  if (role === 'client') {
    return (
      <RouteNotice title="伪装页仅服务端可用"
        message="伪装页是服务端的公网入口组件；客户端实例没有它。"
        links={[{ to: '/cores', label: '回内核管理' }]} />
    )
  }
  return <LandingWorkspaceView />
}

function LandingWorkspaceView() {
  const { push } = useToast()
  const [st, setSt] = useState<LandingStatus | null>(null)
  const [argo, setArgo] = useState<ArgoOverviewLite | null>(null)
  const [argoErr, setArgoErr] = useState('')
  const [nodes, setNodes] = useState<NodeLite[]>([])
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [portInput, setPortInput] = useState('')
  const [result, setResult] = useState<{ title: string; text: string; bad: boolean } | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const s = await api.get<LandingStatus>('/api/landing/status')
      setSt(s)
      setPortInput(String(s.requested || s.port || ''))
      setErr('')
    } catch (e) {
      // 读不到状态也要把页面画出来（错误块 + 重试），不能白屏/崩掉
      setErr(errText(e))
    } finally {
      setLoading(false)
    }
    // Argo 的 origin_check 是**另一条**读路径：它坏了不影响伪装页本身的读数
    try {
      const a = await api.get<ArgoOverviewLite>('/api/argo/overview')
      setArgo(a)
      setArgoErr('')
    } catch (e) {
      setArgo(null)
      setArgoErr(errText(e))
    }
    try {
      const n = await api.get<{ nodes: NodeLite[] }>(
        '/api/nodes?host_id=local&project_id=xray&role=server')
      setNodes(n.nodes ?? [])
    } catch {
      setNodes([])   // 节点表读不到就只留手填输入框，不编造节点
    }
  }, [])

  useEffect(() => { void load() }, [load])

  /** 所有写动作都走这里：失败把**后端原文**记进结果块，并在右上角给一条 toast。 */
  const run = useCallback(async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label)
    try {
      const out = await fn()
      setResult({ title: `${label} · 成功`, text: JSON.stringify(out, null, 2), bad: false })
      push('ok', `${label}：已完成`)
      await load()
      return out
    } catch (e) {
      const text = errText(e)
      setResult({ title: `${label} · 失败（后端原文）`, text, bad: true })
      push('err', `${label}：${e instanceof Error ? e.message : String(e)}`)
      return null
    } finally {
      setBusy('')
    }
  }, [load, push])

  const start = () => run('启动伪装页', () =>
    api.post('/api/landing/start', portInput ? { port: Number(portInput) } : {}))
  const stop = () => run('停止伪装页', () => api.post('/api/landing/stop', {}))
  const setPort = (port: number) => run(`换端口到 ${port}`, () =>
    api.post('/api/landing/port', { port }))

  if (loading && !st) return <LoadingState label="正在读取伪装页状态…" />

  return (
    <div className="space-y-5 fade-in-150">
      <PageHeader
        title="伪装页"
        subtitle="PCC 自己的单例静态服务：只听 127.0.0.1，被扫描时看到的就是这里的一个普通网站"
        badge={<Badge tone={st?.running ? 'ok' : 'neutral'} dot>
          {st ? (st.running ? '运行中' : '未启动') : '未知'}
        </Badge>}
        actions={
          <>
            <Link to="/settings" className="btn-ghost btn-sm" title="设置页保留了换端口的简版入口">
              设置里的入口
            </Link>
            <button className="btn-outline btn-sm" onClick={() => void load()} disabled={busy !== ''}>
              <RefreshCw size={13} className={loading ? 'animate-spin' : undefined} /> 刷新
            </button>
          </>
        }
      />

      {err && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">
          <AlertTriangle size={12} className="mr-1 inline" />
          状态读取失败：{err}
          <button className="btn-ghost btn-sm ml-2" onClick={() => void load()}>重试</button>
        </div>
      )}

      {!st ? (
        <Card>
          <BlankState icon={<Globe size={18} />} title="现在读不到伪装页状态"
            reason={err || '后端没有返回 /api/landing/status'}
            next="点上面的「重试」；如果一直失败，去「活动与日志」看后端报了什么。" />
        </Card>
      ) : (
        <>
          <StatusBlock st={st} busy={busy} portInput={portInput}
            onPortInput={setPortInput} onStart={() => void start()}
            onStop={() => void stop()} onSetPort={(p) => void setPort(p)} />
          <OriginCheckBlock st={st} argo={argo} argoErr={argoErr} busy={busy}
            onSetPort={(p) => void setPort(p)}
            onAttach={(host, tunnel) => run(`把 Argo 入口指到 ${st.port}`, () =>
              api.post('/api/landing/attach-tunnel', { host, tunnel }))} />
          <PagesBlock st={st} busy={busy} run={run} push={push} onReload={load} />
          <BindingsBlock st={st} busy={busy} run={run} />
          <CapabilityBlock st={st} nodes={nodes} busy={busy} run={run} />
          {result && (
            <Card>
              <CardHeader title="最近一次动作结果（后端原文）" icon={<FileText size={13} />}
                dense
                right={<button className="btn-ghost btn-sm" onClick={() => setResult(null)}
                  title="收起"><X size={12} /> 收起</button>} />
              <div className={clsx('px-4 pb-3 text-[11px]',
                result.bad ? 'text-danger' : 'text-muted')}>
                <div className="mb-1 font-medium">{result.title}</div>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-md bg-elevated p-2 font-mono text-[10.5px]">
                  {result.text}
                </pre>
              </div>
            </Card>
          )}
        </>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ ① 状态与端口 */
function StatusBlock({ st, busy, portInput, onPortInput, onStart, onStop, onSetPort }: {
  st: LandingStatus
  busy: string
  portInput: string
  onPortInput: (v: string) => void
  onStart: () => void
  onStop: () => void
  onSetPort: (port: number) => void
}) {
  const who = st.occupied_by
    ? `${st.occupied_by.comm || '未知进程'}${st.occupied_by.pid ? `(pid ${st.occupied_by.pid})` : ''}`
    : ''
  return (
    <section className="space-y-3">
      <SectionTitle help={{
        what: '这个服务是 PCC 自己的子进程，不是代理内核，没有 kctl；单例、只绑 127.0.0.1，'
          + '被占用时自动在 +1..+9 里回避。多个域名/多个节点共用它，靠 Host 或路径前缀选页面。',
        when: '端口一定要和 Argo 的回源口对上，否则公网域名会 502。',
      }}>
        状态与端口
      </SectionTitle>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="服务状态" icon={<Globe size={14} />}
          value={st.running ? '运行中' : '未启动'}
          sub={st.running ? `监听 ${st.bind}` : (st.reason || `首选端口 ${st.requested}`)} />
        <StatCard label="当前端口" value={st.port} icon={<Waypoints size={14} />}
          sub={`${SOURCE_LABEL[st.port_source]}${st.fallback_used ? ` · ${st.requested} 被占` : ''}`} />
        <StatCard label="页面" value={st.page_count} unit="个" icon={<Layers size={14} />}
          sub={`共 ${fmtBytes(st.total_bytes)} / 上限 ${fmtBytes(st.max_total_bytes)}`} />
        <StatCard label="累计请求" value={st.requests_total} icon={<ArrowRight size={14} />}
          sub={st.last_request_at ? `最后一次 ${fmtTime(st.last_request_at)}` : '还没有访问'} />
      </div>

      <Card>
        <CardHeader title="端口与启停" icon={<Play size={13} />} dense
          subtitle="端口不写死：先探测占用再写，服务在跑就当场切过去" />
        <div className="space-y-3 px-4 py-3 text-[12px]">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-muted">
            <span>实际监听 <b className="font-mono text-ink">{st.bind}</b></span>
            <span>你设的 {st.requested}</span>
            <span title="settings=首选即命中 / fallback=+1..+9 回避 / ephemeral=系统临时端口">
              来源 {SOURCE_LABEL[st.port_source]}
            </span>
            <span>自动拉起 {st.autostart ? '已开启' : '未开启'}</span>
          </div>
          {st.fallback_used && (
            <div className="rounded-md border border-warn/25 bg-warn-soft px-2 py-1.5 text-[11px] text-warn">
              <AlertTriangle size={11} className="mr-1 inline" />
              首选端口 {st.requested} 被 {who || '其他进程'} 占用，已自动回避到 {st.bind}。
              回退不会写回设置，所以 Argo 的回源口仍指向 {st.requested} —— 两边要一起看。
            </div>
          )}
          {st.last_error && (
            <div className="rounded-md border border-danger/25 bg-danger-soft px-2 py-1.5 text-[11px] text-danger">
              <AlertTriangle size={11} className="mr-1 inline" />
              最近一次错误：{st.last_error}
            </div>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <button className="btn-primary btn-sm" disabled={busy !== '' || st.running}
              onClick={onStart} title="单例；已经在跑时启动是幂等的">
              <Play size={12} /> 启动
            </button>
            <button className="btn-outline btn-sm" disabled={busy !== '' || !st.running}
              onClick={onStop} title="停止服务会关掉自动拉起">
              <Square size={12} /> 停止
            </button>
            <Field label="换端口">
              <div className="flex items-center gap-2">
                <input className="input w-28" inputMode="numeric" value={portInput}
                  onChange={(e) => onPortInput(e.target.value.replace(/[^0-9]/g, ''))}
                  placeholder="18080" />
                <button className="btn-outline btn-sm" disabled={busy !== ''}
                  onClick={() => {
                    const n = Number(portInput)
                    if (Number.isInteger(n) && n >= 1024 && n <= 65535) onSetPort(n)
                  }}>
                  应用端口
                </button>
              </div>
            </Field>
          </div>
          <div className="text-[10.5px] leading-relaxed text-faint">
            这个端口就是 Argo 的回源口（默认 127.0.0.1:18080）。
            换端口后请同步改 Argo 的 origin，否则公网域名会 502。
          </div>
        </div>
      </Card>
    </section>
  )
}

/* ------------------------------------------------------------------ ② 与 Argo 回源端口联动 */
function OriginCheckBlock({ st, argo, argoErr, busy, onSetPort, onAttach }: {
  st: LandingStatus
  argo: ArgoOverviewLite | null
  argoErr: string
  busy: string
  onSetPort: (port: number) => void
  onAttach: (host: string, tunnel: string) => Promise<unknown>
}) {
  const check = argo?.origin_check
  const tunnels = argo?.tunnels ?? []
  const firstTunnel = tunnels[0]
  const hostChoices = useMemo(() => {
    const set = new Set<string>()
    for (const t of tunnels) {
      if (t.domain) set.add(t.domain)
      for (const h of t.hosts ?? []) set.add(h)
    }
    for (const l of argo?.links ?? []) if (l.host) set.add(l.host)
    return [...set]
  }, [argo, tunnels])
  const [host, setHost] = useState('')
  const [tunnelName, setTunnelName] = useState(firstTunnel?.name || 'default')
  useEffect(() => {
    if (!host && hostChoices.length) setHost(hostChoices[0])
  }, [host, hostChoices])
  useEffect(() => {
    if (firstTunnel?.name) setTunnelName((v) => v || firstTunnel.name || 'default')
  }, [firstTunnel])

  return (
    <section className="space-y-3">
      <SectionTitle
        right={<Link to="/cores/argo" className="btn-ghost btn-sm">
          去 Argo 工作区 <ArrowRight size={13} />
        </Link>}
        help={{
          what: 'Argo 的 ingress 把公网域名的根路径回源到本机某个端口；默认就是这个伪装页的端口。'
            + '这里直接显示 Argo 侧上报的回源端口与本服务端口的对照。',
          when: '两边不一致时公网域名会 502，而 Argo 自己仍显示"运行中"。',
        }}>
        与 Argo 回源端口（origin_check）
      </SectionTitle>
      <Card>
        {argoErr && (
          <div className="px-4 py-3 text-[11.5px] text-danger">
            读不到 Argo 读数：{argoErr}（伪装页本身不受影响）
          </div>
        )}
        {!argo && !argoErr && <LoadingState compact label="正在读取 Argo 的 origin_check…" />}
        {argo && !argo.installed && (
          <div className="px-4 py-3 text-[11.5px] text-muted">
            {argo.install?.reason || '这台机器没有安装 Argo'}：没有隧道就没有回源端口，
            未匹配的请求会落在本机（127.0.0.1:{st.port}）。
          </div>
        )}
        {argo?.installed && !check && (
          <div className="px-4 py-3 text-[11.5px] text-muted">
            Argo 读数里没有 origin_check（{argo.tunnels_meta?.reason || '没有隧道'}）。
          </div>
        )}
        {check && (
          <div className="space-y-3 px-4 py-3 text-[12px]">
            <div className="flex flex-wrap items-center gap-2">
              {!check.mismatch && check.listening ? (
                <Badge tone="ok" dot>已对齐</Badge>
              ) : (
                <Badge tone="warn" dot>端口错位</Badge>
              )}
              <span className="text-muted">
                Argo 回源 <b className="font-mono text-ink">{check.origin_port ?? '—'}</b>
              </span>
              <span className="text-faint">·</span>
              <span className="text-muted">
                伪装页 <b className="font-mono text-ink">{check.landing_port ?? '—'}</b>
                （{check.landing_running ? '运行中' : '未启动'}）
              </span>
              <span className="text-faint">·</span>
              <span className={check.listening ? 'text-ok' : 'text-danger'}>
                127.0.0.1:{check.origin_port ?? '—'} {check.listening ? '有服务在听' : '没有服务在听'}
              </span>
            </div>
            {check.note && (
              <div className={clsx('rounded-md border px-2 py-1.5 text-[11px] leading-relaxed',
                check.mismatch
                  ? 'border-warn/25 bg-warn-soft text-warn'
                  : 'border-danger/25 bg-danger-soft text-danger')}>
                <AlertTriangle size={11} className="mr-1 inline" />
                {check.note}
              </div>
            )}
            {check.mismatch && (
              <div className="rounded-md border border-line bg-elevated px-2.5 py-2">
                <div className="text-[11px] font-medium">两种修法（都不会自动改，点哪个就执行哪个）</div>
                <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px]">
                  <button className="btn-outline btn-sm" disabled={busy !== ''}
                    onClick={() => onSetPort(Number(check.origin_port))}
                    title={`POST /api/landing/port {port: ${check.origin_port}}`}>
                    把伪装页换到 {check.origin_port}
                  </button>
                  <span className="text-faint">或</span>
                  <input className="input w-56" value={host} list="landing-argo-hosts"
                    onChange={(e) => setHost(e.target.value)}
                    placeholder="要挂的域名（如 tunnel.example.com）" />
                  <datalist id="landing-argo-hosts">
                    {hostChoices.map((h) => <option key={h} value={h} />)}
                  </datalist>
                  <input className="input w-28" value={tunnelName}
                    onChange={(e) => setTunnelName(e.target.value)} placeholder="隧道名" />
                  <button className="btn-outline btn-sm" disabled={busy !== ''}
                    onClick={() => void onAttach(host.trim(), tunnelName.trim())}
                    title="POST /api/landing/attach-tunnel：给这个域名的根路径写 ingress，回源到伪装页实际端口">
                    把 Argo origin 指到 {check.landing_port}
                  </button>
                </div>
                <div className="mt-1.5 text-[10.5px] leading-relaxed text-faint">
                  「指到」这条做的是：给指定域名的根路径写一条 ingress，回源到伪装页实际端口
                  （不笔记本 18080）。隧道级 ORIGIN_PORT 要改的话，去 Argo 工作区用「启动隧道 · port」。
                </div>
              </div>
            )}
          </div>
        )}
      </Card>
    </section>
  )
}

/* ------------------------------------------------------------------ ③ 页面管理 */
function PagesBlock({ st, busy, run, push, onReload }: {
  st: LandingStatus
  busy: string
  run: (label: string, fn: () => Promise<unknown>) => Promise<unknown>
  push: (k: 'ok' | 'err' | 'warn' | 'info', m: string) => void
  /** 上传/切默认页之后重读整页（这些动作不是单条 API 的"结果"，不占动作结果块） */
  onReload: () => Promise<void>
}) {
  const fileRef = useRef<HTMLInputElement | null>(null)
  const [urlInput, setUrlInput] = useState('')
  const [urlName, setUrlName] = useState('')
  const [tpl, setTpl] = useState(st.templates[0] || 'default')
  const [tplName, setTplName] = useState('')
  const [preview, setPreview] = useState<LandingPageContent | null>(null)
  const [uploading, setUploading] = useState(false)

  const upload = async (files: FileList | null) => {
    if (!files || !files.length) return
    setUploading(true)
    const done: string[] = []
    const skipped: string[] = []
    try {
      for (const f of Array.from(files)) {
        const ext = extOf(f.name)
        if (!st.allowed_ext.includes(ext)) {
          skipped.push(`${f.name}（后缀 ${ext || '无'} 不在白名单 ${st.allowed_ext.join('/')} 里）`)
          continue
        }
        try {
          const b64 = await fileToBase64(f)
          await api.post('/api/landing/pages', { name: f.name, content_b64: b64 })
          done.push(f.name)
        } catch (e) {
          skipped.push(`${f.name}（${e instanceof Error ? e.message : String(e)}）`)
        }
      }
    } finally {
      setUploading(false)
      if (fileRef.current) fileRef.current.value = ''
    }
    if (done.length) push('ok', `已上传 ${done.length} 个页面：${done.join('、')}`)
    if (skipped.length) push('err', `没传上去：${skipped.join('；')}`)
    await onReload()
  }

  const switchDefault = async (name: string) => {
    if (name === 'index.html') return
    const ok = window.confirm(
      `把「${name}」设为默认页？\n\n`
      + `做法是把它的内容复制成 index.html（根路径 / 返回这一页）。`
      + `\n现有的 index.html 会被覆盖，其他页面不受影响。`)
    if (!ok) return
    setUploading(true)
    try {
      const doc = await api.get<LandingPageContent>(
        `/api/landing/pages/${encodeURIComponent(name)}`)
      await api.post('/api/landing/pages', { name: 'index.html', content_b64: doc.content_b64 })
      push('ok', `根路径 / 现在返回 ${name}（已复制为 index.html）`)
    } catch (e) {
      push('err', `切换默认页失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setUploading(false)
    }
    await onReload()
  }

  const del = async (name: string) => {
    if (!window.confirm(`删除页面「${name}」？绑在它上面的 Host / 路径规则会一起删掉。`)) return
    await run(`删除页面 ${name}`, () =>
      api.del(`/api/landing/pages/${encodeURIComponent(name)}`))
  }

  const restoreBuiltin = async () => {
    if (!window.confirm('删除 index.html，让根路径回落到内置默认模板？')) return
    await run('删除 index.html（恢复内置默认页）', () =>
      api.del('/api/landing/pages/index.html'))
  }

  return (
    <section className="space-y-3">
      <SectionTitle help={{
        what: '这里放的就是"伪装成了什么网站"：每个页面是一个单层静态文件（后缀白名单内，单文件 '
          + `${fmtBytes(st.max_file_bytes)}，总量 ${fmtBytes(st.max_total_bytes)}）。`,
        when: '「设为默认」= 把该页内容复制成 index.html，根路径 / 就会返回它。',
      }}>
        页面管理
      </SectionTitle>
      <Card>
        <CardHeader title="上传 / 抓取 / 模板" icon={<Upload size={13} />} dense
          subtitle="上传支持多选；二进制用 base64 直传（不猜编码），从 URL 抓取只收 https 公网地址" />
        <div className="space-y-3 px-4 py-3 text-[12px]">
          <div className="flex flex-wrap items-end gap-2">
            <Field label="上传网页文件（可多选）"
              hint={`允许的后缀：${st.allowed_ext.join(' / ')}`}>
              <input ref={fileRef} type="file" multiple
                accept={st.allowed_ext.join(',')}
                className="block w-full max-w-sm text-[11px] text-muted
                  file:mr-2 file:rounded-md file:border file:border-line file:bg-elevated
                  file:px-2.5 file:py-1 file:text-[11px] file:text-ink"
                onChange={(e) => void upload(e.target.files)} />
            </Field>
            {uploading && <span className="flex items-center gap-1.5 text-[11px] text-muted">
              <Spinner size={13} /> 正在读写页面…
            </span>}
          </div>

          <div className="flex flex-wrap items-end gap-2">
            <Field label="从 URL 抓取（https）" hint="服务端主动出网，按 SSRF 防：只收公网 https，最多 3 跳重定向">
              <input className="input w-72" value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                placeholder="https://example.com/index.html" />
            </Field>
            <Field label="存成页面名（可空）">
              <input className="input w-40" value={urlName}
                onChange={(e) => setUrlName(e.target.value)} placeholder="自动命名" />
            </Field>
            <button className="btn-outline btn-sm" disabled={busy !== '' || !urlInput.trim()}
              onClick={() => void run('从 URL 抓取页面', () =>
                api.post('/api/landing/pages/fetch', { url: urlInput.trim(), name: urlName.trim() }))}>
              <Download size={12} /> 抓取
            </button>
          </div>

          <div className="flex flex-wrap items-end gap-2">
            <Field label="内置模板">
              <select className="input w-32" value={tpl} onChange={(e) => setTpl(e.target.value)}>
                {st.templates.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </Field>
            <Field label="新页面名">
              <input className="input w-40" value={tplName}
                onChange={(e) => setTplName(e.target.value)}
                placeholder={`${tpl}.html`} />
            </Field>
            <button className="btn-outline btn-sm" disabled={busy !== ''}
              onClick={() => void run(`复制模板 ${tpl}`, () =>
                api.post('/api/landing/pages',
                  { name: (tplName.trim() || `${tpl}.html`), template: tpl }))}>
              <Plus size={12} /> 复制为页面
            </button>
          </div>
        </div>

        <div className="border-t border-line">
          <div className="flex flex-wrap items-center gap-2 px-4 py-2 text-[11px] text-muted">
            <span>默认页：</span>
            <b className="font-mono text-ink">{st.default_effective || st.default_page}</b>
            <span className="text-faint">
              {st.default_source === 'page'
                ? '（根路径 / 由 index.html 提供）'
                : '（没有 index.html，根路径回落到内置模板）'}
            </span>
            {st.default_source === 'page' && (
              <button className="btn-ghost btn-sm ml-auto" disabled={busy !== ''}
                onClick={() => void restoreBuiltin()}>
                删除 index.html（恢复内置默认页）
              </button>
            )}
          </div>
          {st.pages.length === 0 ? (
            <BlankState compact icon={<Layers size={18} />} title="还没有页面"
              reason="这个服务现在只会返回内置默认模板，所以扫描者看到的是「正在搭建」的占位页。"
              next="上传一个 .html，或从 URL 抓取一个网页，再把它设为默认。" />
          ) : (
            <div className="divide-y divide-line">
              {st.pages.map((p) => {
                const isDefault = p.page === (st.default_effective || '')
                  && st.default_source === 'page'
                return (
                  <div key={p.page} className="flex flex-wrap items-center gap-2 px-4 py-2 text-[11.5px]">
                    <FileText size={12} className="shrink-0 text-faint" />
                    <b className="font-mono">{p.page}</b>
                    {isDefault && <Badge tone="accent">默认页</Badge>}
                    <span className="text-faint">{fmtBytes(p.bytes)}</span>
                    <span className="min-w-0 truncate font-mono text-[10px] text-faint"
                      title={p.sha256}>{p.sha256.slice(0, 10)}…</span>
                    {p.hosts.length > 0 && (
                      <span className="truncate text-[10.5px] text-muted"
                        title={p.hosts.join(', ')}>Host: {p.hosts.join(', ')}</span>
                    )}
                    {p.paths.length > 0 && (
                      <span className="truncate text-[10.5px] text-muted"
                        title={p.paths.join(', ')}>路径: {p.paths.join(', ')}</span>
                    )}
                    <div className="ml-auto flex items-center gap-1">
                      <button className="btn-ghost btn-sm" disabled={busy !== ''}
                        title="只读预览这一页的内容（GET /api/landing/pages/{name}）"
                        onClick={() => void api.get<LandingPageContent>(
                          `/api/landing/pages/${encodeURIComponent(p.page)}`)
                          .then(setPreview)
                          .catch((e) => push('err', `预览失败：${errText(e)}`))}>
                        预览
                      </button>
                      {p.page !== 'index.html' && (
                        <button className="btn-ghost btn-sm" disabled={busy !== '' || uploading}
                          title="把这一页的内容复制成 index.html（根路径返回它）"
                          onClick={() => void switchDefault(p.page)}>
                          设为默认
                        </button>
                      )}
                      <IconAction title={`删除 ${p.page}`} danger disabled={busy !== ''}
                        onClick={() => void del(p.page)}>
                        <Trash2 size={13} />
                      </IconAction>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </Card>

      {st.host_dirs.length > 0 && (
        <Card>
          <CardHeader title="按目录约定的 Host 页面" icon={<Layers size={13} />} dense
            subtitle="landing/<host>/ 里直接丢文件也能按域名分流（不经过规则表）" />
          <div className="divide-y divide-line">
            {st.host_dirs.map((h) => (
              <div key={h.host} className="flex items-center gap-2 px-4 py-2 text-[11.5px]">
                <b className="font-mono">{h.host}</b>
                <span className="text-faint">{h.files.length} 个文件 · {fmtBytes(h.bytes)}</span>
                <span className="text-faint">{h.index ? '有 index.html' : '没有 index.html'}</span>
              </div>
            ))}
          </div>
        </Card>
      )}

      <Modal open={!!preview} onClose={() => setPreview(null)}
        title={preview ? `预览 ${preview.page}（只读）` : '预览'} width="lg"
        footer={<button className="btn-outline btn-sm" onClick={() => setPreview(null)}>关闭</button>}>
        {preview && (
          preview.text
            ? <iframe title={preview.page} sandbox="" className="h-[60vh] w-full rounded-md border border-line"
                srcDoc={preview.content || ''} />
            : <div className="text-[12px] text-muted">
                这是二进制页面（{preview.mime}，{fmtBytes(preview.bytes)}），没有可预览的文本。
              </div>
        )}
      </Modal>
    </section>
  )
}

/* ------------------------------------------------------------------ ④ Host → 页面规则 */
function BindingsBlock({ st, busy, run }: {
  st: LandingStatus
  busy: string
  run: (label: string, fn: () => Promise<unknown>) => Promise<unknown>
}) {
  const [kind, setKind] = useState<'host' | 'path'>('host')
  const [key, setKey] = useState('')
  const [page, setPage] = useState('')
  const hostRows = Object.entries(st.routes)
  const pathRows = Object.entries(st.paths)
  const pageNames = st.pages.map((p) => p.page)

  const bind = () => {
    const k = key.trim()
    if (!k) return
    const body = kind === 'host' ? { host: k, page } : { path: k, page }
    return run(kind === 'host' ? `绑定 Host ${k}` : `绑定路径 ${k}`, () =>
      api.post('/api/landing/bind', body))
  }
  const unbind = (rowKind: 'host' | 'path', k: string) => {
    const body = rowKind === 'host' ? { host: k, page: '' } : { path: k, page: '' }
    return run(`解绑 ${rowKind === 'host' ? 'Host' : '路径'} ${k}`, () =>
      api.post('/api/landing/bind', body))
  }

  return (
    <section className="space-y-3">
      <SectionTitle help={{
        what: '一个服务、多页面：同一个端口上，按请求的 Host 头或路径前缀决定返回哪个页面。'
          + '同一个键重复绑 = 换页（不会重启服务）。',
        when: 'Host 规则优先于扁平 index.html；没有匹配的请求才回默认页。',
      }}>
        Host → 页面规则
      </SectionTitle>
      <Card>
        <CardHeader title="新增 / 更新绑定" icon={<Waypoints size={13} />} dense
          subtitle="Host 可带 *. 前缀（*.example.com）；路径以 / 开头，最长前缀优先" />
        <div className="flex flex-wrap items-end gap-2 px-4 py-3 text-[12px]">
          <Field label="类型">
            <select className="input w-24" value={kind}
              onChange={(e) => setKind(e.target.value as 'host' | 'path')}>
              <option value="host">Host</option>
              <option value="path">路径</option>
            </select>
          </Field>
          <Field label={kind === 'host' ? '域名' : '路径前缀'}>
            <input className="input w-60" value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder={kind === 'host' ? 'www.example.com' : '/promo'} />
          </Field>
          <Field label="页面">
            <select className="input w-48" value={page} onChange={(e) => setPage(e.target.value)}>
              <option value="">（选一个页面）</option>
              {pageNames.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
          </Field>
          <button className="btn-primary btn-sm" disabled={busy !== '' || !key.trim() || !page}
            onClick={() => void bind()}>
            <Plus size={12} /> 新增 / 更新
          </button>
        </div>

        <div className="border-t border-line">
          {hostRows.length === 0 && pathRows.length === 0 ? (
            <BlankState compact icon={<Waypoints size={18} />} title="还没有 Host / 路径规则"
              reason="所有请求都会落到默认页（index.html 或内置模板）。"
              next="给一个域名绑一页，扫描者访问这个域名时就会看到它。" />
          ) : (
            <div className="divide-y divide-line">
              {hostRows.map(([h, p]) => (
                <div key={`h-${h}`} className="flex items-center gap-2 px-4 py-2 text-[11.5px]">
                  <Badge tone="info">Host</Badge>
                  <b className="font-mono">{h}</b>
                  <ArrowRight size={11} className="text-faint" />
                  <span className="font-mono">{p}</span>
                  <IconAction className="ml-auto" title={`解绑 ${h}`} danger disabled={busy !== ''}
                    onClick={() => void unbind('host', h)}>
                    <Trash2 size={13} />
                  </IconAction>
                </div>
              ))}
              {pathRows.map(([path, p]) => (
                <div key={`p-${path}`} className="flex items-center gap-2 px-4 py-2 text-[11.5px]">
                  <Badge tone="neutral">路径</Badge>
                  <b className="font-mono">{path}</b>
                  <ArrowRight size={11} className="text-faint" />
                  <span className="font-mono">{p}</span>
                  <IconAction className="ml-auto" title={`解绑 ${path}`} danger disabled={busy !== ''}
                    onClick={() => void unbind('path', path)}>
                    <Trash2 size={13} />
                  </IconAction>
                </div>
              ))}
            </div>
          )}
        </div>
      </Card>
    </section>
  )
}

/* ------------------------------------------------------------------ ⑤ 谁能用它 + 一键挂载 */
function CapabilityBlock({ st, nodes, busy, run }: {
  st: LandingStatus
  nodes: NodeLite[]
  busy: string
  run: (label: string, fn: () => Promise<unknown>) => Promise<unknown>
}) {
  const [node, setNode] = useState('')
  const [nodePage, setNodePage] = useState('')
  const [nodeHosts, setNodeHosts] = useState('')
  const [argohost, setArgoHost] = useState('')
  const [tunnel, setTunnel] = useState('default')

  const mountNode = () => run(`给 xray 节点 ${node} 挂回退`, async () => {
    const hosts = nodeHosts.split(',').map((s) => s.trim()).filter(Boolean)
    return api.post('/api/landing/use-for-node', {
      project: 'xray', node: node.trim(), page: nodePage,
      ...(hosts.length ? { hosts } : {}),
    })
  })
  const mountArgo = () => run(`给 Argo 域名 ${argohost} 挂根路径`, () =>
    api.post('/api/landing/attach-tunnel', { host: argohost.trim(), tunnel: tunnel.trim() }))

  return (
    <section className="space-y-3">
      <SectionTitle help={{
        what: '「伪装页」不是页面本身，而是回退落点：内核或入口把非代理流量回退到本机这个静态服务。'
          + '这一块逐个内核说明它们各自有没有这条路，以及能不能一键挂上。',
        risk: 'xray 的 fallbacks 只能在建节点时写入；已存在的节点改不了，接口会如实回 409。',
      }}>
        谁能用它（能力矩阵 + 一键挂载）
      </SectionTitle>
      <Card>
        <CardHeader title="能力矩阵" icon={<ShieldCheck size={13} />} dense
          subtitle="四内核 + Argo 逐条核实（证据写在每行下面）" />
        <div className="divide-y divide-line">
          {CAPABILITIES.map((row) => {
            const badge = SUPPORT_BADGE[row.support]
            return (
              <div key={row.key} className="px-4 py-2.5">
                <div className="flex flex-wrap items-center gap-2 text-[12px]">
                  <b className="w-24 shrink-0">{row.label}</b>
                  <Badge tone={badge.tone} dot>{badge.text}</Badge>
                  <span className="text-muted">{row.summary}</span>
                  {row.mount && (
                    <span className="ml-auto text-[10.5px] text-accent-ink">
                      见下面的一键挂载 ↓
                    </span>
                  )}
                </div>
                <div className="mt-1 pl-0 text-[10.5px] leading-relaxed text-faint sm:pl-24">
                  {row.evidence}
                </div>
              </div>
            )
          })}
        </div>
      </Card>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="给 Xray 节点挂回退（fallbacks → 本服务）"
            icon={<Waypoints size={13} />} dense
            subtitle="use-for-node：先确保服务在跑，再登记 Host→页面规则" />
          <div className="space-y-2 px-4 py-3 text-[12px]">
            <div className="rounded-md border border-warn/25 bg-warn-soft px-2 py-1.5 text-[10.5px] leading-relaxed text-warn">
              <AlertTriangle size={11} className="mr-1 inline" />
              已有节点需要重建：xray 的 fallbacks 只在建节点时写进片段，节点存在时接口会回
              409 recreate_required，并把重建要带的 fallback_dest 原样给你。
            </div>
            <Field label="节点（tag / 名称，也是内核看到的值）">
              <input className="input w-full" list="landing-xray-nodes" value={node}
                onChange={(e) => setNode(e.target.value)}
                placeholder={nodes[0]?.name || 'REALITY-01'} />
              <datalist id="landing-xray-nodes">
                {nodes.map((n) => (
                  <React.Fragment key={n.node_key || n.name}>
                    <option value={n.name}>{n.protocol || ''} :{n.port ?? '—'}</option>
                    <option value={n.node_key} />
                  </React.Fragment>
                ))}
              </datalist>
            </Field>
            <div className="flex flex-wrap items-end gap-2">
              <Field label="同时绑一页（可选）">
                <select className="input w-40" value={nodePage}
                  onChange={(e) => setNodePage(e.target.value)}>
                  <option value="">（不绑）</option>
                  {st.pages.map((p) => <option key={p.page} value={p.page}>{p.page}</option>)}
                </select>
              </Field>
              <Field label="Host（可选，逗号分隔）">
                <input className="input w-52" value={nodeHosts}
                  onChange={(e) => setNodeHosts(e.target.value)}
                  placeholder="node.example.com" />
              </Field>
            </div>
            <button className="btn-primary btn-sm" disabled={busy !== '' || !node.trim()}
              onClick={() => void mountNode()}>
              挂到本服务（{st.bind}）
            </button>
          </div>
        </Card>

        <Card>
          <CardHeader title="给 Argo 挂根路径（ingress → 本服务）"
            icon={<Cloud size={13} />} dense
            subtitle="attach-tunnel：用本服务实际端口，不笔记本 18080" />
          <div className="space-y-2 px-4 py-3 text-[12px]">
            <div className="rounded-md border border-line bg-elevated px-2 py-1.5 text-[10.5px] leading-relaxed text-muted">
              Argo 的 ingress 根路径默认就回源到这里。重复绑同域名 = 覆盖写（幂等），
              接口会回旧的 origin（replaced）。
            </div>
            <Field label="域名（不要带协议/端口/路径）">
              <input className="input w-full" value={argohost}
                onChange={(e) => setArgoHost(e.target.value)}
                placeholder="tunnel.example.com" />
            </Field>
            <Field label="隧道名">
              <input className="input w-40" value={tunnel}
                onChange={(e) => setTunnel(e.target.value)} placeholder="default" />
            </Field>
            <button className="btn-primary btn-sm" disabled={busy !== '' || !argohost.trim()}
              onClick={() => void mountArgo()}>
              挂 Argo 根路径（{st.bind}）
            </button>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="Hysteria2 / sing-box / Mihomo 为什么点不了"
          icon={<AlertTriangle size={13} />} dense
          subtitle="没有对应动作就不给按钮（不做假功能）" />
        <div className="space-y-1.5 px-4 py-3 text-[11px] leading-relaxed text-muted">
          <div><b>Hysteria2</b>：内核还不支持 <code>masquerade: type: file</code>，
            现在的 masquerade 只能 <code>type: proxy</code> 反代外站 —— 所以它的"伪装页"只能是外站，
            不是本地这个服务。要补的是内核侧（P1-1）。</div>
          <div><b>sing-box</b>：没有 fallbacks 字段，无 fallback，只能靠 Argo 前置回源。</div>
          <div><b>Mihomo</b>：没有通用 fallback（REALITY 的 dest 是握手目标，不是落点），
            同样只能靠 Argo 前置。</div>
        </div>
      </Card>
    </section>
  )
}
