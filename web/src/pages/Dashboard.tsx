import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, AlertTriangle, ArrowDown, ArrowUp, Boxes, ChevronRight, Cloud, Cpu, Globe,
  HardDrive, Link2, MemoryStick, RefreshCw, Rocket, Share2, Timer, TerminalSquare,
} from 'lucide-react'
import {
  api, fmtBytes, fmtDuration, fmtTime, KERNEL_LABEL, STATE_LABEL,
  type Dashboard as DashboardData, type DashboardCore, type TunnelStatus,
} from '../lib/api'
import { shortVersion } from '../lib/coreCards'
import { categoryCounts } from '../lib/coreCards'
import type { CoreCategory, CoreState } from '../lib/api'
import { useStore } from '../lib/store'
import { onCoresChanged } from '../lib/nodesChanged'
import {
  Badge, BlankState, Card, CardHeader, LoadingState, PageHeader, ProjectMark, SectionTitle,
  Spinner, StatCard, StatusPill,
} from '../components/ui'
import { AsyncButton } from '../components/AsyncButton'
import { DashboardSkeleton } from '../components/Skeleton'

interface ActivityItem {
  kind: 'task' | 'audit'
  id: string
  ts: number
  tone: 'ok' | 'err' | 'warn' | 'info'
  title: string
  subtitle: string
  detail: string
  actor: string
  action: string
  state: string
  project_id: string
  role: string
}

/** 三个完整管理的内核；HY2 只读（产品决策） */
const MANAGED = ['xray', 'mihomo', 'sing-box'] as const
/** HY2：单协议内核（2026-12-05 解除只读后不再是"只读"，但也没有客户端订阅） */
const SINGLE_PROTOCOL = 'hysteria2'

/** 用量卡（读 /api/traffic）：有真实数据的内核显示读数，其余显示"为什么读不到"。
 *
 *  `scope` / `granularity` 由**内核自报**（2026-12-12 起）：整机聚合和"能看到每个节点"
 *  是两回事，混在一行里用户会把整机数字当成某个节点的。所以有粒度就标出来。 */
type TrafficKernel = {
  kernel: string; supported: boolean; reason?: string; detail?: string
  version?: string | null; upload_total?: number; download_total?: number
  memory_bytes?: number; active_connections?: number; note?: string
  granularity?: string; scope?: string; source?: string | null
  /** 内核有这个命令、只是没开 → 面板直接给个「开启」按钮（不用进终端） */
  can_enable?: boolean; enable_action?: string; disable_action?: string
}
type TrafficResp = { kernels: TrafficKernel[]; note?: string }

function TrafficCard() {
  const [rows, setRows] = useState<TrafficKernel[]>([])
  const [err, setErr] = useState('')
  /** 正在开启读数的内核（按名字记，避免整卡一起转圈） */
  const [busy, setBusy] = useState('')
  const load = useCallback(async () => {
    const d = await api.get<TrafficResp>('/api/traffic')
    setRows(d.kernels ?? [])
  }, [])
  useEffect(() => {
    let alive = true
    api.get<TrafficResp>('/api/traffic')
      .then((d) => { if (alive) setRows(d.kernels ?? []) })
      .catch((e) => { if (alive) setErr(e instanceof Error ? e.message : String(e)) })
    return () => { alive = false }
  }, [])
  /** 开一个内核的读数：走标准动作通道（任务 + 日志 + 能力门控都复用），完了重拉一次。 */
  const enable = async (r: TrafficKernel) => {
    if (!r.enable_action) return
    setBusy(r.kernel)
    setErr('')
    try {
      await api.post('/api/actions', {
        host_id: 'local', project_id: r.kernel, action_id: r.enable_action,
        role: 'server', params: {}, title: `打开 ${r.kernel} 用量读数`,
      })
      // 内核写完配置要重启一次才有数据，给一点时间再重拉
      await new Promise((res) => setTimeout(res, 2500))
      await load()
    } catch (e) {
      setErr(`${r.kernel}：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy('')
    }
  }
  const ok = rows.filter((r) => r.supported)
  return (
    <Card>
      <CardHeader title="各内核读数" icon={<Activity size={13} />} dense
        subtitle={ok.length
          ? `${ok.length} / ${rows.length} 个内核可读`
          : (rows.length ? '0 个可读（原因见每行）' : '等待读数…')} />
      {err && <div className="px-4 py-3 text-[11.5px] text-danger">{err}</div>}
      <div className="divide-y divide-line">
        {rows.map((r) => (
          <div key={r.kernel} className="flex items-center gap-2 px-4 py-2 text-[11.5px]">
            <b className="w-20 shrink-0 text-ink">{r.kernel}</b>
            {r.supported ? (
              <>
                <span className="text-muted">↑{fmtBytes(r.upload_total)}</span>
                <span className="text-muted">↓{fmtBytes(r.download_total)}</span>
                <span className="text-faint">内存 {fmtBytes(r.memory_bytes)}</span>
                {/* 粒度由内核自报：整机数字别让用户当成单节点的 */}
                {r.scope && (
                  <span className="text-faint" title={r.source ? `数据源 ${r.source}` : undefined}>
                    {r.granularity === 'per-inbound' ? '按入口' : '整机'}
                  </span>
                )}
                <span className="ml-auto text-faint">活跃 {r.active_connections ?? 0}</span>
              </>
            ) : (
              <>
                <span className="text-faint" title={r.detail || undefined}>
                  未接入：{r.reason}
                  {r.detail ? <span className="ml-1 opacity-60">（为什么？）</span> : null}
                </span>
                {r.can_enable && r.enable_action && (
                  <button
                    className="ml-auto shrink-0 rounded border border-line px-2 py-0.5 text-[11px] text-muted hover:text-ink disabled:opacity-50"
                    disabled={busy === r.kernel}
                    title="让内核自己把读数端点开起来（只绑 127.0.0.1）"
                    onClick={() => void enable(r)}>
                    {busy === r.kernel ? '正在开启…' : '开启读数'}
                  </button>
                )}
              </>
            )}
          </div>
        ))}
        {!rows.length && !err && (
          <LoadingState compact label="读取流量读数…" />
        )}
      </div>
    </Card>
  )
}

/** 组件统计卡：内核 / 共享服务 / 隧道**分开写**（用户 2026-12-11）。
 *
 *  以前只有一个混在一起的"内核 5/6 个"：代理内核、分享服务、Argo 隧道全算进去。
 *  现在每类一张卡，值是该分类的**总数**（来自清单，没扫描也不会变 0），
 *  副标题写已安装 / 运行状态；用户名一眼能看出"隧道是按需启用的、现在没启用"。
 */
function CategoryStat({ category, label, icon, total, installed, running, to }:
  { category: CoreCategory; label: string; icon: React.ReactNode
    total: number; installed: number; running: number; to: string }) {
  const sub = category === 'tunnel'
    ? (!installed ? '未安装（需要时再装）' : (running ? '运行中' : '未启用'))
    : category === 'service'
      ? (!installed ? '未安装' : `${installed} 个已装${running ? ' · 运行中' : ' · 已停止'}`)
      : `${installed} / ${total} 已安装${running ? ` · ${running} 个在跑` : ''}`
  return (
    <Link to={to} className="block" title={`${label}：${sub}`}>
      <StatCard label={label} icon={icon} value={total} sub={sub} />
    </Link>
  )
}

/** 伪装页（landing）首页卡：一张卡说清「运行中 · 端口 · 页面数 · 累计请求 · 与 Argo 回源是否对齐」。
 *
 *  为什么单独一张卡（用户原话）："它应该也有一个，在首页应该也有一个显示……
 *  我希望它也有状态、端口，里面其实是有一些伪装网页的"。
 *  数据源两条、彼此不牵连：
 *    * `/api/landing/status` —— PCC 自己的单例静态服务（不是内核、没有 kctl）；
 *    * `/api/argo/overview` 的 `origin_check` —— Argo 回源口 vs 伪装页端口；
 *      它读不到时只在「对齐」那一格写"未知"，不把整张卡弄成错误。
 *  指向专属工作区 `/services/landing`（不是设置页那一行）。 */
interface LandingDashStatus {
  running: boolean; bind: string; port: number; requested: number
  page_count: number; requests_total: number; fallback_used: boolean
  port_source: 'settings' | 'fallback' | 'ephemeral'; reason?: string
  last_error: string
}
interface ArgoOriginCheckLite {
  origin_port: number | null; listening: boolean; landing_running: boolean
  landing_port: number | null; mismatch: boolean; note: string
}

function LandingDashCard() {
  const [st, setSt] = useState<LandingDashStatus | null>(null)
  const [oc, setOc] = useState<ArgoOriginCheckLite | null>(null)
  const [err, setErr] = useState('')
  const [ocErr, setOcErr] = useState('')
  useEffect(() => {
    let alive = true
    api.get<LandingDashStatus>('/api/landing/status')
      .then((d) => { if (alive) { setSt(d); setErr('') } })
      .catch((e) => { if (alive) setErr(e instanceof Error ? e.message : String(e)) })
    api.get<{ origin_check?: ArgoOriginCheckLite }>('/api/argo/overview')
      .then((d) => { if (alive) { setOc(d.origin_check ?? null); setOcErr('') } })
      .catch((e) => { if (alive) { setOc(null); setOcErr(e instanceof Error ? e.message : String(e)) } })
    return () => { alive = false }
  }, [])

  const aligned = oc ? (!oc.mismatch && oc.listening) : null
  return (
    <Link to="/services/landing" className="block" title="伪装页：本地静态伪装页服务（单例，只听 127.0.0.1）">
      <div className="card card-hover flex flex-col gap-2 p-4 transition-colors">
        <div className="flex items-start gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-elevated text-muted">
            <Globe size={15} />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="truncate text-[13px] font-semibold">伪装页</span>
              {st ? (
                <Badge tone={st.running ? 'ok' : 'neutral'} dot>
                  {st.running ? '运行中' : '未启动'}
                </Badge>
              ) : (
                <Badge tone="neutral" dot>{err ? '读不到' : '读取中…'}</Badge>
              )}
              {aligned === true && <Badge tone="ok" dot>与 Argo 对齐</Badge>}
              {aligned === false && <Badge tone="warn" dot>与 Argo 错位</Badge>}
              {st?.fallback_used && <Badge tone="warn">端口已回避</Badge>}
            </div>
            <div data-keep className="mt-0.5 truncate font-mono text-[10.5px] text-faint">
              {err ? `读取失败：${err}` : (st ? (st.running ? st.bind : (st.reason || `未启动（首选端口 ${st.requested}）`)) : '正在读取…')}
            </div>
          </div>
          <span className="flex shrink-0 items-center gap-1 text-[11px] font-medium text-accent-ink">
            工作区 <ChevronRight size={13} />
          </span>
        </div>
        <div className="grid grid-cols-2 gap-x-2 gap-y-1.5 text-[11px] sm:grid-cols-4">
          <div>
            <div className="text-faint">端口</div>
            <div className="font-mono">{st ? st.port : '—'}</div>
          </div>
          <div>
            <div className="text-faint">页面数</div>
            <div>{st ? st.page_count : '—'}</div>
          </div>
          <div>
            <div className="text-faint">累计请求</div>
            <div>{st ? st.requests_total : '—'}</div>
          </div>
          <div>
            <div className="text-faint">与 Argo 回源</div>
            <div className={clsx(aligned === false && 'text-warn', aligned === true && 'text-ok')}>
              {aligned === true ? `已对齐 ${oc?.origin_port}`
                : aligned === false ? `错位（回源 ${oc?.origin_port}）`
                  : (ocErr ? '未知（读不到 Argo）' : '读取中…')}
            </div>
          </div>
        </div>
        {oc?.mismatch && oc.note && (
          <div className="rounded-md border border-warn/25 bg-warn-soft px-2 py-1 text-[10.5px] leading-relaxed text-warn">
            <AlertTriangle size={11} className="mr-1 inline" />
            {oc.note}（去工作区点「把伪装页换到 {oc.origin_port}」或给域名重挂 Argo 回源）
          </div>
        )}
        {st?.last_error && (
          <div className="truncate text-[10.5px] text-danger" title={st.last_error}>
            最近一次错误：{st.last_error}
          </div>
        )}
      </div>
    </Link>
  )
}

export default function Dashboard() {
  const { role, can } = useStore()
  const [data, setData] = useState<DashboardData | null>(null)
  const [feed, setFeed] = useState<ActivityItem[]>([])
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async (): Promise<boolean> => {
    setBusy(true)
    try {
      const d = await api.get<DashboardData>('/api/dashboard')
      setData(d)
      setErr('')
      try {
        const a = await api.get<{ items: ActivityItem[] }>('/api/activity?limit=12')
        setFeed(a.items ?? [])
      } catch { /* 活动流失败不影响总览 */ }
      return true
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
      return false
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const t = setInterval(() => { void load() }, 15000)
    return () => clearInterval(t)
  }, [load])

  /** 装/卸内核、删节点之后立刻重拉（审计 ❌-6 (b) / P1）。
   *  上面那个 15s 轮询仍然保留，作为"没有事件时"的兜底。 */
  useEffect(() => onCoresChanged(() => { void load() }), [load])

  const isServer = role === 'server'
  /** 分类计数（**必须在任何早退之前**：hook 顺序不能随 data 变）。
   *  后端 `core_counts`（total 来自清单）优先；老接口没有时用纯函数兜底。 */
  const counts = useMemo(() => {
    const api = data?.core_counts
    if (api?.kernel) return api
    const fb = categoryCounts(
      (data?.cores ?? []) as unknown as CoreState[], isServer ? 'server' : 'client',
      data?.host.id)
    return {
      kernel: { label: '内核', ...fb.kernel },
      service: { label: '共享服务', ...fb.service },
      tunnel: { label: '隧道', ...fb.tunnel },
    }
  }, [data, isServer])

  if (!data && !err) {
    return <DashboardSkeleton />
  }

  const r = data?.resources
  const byKernel = new Map<string, DashboardCore>()
  for (const c of data?.cores ?? []) byKernel.set(c.project_id, c)

  const hy2 = byKernel.get(SINGLE_PROTOCOL)
  const alerts = data?.alerts ?? []
  const errors = data?.recent_errors ?? []

  return (
    <div className="space-y-5 fade-in-150">
      <PageHeader
        title="总览"
        subtitle={`${data?.host.name || '本机'} · ${data?.host.os || ''} ${data?.host.arch || ''}`}
        badge={<Badge tone={isServer ? 'accent' : 'info'}>{isServer ? 'Server' : 'Client'}</Badge>}
        actions={
          <>
            <span className="text-[11px] text-faint">
              采集于 {data ? fmtTime(data.collected_at) : '—'}
            </span>
            <AsyncButton variant="outline" size="sm" icon={<RefreshCw size={14} />}
              title="重新读取本机状态"
              onAction={async () => {
                if (!(await load())) throw new Error('刷新没有拿到数据：错误原因见页面顶部提示')
              }}>
              刷新
            </AsyncButton>
          </>
        }
      />

      {err && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">
          读取失败：{err}
        </div>
      )}

      {/* ---------- 状态：本机资源 + 四个内核 ---------- */}
      <section className="space-y-3">
        <SectionTitle
          right={<Link to="/cores" className="btn-ghost btn-sm">管理内核 <ChevronRight size={13} /></Link>}
          help={{ what: '本机 CPU / 内存 / 磁盘 / 网络与运行时间，以及四类状态分开看：内核（四个代理内核）、共享服务、隧道（Argo，按需启用）。' }}>
          状态
        </SectionTitle>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
          <StatCard label="CPU" icon={<Cpu size={14} />}
            value={r?.cpu != null ? r.cpu.toFixed(1) : '—'} unit="%"
            sub={`${r?.cpu_count ?? '?'} 核 · load ${r?.load1 ?? '—'}`}
            ratio={r?.cpu} />
          <StatCard label="内存" icon={<MemoryStick size={14} />}
            value={r?.mem != null ? r.mem.toFixed(1) : '—'} unit="%"
            sub={r?.mem_used_mb != null
              ? `${(r.mem_used_mb / 1024).toFixed(1)} / ${((r.mem_total_mb ?? 0) / 1024).toFixed(1)} GiB`
              : '未采集'}
            ratio={r?.mem} />
          <StatCard label="磁盘" icon={<HardDrive size={14} />}
            value={r?.disk != null ? r.disk.toFixed(1) : '—'} unit="%"
            sub={`${r?.disk_used_gb ?? '—'} / ${r?.disk_total_gb ?? '—'} GB`}
            ratio={r?.disk} />
          <Card className="p-4">
            <div className="flex items-center justify-between">
              <div className="text-[11.5px] font-medium text-muted">网络</div>
              <Activity size={14} className="text-faint" />
            </div>
            <div className="mt-2 space-y-1 text-[12.5px] tabular-nums">
              <div className="flex items-center justify-between">
                <span className="flex items-center gap-1 text-muted"><ArrowDown size={11} /> 下行</span>
                <span className="font-medium">{r?.net_rx_rate != null ? `${fmtBytes(r.net_rx_rate)}/s` : '—'}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="flex items-center gap-1 text-muted"><ArrowUp size={11} /> 上行</span>
                <span className="font-medium">{r?.net_tx_rate != null ? `${fmtBytes(r.net_tx_rate)}/s` : '—'}</span>
              </div>
            </div>
            <div className="mt-2 text-[10.5px] text-faint tabular-nums">
              ↓{fmtBytes(r?.net_rx)} · ↑{fmtBytes(r?.net_tx)}
            </div>
          </Card>
          <Card className="p-4">
            <div className="flex items-center justify-between">
              <div className="text-[11.5px] font-medium text-muted">运行时间</div>
              <Timer size={14} className="text-faint" />
            </div>
            <div className="mt-2 text-[18px] font-semibold leading-tight tracking-tight">
              {fmtDuration(r?.uptime)}
            </div>
            <div className="mt-1.5 text-[10.5px] text-faint">
              load {r?.load1 ?? '—'} / {r?.load5 ?? '—'} / {r?.load15 ?? '—'}
            </div>
            {r?.swap_total_mb ? (
              <div className="mt-1.5 text-[10.5px] text-faint">
                swap {r.swap_used_mb} / {r.swap_total_mb} MB
              </div>
            ) : null}
          </Card>
        </div>

        {/* 组件统计：内核 / 共享服务 / 隧道分开写（不再合并成一个数） */}
        <div className="grid gap-3 sm:grid-cols-3">
          <CategoryStat category="kernel" label="内核" icon={<Boxes size={14} />}
            total={counts.kernel.total} installed={counts.kernel.installed}
            running={counts.kernel.running} to="/cores" />
          {/* 共享服务 / 隧道只有服务端实例才有意义：客户端不显示这两张卡（不虚报 0） */}
          {isServer && (
            <CategoryStat category="service" label="共享服务" icon={<Share2 size={14} />}
              total={counts.service.total} installed={counts.service.installed}
              running={counts.service.running} to="/cores#shared-service" />
          )}
          {isServer && (
            <CategoryStat category="tunnel" label="隧道" icon={<Cloud size={14} />}
              total={counts.tunnel.total} installed={counts.tunnel.installed}
              running={counts.tunnel.running} to="/cores#tunnel" />
          )}
        </div>

        {/* 伪装页：PCC 自己的单例静态服务，单独一张卡（不属于内核/共享服务/隧道任一分类） */}
        {isServer && <LandingDashCard />}

        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {MANAGED.map((k) => (
            <KernelStatusCard key={k} kernel={k} core={byKernel.get(k)} />
          ))}
          {/* HY2 只在**已安装**时显示；未安装直接不出现（产品要求） */}
          {hy2?.installed ? <SingleProtocolKernelCard core={hy2} /> : null}
        </div>
      </section>

      {/* ---------- 用量：各内核自报的读数 ---------- */}
      <section className="space-y-3">
        <SectionTitle
          help={{ what: '各内核自报的上下行流量、内存与活跃连接。哪个内核读不到，就在那一行写清原因。' }}>
          用量
        </SectionTitle>
        <TrafficCard />
      </section>

      {/* ---------- 隧道（Argo）：非内核项目，单独一段 ---------- */}
      <section className="space-y-3">
        <SectionTitle
          /* 进 Argo 的**专属工作区**，不是终端：以前这里直接丢进控制台，
             用户以为 Argo 只有终端可用（2026-12-12 用户反馈）。 */
          right={
            <Link to="/cores/argo" className="btn-ghost btn-sm">
              进入工作区 <ChevronRight size={13} />
            </Link>
          }
          help={{ what: 'Argo 隧道：按需启用，给本机加一条公网入口。它不是代理内核，装它不会生成任何节点，也不参与内核计数。' }}>
          隧道
        </SectionTitle>
        <TunnelCard hostId={data?.host.id} />
      </section>

      {/* ---------- 告警 ---------- */}
      <section className="space-y-3">
        <SectionTitle
          help={{ what: '采集时发现、需要你处理的事（内核异常 / 证书到期 / 隧道失败）。为空就是没有。' }}>
          告警
        </SectionTitle>
        <Card>
          <CardHeader title="告警" icon={<AlertTriangle size={13} />} dense
            subtitle={alerts.length ? `${alerts.length} 项需要处理` : '无异常'} />
          {alerts.length === 0 ? (
            <BlankState compact icon={<AlertTriangle size={18} />} title="没有需要处理的告警"
              reason="最近一次采集没有发现异常：内核服务、证书与隧道都在正常范围。"
              next="有新告警时这里会立刻出现，并标明是哪一个内核或哪一项。" />
          ) : (
            <div className="space-y-1.5 p-3">
              {alerts.slice(0, 5).map((a, i) => (
                <div key={i} className={clsx(
                  'flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-[11.5px]',
                  a.level === 'critical'
                    ? 'border-danger/25 bg-danger-soft text-danger'
                    : 'border-warn/25 bg-warn-soft text-warn')}>
                  <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                  <span className="min-w-0">{a.message}</span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </section>

      {/* ---------- 活动 ---------- */}
      <section className="space-y-3">
        <SectionTitle
          right={<Link to="/operations" className="btn-ghost btn-sm">全部记录 <ChevronRight size={13} /></Link>}
          help={{ what: '最近做过的操作：安装、更新内核、建节点、分享与审计。完整的在运维中心。' }}>
          活动
        </SectionTitle>
        <Card>
          <CardHeader title="最近活动" icon={<Activity size={13} />} dense
            subtitle={feed.length ? `${feed.length} 条` : '暂无记录'} />
          {feed.length === 0 ? (
            <BlankState compact icon={<Activity size={18} />} title="还没有操作记录"
              reason={errors.length
                ? '活动流这次没读到，页面顶部已列出读取失败的原因。'
                : '这台机器上还没做过安装、更新、建节点或分享，所以这里没有记录。'}
              next="做过一次操作就会出现在这里；也可以去「运维中心」看完整审计。" />
          ) : (
            <div className="max-h-[300px] divide-y divide-line overflow-auto">
              {feed.slice(0, 8).map((it) => (
                <div key={it.id} className="flex items-start gap-2 px-4 py-2">
                  <span className={clsx('mt-1 h-1.5 w-1.5 shrink-0 rounded-full',
                    it.tone === 'err' ? 'bg-danger'
                      : it.tone === 'warn' ? 'bg-warn'
                        : it.tone === 'ok' ? 'bg-ok' : 'bg-faint')} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate text-[12px] font-medium">{it.title}</span>
                      {it.kind === 'audit' && <Badge tone="neutral">审计</Badge>}
                    </div>
                    <div className="mt-0.5 truncate text-[10.5px] text-faint">
                      {fmtTime(it.ts)}{it.subtitle ? ` · ${it.subtitle}` : ''}
                      {it.detail ? ` · ${it.detail}` : ''}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>
      </section>

      {/* ---------- 更多入口：其余页面的跳转（默认收起，不占版面） ---------- */}
      <details className="card overflow-hidden">
        <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-2.5
          text-[13px] font-semibold hover:bg-elevated [&::-webkit-details-marker]:hidden">
          <ChevronRight size={13} className="shrink-0 text-muted" />
          <span>更多入口</span>
          <span className="ml-auto text-[11px] font-normal text-muted">展开 / 收起</span>
        </summary>
        <div className="grid gap-2 border-t border-line p-3 sm:grid-cols-2 xl:grid-cols-4">
          {isServer && can('batch.deploy') && (
            <QuickAction to="/deploy" icon={<Rocket size={16} />} title="一键全协议部署"
              desc="一个基础端口 + 已有证书" tone="accent" />
          )}
          <QuickAction to="/cores" icon={<Boxes size={16} />} title="内核管理"
            desc={isServer ? 'Xray / Mihomo / Sing-box / Hysteria2' : '四个客户端内核'} />
          <QuickAction to="/subscription" icon={<Link2 size={16} />}
            title={isServer ? '统一订阅' : '订阅管理'}
            desc={isServer ? '一条链接管理四个通道' : '同步全部或单个内核'} />
          {isServer && can('share.manage') && (
            <QuickAction to="/sharing" icon={<Share2 size={16} />} title="分享管理"
              desc="独立分享服务（只读索引）" />
          )}
          <QuickAction to="/console" icon={<TerminalSquare size={16} />} title="原生菜单 / 控制台"
            desc="复杂操作用真实命令行" />
        </div>
      </details>
    </div>
  )
}

/* ------------------------------------------------------------------ 隧道（Argo） */
/** Argo 隧道卡：读 `/api/tunnel/status`（只读）。
 *
 *  ⚠️ 三条硬口径（与「能力驱动、不假成功」一致）：
 *    1. **没装就说没装**：`installed=false` 时显示 argo 给的 reason，不画一张空的
 *       "运行中/域名 —"卡片（那会让人以为隧道坏了，其实是这台机器没有 Argo）；
 *    2. **域名只有一处真源**：`domain` 原样来自 `kctl status`；quick 隧道重建就变，
 *       所以有 `stale` 时明确提示"域名可能已失效、去同步订阅"；
 *    3. **未运行不是错误**：argo 装完默认 intent=stopped，health 定时器不会拉起它。
 *       这里用中性徽标（已停止）而不是告警色。 */
function TunnelCard({ hostId }: { hostId?: string }) {
  const [t, setT] = useState<TunnelStatus | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setBusy(true)
    try {
      const d = await api.get<TunnelStatus>('/api/tunnel/status?journal=3')
      setT(d)
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }, [])
  useEffect(() => { void load() }, [load])

  if (err) {
    return (
      <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">
        读取隧道状态失败：{err}
      </div>
    )
  }
  if (!t) {
    return (
      <div className="card">
        <LoadingState compact label="正在读取隧道状态…" />
      </div>
    )
  }

  const running = t.running === true
  const cfVersion = t.cloudflared?.version || ''
  const synced = t.sync?.updated_at || ''
  const startSupported = t.supported?.start?.supported
  const startReason = t.supported?.start?.reason || ''

  return (
    <div className="card flex flex-col p-4">
      <div className="flex items-start gap-2.5">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-elevated text-muted">
          <Cloud size={15} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="truncate text-[13px] font-semibold">Argo 隧道</span>
            {t.installed ? (
              <Badge tone={running ? 'ok' : 'neutral'} dot>
                {running ? '运行中' : '已停止'}
              </Badge>
            ) : (
              <Badge tone="neutral" dot>未安装</Badge>
            )}
            {t.mode ? <Badge tone="info">{t.mode}</Badge> : null}
            {t.stale ? <Badge tone="warn" dot>域名可能已失效</Badge> : null}
          </div>
          <div data-keep className="mt-0.5 truncate font-mono text-[10.5px] text-faint">
            {t.installed ? (t.domain || '域名未出') : '这台机器没有 Argo（未安装）'}
          </div>
        </div>
        <button className="btn-ghost btn-sm" title="重新读取（不会改任何东西）"
          onClick={() => void load()} disabled={busy}>
          <RefreshCw size={12} className={busy ? 'animate-spin' : undefined} />
        </button>
      </div>

      {!t.installed && (
        <div data-keep className="mt-2 rounded-md border border-line bg-elevated px-2 py-1.5 text-[11px] leading-relaxed text-muted">
          {t.reason || 'Argo 未安装'}。隧道不是代理内核：装它不会生成任何节点，
          只提供一条公网入口；装完在「原生菜单 / 控制台」里启动并同步订阅。
        </div>
      )}

      {t.installed && (
        <>
          <div className="mt-3 grid grid-cols-2 gap-x-2 gap-y-1.5 text-[11px] sm:grid-cols-4">
            <div>
              <div className="text-faint">域名</div>
              <div className="truncate" title={t.domain || '—'}>{t.domain || '—'}</div>
            </div>
            <div>
              <div className="text-faint">cloudflared</div>
              <div className="truncate">{cfVersion || '未安装'}</div>
            </div>
            <div>
              <div className="text-faint">重连次数</div>
              <div>{t.reconnects ?? '—'}</div>
            </div>
            <div>
              <div className="text-faint">订阅已同步</div>
              <div className="truncate" title={synced || '—'}>{synced || '—'}</div>
            </div>
          </div>

          {startSupported === false && (
            <div className="mt-2.5 rounded-md border border-warn/25 bg-warn-soft px-2 py-1.5 text-[10.5px] leading-relaxed text-warn">
              <AlertTriangle size={11} className="mr-1 inline" />
              argo 声明「启动隧道」当前不可用：{startReason || '能力表未声明'}
            </div>
          )}

          {t.last_error?.message && (
            <div className="mt-2 rounded-md border border-danger/25 bg-danger-soft px-2 py-1.5 text-[10.5px] leading-relaxed text-danger">
              <AlertTriangle size={11} className="mr-1 inline" />
              {t.last_error.code ? `${t.last_error.code}：` : ''}{t.last_error.message}
            </div>
          )}

          {!running && (
            <div data-keep className="mt-2 text-[10.5px] leading-relaxed text-faint">
              隧道当前未运行（argo 装完默认就是停止状态，健康定时器不会自动拉起）；
              在控制台里「启动隧道」并「同步域名到订阅」。
            </div>
          )}

          {t.journal.length > 0 && (
            <div className="mt-2 space-y-0.5 text-[10.5px] text-faint">
              <div className="font-medium">最近事件（历史，不代表当前状态）</div>
              {t.journal.slice(-2).map((e, i) => (
                <div key={i} className="truncate">
                  {e.ts ? `${e.ts} · ` : ''}{e.event || '—'}
                  {e.message ? ` · ${e.message}` : ''}
                  {e.to ? ` → ${e.to}` : ''}
                </div>
              ))}
            </div>
          )}
        </>
      )}

      <div className="mt-2.5 flex items-center gap-2 text-[11px]">
        <span className="truncate font-mono text-faint">
          {t.installed ? (t.unit || 'argo-tunnel.service') : '未安装'}
        </span>
        {!t.installed && (
          <Link to="/cores#tunnel" className="ml-auto font-medium text-accent-ink">去「隧道」里按需安装</Link>
        )}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ 子组件 */
function KernelStatusCard({ kernel, core }: { kernel: string; core?: DashboardCore }) {
  const installed = Boolean(core?.installed)
  const status = core?.service_status ?? ''
  const running = ['active', 'running', 'enabled'].includes(status.toLowerCase())
  // 与 /cores 页**同一口径**（coreCards.buildCoreCards 的 version）：
  // 内核二进制版本优先，没有才退回项目版本。旧写法只看 project_version，
  // 于是三核显示「版本未知」、mihomo 把项目提交哈希当内核版本。
  const version = shortVersion(core?.engine_version) || core?.project_version || ''
  return (
    <Link to={`/cores/${kernel}`}
      className="card card-hover group flex flex-col p-4 transition-colors">
      <div className="flex items-start gap-2.5">
        <ProjectMark projectId={kernel} name={KERNEL_LABEL[kernel]} size="md" />
        <div className="min-w-0 flex-1">
          <div className="truncate text-[13px] font-semibold">{KERNEL_LABEL[kernel] ?? kernel}</div>
          <div data-keep className="mt-0.5 truncate text-[10.5px] text-faint"
            title={core?.engine_version || core?.project_version || undefined}>
            {version || (installed ? '版本未知' : '这台机器没有安装它')}
          </div>
        </div>
        {installed ? <StatusPill state={status} /> : <Badge tone="neutral" dot>未安装</Badge>}
      </div>
      <div className="mt-3 flex items-center justify-between text-[11px]">
        <span className="text-muted">
          {installed ? `${core?.node_count ?? 0} 个节点` : '未安装，进「内核管理」可安装'}
        </span>
        <span className="text-faint">
          {core?.last_check ? fmtTime(core.last_check) : '未检查'}
        </span>
      </div>
      <div className="mt-2.5 flex items-center gap-1 text-[11px] font-medium text-accent-ink opacity-0 transition-opacity group-hover:opacity-100">
        进入工作区 <ChevronRight size={12} />
      </div>
    </Link>
  )
}

/** HY2：单协议内核。工作区是完整的（D-006 修订），但首页这张卡要如实说明它
 *  与另外三家最大的区别：只有一种协议、没有客户端订阅/导入。 */
function SingleProtocolKernelCard({ core }: { core?: DashboardCore }) {
  const status = (core?.service_status ?? '').toLowerCase()
  const known = Boolean(core?.installed) && Boolean(status) && status !== 'n/a'
  const running = ['active', 'running'].includes(status)
  // HY2 只有 engine_version（`v2.14.0`）；与 /cores 页同口径去 v 前缀。
  const version = shortVersion(core?.engine_version) || core?.project_version || ''
  return (
    <div className="card flex flex-col p-4">
      <div className="flex items-start gap-2.5">
        <ProjectMark projectId="hysteria2" name="Hysteria2" size="md" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="truncate text-[13px] font-semibold">Hysteria2</span>
            <Badge tone="accent" title="只有一个协议，没有客户端订阅/导入">单协议</Badge>
          </div>
          <div className="mt-0.5 truncate text-[10.5px] text-faint"
            title={core?.engine_version || core?.project_version || undefined}>
            {known ? (version || '版本未知') : '状态未知'}
          </div>
        </div>
        {known
          ? <Badge tone={running ? 'ok' : 'warn'} dot>{running ? '运行中' : (STATE_LABEL[status] ?? status)}</Badge>
          : <Badge tone="neutral" dot>未知</Badge>}
      </div>
      <div className="mt-3 text-[11px] leading-relaxed text-muted">
        {/* 这是**状态读数**，不是提示/报错：写成「服务状态：运行中」，
            免得用户把一句状态读数当成一条要他处理的告警（用户反馈过）。 */}
        <span title="这一行只是本机服务状态的读数，不需要处理">
          服务状态：{known ? (running ? '运行中（正常）' : '未运行') : '未知'}
        </span>
        <span data-keep className="text-faint"> · 只有一种协议，节点需手工导入</span>
      </div>
      <Link to="/cores/hysteria2"
        className="mt-2.5 flex items-center gap-1 text-[11px] font-medium text-accent-ink">
        进入工作区 <ChevronRight size={12} />
      </Link>
    </div>
  )
}

function QuickAction({ to, icon, title, desc, tone }:
  { to: string; icon: React.ReactNode; title: string; desc: string
    tone?: 'accent' }) {
  return (
    <Link to={to} className={clsx(
      'group flex items-center gap-3 rounded-xl border p-3 transition-colors',
      tone === 'accent'
        ? 'border-accent/25 bg-accent-soft hover:border-accent/40'
        : 'border-line bg-surface hover:border-line-strong')}>
      <div className={clsx('flex h-8 w-8 shrink-0 items-center justify-center rounded-lg',
        tone === 'accent' ? 'bg-accent text-white' : 'bg-elevated text-muted')}>
        {icon}
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[12.5px] font-medium">{title}</div>
        <div className={clsx('truncate text-[10.5px]',
          tone === 'accent' ? 'text-accent-ink/70' : 'text-faint')}>{desc}</div>
      </div>
      <ChevronRight size={14} className="shrink-0 text-faint transition-transform group-hover:translate-x-0.5" />
    </Link>
  )
}
