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

export default function Cores() {
  const { projects, hosts } = useStore()
  const [rows, setRows] = useState<CoreRow[]>([])
  const [loading, setLoading] = useState(true)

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
      <div className="flex items-center justify-between">
        <div className="text-[12px] text-muted">
          四个代理项目 + 分享服务。每个项目在每台主机上都有独立的服务端 / 客户端实例。
        </div>
        <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
          {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
        </button>
      </div>

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {projects.map((p) => {
          const mine = rows.filter((r) => r.project_id === p.id)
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
                    {(['server', 'client'] as const).map((r) => (
                      <Badge key={r} tone={p.roles[r]?.supported ? 'info' : 'neutral'}>
                        {r === 'server' ? '服务端' : '客户端'}{p.roles[r]?.supported ? '' : ' · 不可用'}
                      </Badge>
                    ))}
                  </div>
                </div>
              </div>
              <div className="border-t border-line/70">
                {mine.length === 0 ? (
                  <div className="px-4 py-3 text-[11px] text-muted">
                    还没有主机上报该项目。到「内核管理 → {p.name}」发起安装。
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
                      <span className="text-[10.5px] text-muted">{r.role === 'server' ? '服务端' : '客户端'}</span>
                      {r.installed && <span className="text-[10.5px] text-muted">{r.node_count} 节点</span>}
                      {!r.online && <Badge tone="bad">离线</Badge>}
                      <ChevronRight size={12} className="ml-auto text-muted" />
                    </Link>
                  ))
                )}
              </div>
            </Card>
          )
        })}
      </div>

      {hosts.length === 0 && (
        <Card>
          <EmptyState icon={<Boxes size={18} />} title="还没有主机"
            hint="先添加主机并安装 Agent，内核状态才会被采集。"
            action={<Link className="btn-primary btn-sm" to="/hosts">去添加主机</Link>} />
        </Card>
      )}
    </div>
  )
}
