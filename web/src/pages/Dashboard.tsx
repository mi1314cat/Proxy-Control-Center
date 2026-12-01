import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { ArrowRight, CheckCircle2, ChevronDown, KeyRound, Server, Wrench, XCircle } from 'lucide-react'
import {
  api, KERNELS, KERNEL_LABEL, timeAgo,
  type CoreState, type PullKey, type PullLogEntry, type TaskRow,
} from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, EmptyState, KV, ProjectMark, Spinner, StatusPill } from '../components/ui'

interface Dash {
  totals: { hosts: number; hosts_online: number; nodes: number; kernels: number
    services: number; cores_installed: number; cores_failed: number; tasks_running: number }
  hosts: { id: string; name: string; online: boolean; cores: CoreState[] }[]
  shares: { total: number; active: number; disabled: number }
  running_tasks: TaskRow[]
  recent_tasks: TaskRow[]
}

export default function Dashboard() {
  const { projects, hosts } = useStore()
  const [d, setD] = useState<Dash | null>(null)
  const [keys, setKeys] = useState<PullKey[]>([])
  const [log, setLog] = useState<PullLogEntry[]>([])
  const [err, setErr] = useState('')

  useEffect(() => {
    const load = async () => {
      try {
        const [dash, k, l] = await Promise.all([
          api.get<Dash>('/api/dashboard'),
          api.get<{ keys: PullKey[] }>('/api/pull-keys'),
          api.get<{ entries: PullLogEntry[] }>('/api/pull-log?limit=8'),
        ])
        setD(dash); setKeys(k.keys ?? []); setLog(l.entries ?? []); setErr('')
      } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
    }
    void load()
    const t = setInterval(load, 8000)
    return () => clearInterval(t)
  }, [])

  if (err && !d) return <div className="text-sm text-red-400">{err}</div>
  if (!d) return <div className="flex items-center gap-2 text-sm text-muted"><Spinner /> 加载中…</div>

  const shareHosts = d.hosts.filter((h) =>
    h.cores.some((c) => c.project_id === 'share-service' && c.installed))
  const readyKeys = keys.filter((k) => k.state === 'ready').length
  const usedKeys = keys.filter((k) => k.state === 'used').length
  const okPulls = log.filter((e) => e.result === 'ok').length

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="代理内核" value={String(d.totals.kernels)}
          hint="Xray / Mihomo / Sing-box / Hysteria2" to="/cores" />
        <Stat label="已安装内核实例" value={String(d.totals.cores_installed)}
          hint={`${d.totals.nodes} 个节点`} to="/nodes" />
        <Stat label="可用拉取密钥" value={String(readyKeys)}
          hint={`已用 ${usedKeys} · 成功拉取 ${okPulls}`}
          to="/pull" tone={readyKeys ? 'ok' : undefined} />
        <Stat label="分享服务" value={shareHosts.length ? '运行中' : '未部署'}
          hint={`${d.shares.active} 条有效分享`} to="/sharing"
          tone={shareHosts.length ? 'ok' : 'warn'} />
      </div>

      <Card>
        <CardHeader title="内核状态"
          subtitle="四个代理内核；分享服务是独立服务，单独在右侧"
          right={<Link className="btn-ghost btn-sm" to="/cores">管理 <ArrowRight size={13} /></Link>} />
        <div className="overflow-x-auto scroll-thin">
          <table className="w-full min-w-[640px]">
            <thead className="bg-elevated/40">
              <tr>
                <th className="th">内核</th>
                {d.hosts.map((h) => (
                  <th key={h.id} className="th text-center" title={`${h.name}${h.online ? ' · 在线' : ' · 离线'}`}>
                    <span className="inline-flex items-center gap-1.5">
                      <span className={clsx('h-1.5 w-1.5 rounded-full',
                        h.online ? 'bg-emerald-500' : 'bg-red-500')} />
                      {h.name}
                    </span>
                  </th>
                ))}
                <th className="th text-right">协议</th>
              </tr>
            </thead>
            <tbody>
              {KERNELS.map((kid) => {
                const p = projects.find((x) => x.id === kid)
                return (
                  <tr key={kid} className="row">
                    <td className="td">
                      <div className="flex items-center gap-2">
                        <ProjectMark projectId={kid} name={KERNEL_LABEL[kid]} size="sm" />
                        <span className="text-[12.5px] font-medium">{KERNEL_LABEL[kid]}</span>
                      </div>
                    </td>
                    {d.hosts.map((h) => {
                      const c = h.cores.find((x) => x.project_id === kid && x.installed)
                      if (!c || !c.installed) {
                        // 未安装保持安静：只一个灰色占位，细节放到 title
                        return <td key={h.id} className="td text-center">
                          <span className="text-[11px] text-muted/60" title="未安装">—</span>
                        </td>
                      }
                      return (
                        <td key={h.id} className="td text-center">
                          <div className="flex flex-col items-center gap-1">
                            <StatusPill state={c.service_status} />
                            <Link to={`/cores/${kid}?host=${h.id}`}
                              className="font-mono text-[10px] text-muted hover:text-accent">
                              {c.node_count} 节点
                            </Link>
                          </div>
                        </td>
                      )
                    })}
                    <td className="td text-right">
                      <span className="text-[10.5px] text-muted">
                        {p?.roles?.server?.protocols?.length ?? 0} 种
                      </span>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="grid gap-4 xl:grid-cols-3">
        <div className="xl:col-span-2">
          <Card>
            <CardHeader title="客户端拉取" subtitle="一个链接拉走四个内核的客户端配置，密钥一次性"
              right={<Link className="btn-ghost btn-sm" to="/pull">生成 / 日志 <ArrowRight size={13} /></Link>} />
            {log.length === 0 ? (
              <EmptyState icon={<KeyRound size={18} />} title="还没有拉取记录"
                hint="生成一条密钥，在客户端执行 proxyctl pull <key> 即可拉取。" />
            ) : (
              <div className="divide-y divide-line/60">
                {log.slice(0, 6).map((e) => (
                  <div key={e.id} className="flex items-center justify-between gap-3 px-4 py-2">
                    <div className="flex min-w-0 items-center gap-2">
                      {e.result === 'ok'
                        ? <CheckCircle2 size={13} className="shrink-0 text-emerald-500" />
                        : <XCircle size={13} className="shrink-0 text-amber-500" />}
                      <span className="truncate text-[12px]">
                        {e.result === 'ok' ? '拉取成功' : '拉取被拒'}
                        {e.kernels ? ` · ${e.kernels}` : ''}
                      </span>
                    </div>
                    <span className="shrink-0 text-[10.5px] text-muted">{timeAgo(e.ts)}</span>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>

        <Card>
          <CardHeader title="分享服务" subtitle="独立服务，不是代理内核"
            right={<Link className="btn-ghost btn-sm" to="/sharing">打开 <ArrowRight size={13} /></Link>} />
          <div className="space-y-2 p-4">
            {shareHosts.length === 0 ? (
              <div className="text-[11.5px] text-muted">未检测到分享服务。</div>
            ) : shareHosts.map((h) => {
              const c = h.cores.find((x) => x.project_id === 'share-service')
              return (
                <div key={h.id} className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <ProjectMark projectId="share-service" size="sm" />
                    <span className="text-[12px]">{h.name}</span>
                  </div>
                  <StatusPill state={c?.service_status} />
                </div>
              )
            })}
            <div className="grid grid-cols-3 gap-2 pt-2">
              <MiniKV k="总数" v={String(d.shares.total)} />
              <MiniKV k="有效" v={String(d.shares.active)} />
              <MiniKV k="停用" v={String(d.shares.disabled)} />
            </div>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="最近任务"
          right={<Link className="btn-ghost btn-sm" to="/operations">全部 <ArrowRight size={13} /></Link>} />
        {(d.running_tasks.length + d.recent_tasks.length) === 0 ? (
          <EmptyState title="还没有任务" />
        ) : (
          <div className="divide-y divide-line/60">
            {[...d.running_tasks, ...d.recent_tasks].slice(0, 6).map((t) => (
              <Link key={t.id} to="/operations"
                className="flex items-center justify-between gap-3 px-4 py-2 hover:bg-elevated/50">
                <div className="flex min-w-0 items-center gap-2">
                  {t.project_id && <ProjectMark projectId={t.project_id} size="sm" />}
                  <span className="truncate text-[12px]">{t.title}</span>
                </div>
                <StatusPill state={t.state} />
              </Link>
            ))}
          </div>
        )}
      </Card>

      {/* ============================================================ 高级诊断 */}
      <Card>
        <details className="group">
          <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-[12.5px] font-medium [&::-webkit-details-marker]:hidden">
            <span className="flex min-w-0 items-center gap-2">
              <Wrench size={13} className="shrink-0 text-muted" />
              <span className="truncate">高级诊断（执行器 / 脚本缓存路径 / 原始版本号）</span>
            </span>
            <ChevronDown size={14} className="shrink-0 text-muted transition-transform group-open:rotate-180" />
          </summary>
          <div className="divide-y divide-line/60 border-t border-line/70">
            {hosts.length === 0 && (
              <div className="px-4 py-3 text-[11.5px] text-muted">还没有主机。</div>
            )}
            {hosts.map((h) => {
              const installed = (h.cores ?? []).filter((c) => c.installed)
              return (
                <div key={h.id} className="px-4 py-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Server size={13} className="text-muted" />
                    <span className="text-[12.5px] font-medium">{h.name}</span>
                    <Badge tone={h.online ? 'ok' : 'bad'} dot>{h.online ? '可执行' : '不可达'}</Badge>
                    <Badge tone="neutral">{h.transport === 'ssh' ? 'SSH 执行器' : '本机执行器'}</Badge>
                  </div>
                  <div className="mt-1 grid gap-x-6 sm:grid-cols-2">
                    <KV k="执行器" v={h.exec?.detail ?? '—'} mono />
                    <KV k="脚本缓存目录" v={h.scripts_base || '（默认）'} mono />
                    <KV k="最近采集" v={h.last_scan_at ? timeAgo(h.last_scan_at) : '尚未采集'} />
                    <KV k="已安装内核" v={String(installed.length)} />
                  </div>
                  {installed.length > 0 && (
                    <div className="mt-1 flex flex-wrap gap-1">
                      {installed.map((c) => (
                        <span key={`${c.project_id}/${c.role}`}
                          className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-muted">
                          {c.project_id}/{c.role} · {c.engine_version ?? '版本未知'}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </details>
      </Card>
    </div>
  )
}

function Stat({ label, value, hint, to, tone }:
  { label: string; value: string; hint?: string; to?: string; tone?: 'ok' | 'warn' }) {
  const inner = (
    <div className="card card-hover px-3.5 py-3">
      <div className="text-[11px] text-muted">{label}</div>
      <div className={clsx('mt-1 text-xl font-semibold tabular-nums',
        tone === 'ok' ? 'text-emerald-400' : tone === 'warn' ? 'text-amber-400' : '')}>{value}</div>
      {hint && <div className="mt-0.5 truncate text-[10.5px] text-muted">{hint}</div>}
    </div>
  )
  return to ? <Link to={to}>{inner}</Link> : inner
}

function MiniKV({ k, v }: { k: string; v: string }) {
  return (
    <div className="rounded-lg border border-line px-2 py-1.5 text-center">
      <div className="text-[10px] text-muted">{k}</div>
      <div className="font-mono text-[13px]">{v}</div>
    </div>
  )
}
