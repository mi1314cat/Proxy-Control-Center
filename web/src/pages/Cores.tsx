import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { Boxes, ChevronRight, RefreshCw } from 'lucide-react'
import { api, timeAgo, type CoreState } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, ProjectMark, Spinner, StatusPill,
} from '../components/ui'

interface CoreRow extends CoreState { host_name?: string; online?: boolean }

/** 本机 = kind=local 的那台（PCC 自己所在机器）。客户端机器上默认只看本机，
 *  不再把其它服务器（含离线的）堆进内核卡片里。 */
function localHostId(hosts: { id: string; kind?: string }[]): string {
  return hosts.find((h) => h.kind === 'local')?.id ?? ''
}

export default function Cores() {
  const { projects, hosts } = useStore()
  const [rows, setRows] = useState<CoreRow[]>([])
  const [loading, setLoading] = useState(true)
  const [scope, setScope] = useState<'local' | 'all'>('local')
  const localId = localHostId(hosts)

  const load = async () => {
    setLoading(true)
    try {
      const r = await api.get<{ cores: CoreRow[] }>('/api/cores')
      setRows(r.cores ?? [])
    } finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-[12px] text-muted">
          四个代理项目 + 分享服务。每个项目都有独立的服务端 / 客户端实例。
        </div>
        <div className="flex items-center gap-1.5">
          <div className="flex rounded-lg border border-line p-0.5 text-[11.5px]">
            {([['local', '只看本机'], ['all', '全部主机']] as const).map(([k, label]) => (
              <button key={k} onClick={() => setScope(k)}
                className={clsx('rounded px-2 py-1 transition-colors',
                  scope === k ? 'bg-accent/15 text-accent' : 'text-muted hover:text-ink')}>
                {label}
              </button>
            ))}
          </div>
          <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
          </button>
        </div>
      </div>

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {projects.filter((p) => p.kind !== 'service').map((p) => {
          const all = rows.filter((r) => r.project_id === p.id)
          const mine = scope === 'all' || !localId
            ? all
            : all.filter((r) => r.host_id === localId)
          const others = all.filter((r) => !mine.includes(r))
          const installed = mine.filter((r) => r.installed)
          const anyFailed = installed.some((r) => ['failed', 'inactive', 'dead'].includes(r.service_status ?? ''))
          return (
            <Card key={p.id} className="card-hover">
              <div className="flex items-start gap-3 p-4">
                <ProjectMark projectId={p.id} name={p.name} size="lg" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <Link to={`/cores/${p.id}`} className="truncate text-sm font-semibold hover:text-accent">
                      {p.name}
                    </Link>
                    {installed.length === 0 && <Badge tone="neutral">未安装</Badge>}
                    {anyFailed && <Badge tone="bad">服务异常</Badge>}
                  </div>
                  <div className="mt-0.5 line-clamp-2 text-[11px] leading-relaxed text-muted">{p.summary}</div>
                  <div className="mt-2 flex flex-wrap gap-1">
                    <Badge tone="neutral">{p.roles.server?.protocols?.length ?? 0} 种协议</Badge>
                    {installed.length > 0 && (
                      <Badge tone={anyFailed ? 'bad' : 'ok'}>
                        {anyFailed ? '有服务异常' : '运行正常'}
                      </Badge>
                    )}
                  </div>
                </div>
              </div>
              <div className="border-t border-line/70">
                {mine.length === 0 ? (
                  <div className="px-4 py-3 text-[11px] text-muted">
                    本机还没有上报该项目。打开「{p.name}」详情即可安装。
                  </div>
                ) : (
                  mine.map((r) => (
                    <Link key={r.host_id + r.role} to={`/cores/${p.id}?host=${r.host_id}&role=${r.role}`}
                      className="flex items-center gap-2 border-t border-line/60 px-4 py-2 first:border-t-0 hover:bg-elevated/50">
                      <span className={clsx('h-1.5 w-1.5 rounded-full',
                        !r.installed ? 'bg-slate-500'
                          : r.service_status === 'active' ? 'bg-emerald-500'
                            : r.service_status === 'failed' ? 'bg-red-500' : 'bg-amber-500')} />
                      <span className="truncate text-[12px]">{r.host_name ?? r.host_id}</span>
                      <span className={clsx('rounded border px-1 py-0.5 text-[9.5px]',
                        r.role === 'server'
                          ? 'border-accent/40 text-accent'
                          : 'border-sky-500/40 text-sky-400')}>
                        {r.role === 'server' ? '服务端' : '客户端'}
                      </span>
                      {r.installed && <span className="text-[10.5px] text-muted">{r.node_count} 节点</span>}
                      {!r.online && <Badge tone="bad">离线</Badge>}
                      <ChevronRight size={12} className="ml-auto text-muted" />
                    </Link>
                  ))
                )}
                {scope === 'local' && others.length > 0 && (
                  <div className="border-t border-line/60 px-4 py-2 text-[10.5px] text-muted">
                    另有 {others.length} 条记录来自其它主机（切到「全部主机」查看）
                  </div>
                )}
              </div>
            </Card>
          )
        })}
      </div>

      {hosts.length === 0 && (
        <Card>
          <EmptyState icon={<Boxes size={18} />} title="还没有主机"
            hint="先在本机安装四个原项目，再用「扫描」采集内核状态。"
            action={<Link className="btn-primary btn-sm" to="/hosts">去添加主机</Link>} />
        </Card>
      )}
    </div>
  )
}
