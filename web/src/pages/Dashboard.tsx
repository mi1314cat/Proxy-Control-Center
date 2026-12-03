import React, { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, AlertTriangle, ArrowDown, ArrowUp, Boxes, Cpu, HardDrive,
  MemoryStick, RefreshCw, Server, Share2, Timer, type LucideIcon,
} from 'lucide-react'
import { api, fmtBytes, fmtDuration, fmtTime, KERNEL_LABEL, type Dashboard as DashboardData } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, EmptyState, Progress, Spinner, StatusPill } from '../components/ui'

function pct(v: number | null | undefined): number {
  return Math.max(0, Math.min(100, Number(v ?? 0)))
}
function ratioTone(v: number | null | undefined): 'ok' | 'accent' | 'bad' {
  const n = Number(v ?? 0)
  if (n >= 90) return 'bad'
  if (n >= 75) return 'accent'
  return 'ok'
}

function StatCard({ icon: Icon, label, value, sub, ratio }: {
  icon: LucideIcon
  label: string
  value: string
  sub?: string
  ratio?: number | null
}) {
  return (
    <Card className="p-4">
      <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted">
        <Icon size={13} /> {label}
      </div>
      <div className="mt-1.5 text-[20px] font-semibold leading-none tabular-nums">{value}</div>
      {sub && <div className="mt-1.5 truncate text-[11px] text-muted">{sub}</div>}
      {ratio != null && (
        <div className="mt-2.5">
          <Progress value={pct(ratio)} tone={ratioTone(ratio)} />
        </div>
      )}
    </Card>
  )
}

export default function Dashboard() {
  const { role, can } = useStore()
  const [data, setData] = useState<DashboardData | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setBusy(true)
    try {
      const d = await api.get<DashboardData>('/api/dashboard')
      setData(d)
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const t = setInterval(() => { void load() }, 15000)
    return () => clearInterval(t)
  }, [load])

  if (!data && !err) {
    return (
      <div className="flex h-64 items-center justify-center gap-3 text-sm text-muted">
        <Spinner /> 正在采集本机资源…
      </div>
    )
  }

  const isServer = role === 'server'
  const r = data?.resources
  const cores = data?.cores ?? []
  const installed = cores.filter((c) => c.installed)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <Server size={15} />
            {data?.host.name || '本机'}
            <Badge tone={isServer ? 'accent' : 'neutral'}>
              {isServer ? 'Server' : 'Client'}
            </Badge>
          </div>
          <div className="mt-0.5 truncate text-[11px] text-muted">
            {data?.host.os} · {data?.host.arch} · {data?.host.ipv4 || data?.host.ipv6 || '无公网地址'}
          </div>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-muted">
          <span>采集于 {data ? fmtTime(data.collected_at) : '—'}</span>
          <button className="btn-ghost btn-sm" onClick={() => void load()} disabled={busy}>
            <RefreshCw size={13} className={busy ? 'animate-spin' : undefined} />
          </button>
        </div>
      </div>

      {err && (
        <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12px] text-red-300">
          采集失败：{err}
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard icon={Cpu} label="CPU"
          value={r?.cpu != null ? `${r.cpu.toFixed(1)}%` : '—'}
          sub={`${r?.cpu_count ?? '?'} 核 · load ${r?.load1 ?? '—'} / ${r?.load5 ?? '—'} / ${r?.load15 ?? '—'}`}
          ratio={r?.cpu} />
        <StatCard icon={MemoryStick} label="内存"
          value={r?.mem != null ? `${r.mem.toFixed(1)}%` : '—'}
          sub={r?.mem_used_mb != null
            ? `${(r.mem_used_mb / 1024).toFixed(2)} / ${((r.mem_total_mb ?? 0) / 1024).toFixed(2)} GiB`
              + (r.swap_total_mb ? ` · swap ${r.swap_used_mb}/${r.swap_total_mb} MB` : '')
            : '—'}
          ratio={r?.mem} />
        <StatCard icon={HardDrive} label="磁盘"
          value={r?.disk != null ? `${r.disk.toFixed(1)}%` : '—'}
          sub={`${r?.disk_used_gb ?? '—'} / ${r?.disk_total_gb ?? '—'} GB · 剩余 ${r?.disk_free_gb ?? '—'} GB`}
          ratio={r?.disk} />
        <Card className="p-4">
          <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted">
            <Activity size={13} /> 网络
          </div>
          <div className="mt-2 space-y-1.5 text-[12px] tabular-nums">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1 text-muted"><ArrowDown size={12} /> 接收</span>
              <span>{r?.net_rx_rate != null ? `${fmtBytes(r.net_rx_rate)}/s` : '—'}</span>
            </div>
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1 text-muted"><ArrowUp size={12} /> 发送</span>
              <span>{r?.net_tx_rate != null ? `${fmtBytes(r.net_tx_rate)}/s` : '—'}</span>
            </div>
            <div className="flex items-center justify-between text-[11px] text-muted">
              <span>累计</span>
              <span className="truncate">↓{fmtBytes(r?.net_rx)} ↑{fmtBytes(r?.net_tx)}</span>
            </div>
          </div>
          <div className="mt-2.5 flex items-center gap-1 text-[11px] text-muted">
            <Timer size={12} /> 运行 {fmtDuration(r?.uptime)}
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="内核状态" icon={<Boxes size={14} />}
          subtitle={`本机${isServer ? '服务端' : '客户端'}内核 · 已安装 ${installed.length}/${cores.length}`}
          right={<Link className="btn-ghost btn-sm" to="/cores">内核管理</Link>} />
        {cores.length === 0 ? (
          <EmptyState icon={<Boxes size={18} />} title="尚未扫描到内核"
            hint="在本机安装四个原项目后，点「内核管理」执行扫描" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>内核</th><th>角色</th><th>安装</th><th>服务</th>
                  <th>配置</th><th className="text-right">节点</th>
                </tr>
              </thead>
              <tbody>
                {cores.map((c) => (
                  <tr key={`${c.project_id}-${c.role}`}>
                    <td className="font-medium">{KERNEL_LABEL[c.project_id] ?? c.project_id}</td>
                    <td className="text-muted">{c.role}</td>
                    <td>{c.installed ? <Badge tone="ok">已安装</Badge> : <Badge>未安装</Badge>}</td>
                    <td><StatusPill state={c.service_status} /></td>
                    <td>
                      {c.config_valid === null ? <span className="text-muted">—</span>
                        : c.config_valid ? <Badge tone="ok">通过</Badge> : <Badge tone="bad">失败</Badge>}
                    </td>
                    <td className="text-right tabular-nums">{c.node_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {isServer && can('share.manage') && (
        <Card>
          <CardHeader title="分享服务" icon={<Share2 size={14} />}
            subtitle="独立服务，不是代理内核"
            right={<Link className="btn-ghost btn-sm" to="/sharing">打开</Link>} />
          <div className="flex flex-wrap items-center gap-3 text-[12px]">
            {data?.share_service == null ? (
              <span className="text-muted">未检测</span>
            ) : data.share_service.ok ? (
              <Badge tone="ok">可访问</Badge>
            ) : (
              <Badge tone="bad">不可访问</Badge>
            )}
            {data?.share_service && !data.share_service.ok && (
              <span className="text-muted">{data.share_service.reason}</span>
            )}
          </div>
        </Card>
      )}

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader title="告警" icon={<AlertTriangle size={14} />}
            subtitle={data?.alerts.length ? `${data.alerts.length} 项` : '无异常'} />
          {data?.alerts.length ? (
            <div className="space-y-1.5">
              {data.alerts.slice(0, 6).map((a, i) => (
                <div key={i} className={clsx(
                  'flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-[12px]',
                  a.level === 'critical'
                    ? 'border-red-500/30 bg-red-500/8 text-red-300'
                    : 'border-amber-500/30 bg-amber-500/8 text-amber-300')}>
                  <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                  <span>{a.message}</span>
                </div>
              ))}
            </div>
          ) : (
            <div className="text-[12px] text-muted">一切正常</div>
          )}
        </Card>

        <Card>
          <CardHeader title="最近异常" icon={<Activity size={14} />}
            subtitle="失败的任务"
            right={<Link className="btn-ghost btn-sm" to="/operations">全部</Link>} />
          {data?.recent_errors.length ? (
            <div className="space-y-1.5">
              {data.recent_errors.map((t) => (
                <div key={t.id} className="rounded-lg border border-line px-2.5 py-1.5 text-[12px]">
                  <div className="truncate font-medium">{t.title || t.action}</div>
                  <div className="truncate text-[11px] text-muted">
                    {fmtTime(t.ended_at ?? t.created_at)} · {t.error || '无详情'}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="text-[12px] text-muted">没有失败记录</div>
          )}
        </Card>
      </div>
    </div>
  )
}
