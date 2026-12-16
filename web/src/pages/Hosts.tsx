import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  AlertTriangle, ArrowLeft, Boxes, ChevronRight, RefreshCw, Server, ShieldCheck,
} from 'lucide-react'
import {
  api, fmtTime, KERNEL_LABEL, type CoreState, type Host,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, HostLinkBadge, KV, LoadingState, PageHeader,
  Spinner, useToast,
} from '../components/ui'

interface HostsResp { hosts: Host[] }

function coreTitle(c: Partial<CoreState>): string {
  const pid = String(c.project_id || '')
  return KERNEL_LABEL[pid] ?? pid
}

/** 服务器与客户端（Server 导航）。
 *
 *  当前版本是**单机双角色**：一个 PCC 实例只执行本机任务；历史远程 host
 *  记录会原样保留为只读，不会再被后端合并成本机。所以这里不提供"添加远程
 *  SSH 主机"表单，而是把本机状态、指标、内核摘要列清楚，并明确说明多台
 *  服务器应各自安装实例。
 */
export default function Hosts() {
  const { hostId } = useParams()
  const { role } = useStore()
  const { push } = useToast()
  const [hosts, setHosts] = useState<Host[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [scanning, setScanning] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<HostsResp>('/api/hosts')
      setHosts(r.hosts ?? [])
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => { void load() }, [load])

  const scan = async (h: Host) => {
    setScanning(h.id)
    try {
      const r = await api.post<{ ok?: boolean; cores?: number; nodes?: number }>(
        `/api/hosts/${encodeURIComponent(h.id)}/scan`)
      push('ok', `扫描完成：内核 ${r.cores ?? 0}，节点 ${r.nodes ?? 0}`)
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setScanning('')
    }
  }

  const local = useMemo(() => hosts.find((h) => h.kind === 'local') ?? null, [hosts])

  if (hostId) {
    const host = hosts.find((h) => h.id === hostId) ?? null
    if (loading && !host) return <Card><LoadingState label="正在读取服务器信息…" /></Card>
    if (!host) {
      return (
        <div className="space-y-4">
          <PageHeader title="服务器详情" />
          <EmptyState icon={<Server size={18} />} title="没有找到这台服务器"
            hint="该记录不存在；历史远程记录不会再被合并进本机"
            action={<Link to="/hosts" className="btn-outline btn-sm"><ArrowLeft size={12} /> 返回服务器列表</Link>} />
        </div>
      )
    }
    const isLocal = host.kind === 'local'
    return (
      <div className="space-y-4">
        <PageHeader
          title={`服务器 · ${host.name}`}
          subtitle={`${isLocal ? '本机' : '历史远程记录'} · 执行方式 ${host.transport || 'local'}`}
          badge={<Badge tone={isLocal ? 'accent' : 'warn'}>{isLocal ? '本机' : '历史记录'}</Badge>}
          actions={<>
            <Link to="/hosts" className="btn-outline btn-sm"><ArrowLeft size={12} /> 返回列表</Link>
            {isLocal && (
              <button className="btn-primary btn-sm" onClick={() => void scan(host)} disabled={scanning === host.id}>
                {scanning === host.id ? <Spinner /> : <RefreshCw size={12} />} 扫描本机
              </button>
            )}
          </>}
        />
        {!isLocal && (
          <div className="rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-[11.5px] leading-relaxed text-warn">
            <AlertTriangle size={12} className="mr-1 inline" />
            当前版本不执行远程主机任务：这条历史记录会原样保留为只读，不会被并入本机。
            要管理多台服务器，请分别在每台机器上安装自己的 PCC 实例。
          </div>
        )}
        <HostSummary host={host} />
        <HostCores host={host} />
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="服务器与客户端"
        subtitle="当前实例只管理所在机器；多台服务器请各自安装 PCC 实例"
        badge={<Badge tone={role === 'server' ? 'accent' : 'info'}>{role === 'server' ? 'Server' : 'Client'}</Badge>}
        actions={<button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
          {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
        </button>}
      />

      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        <ShieldCheck size={12} className="mr-1 inline" />
        单机双角色：本页不提供「添加远程 SSH 主机」表单（当前后端没有多主机执行能力；历史远程
        记录只读保留，不会并入本机）。本机或历史记录的状态/客户端/内核均在对应页面操作。
      </div>

      {err && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[11.5px] text-danger">
          读取服务器列表失败：{err}
        </div>
      )}

      {loading && hosts.length === 0 ? (
        <Card><LoadingState label="正在读取服务器列表…" /></Card>
      ) : hosts.length === 0 ? (
        <Card>
          <EmptyState icon={<Server size={18} />} title="还没有服务器记录"
            hint="PCC 启动时会自动建立本机记录；如果刚装好还没成功启动，请先检查服务。"
            action={<button className="btn-outline btn-sm" onClick={() => void load()}>重新读取</button>} />
        </Card>
      ) : (
        <div className="space-y-3">
          {hosts.map((h) => (
            <Card key={h.id}>
              <CardHeader
                title={<span className="flex flex-wrap items-center gap-2">
                  <Server size={14} className="text-muted" />
                  {h.name}
                  <Badge tone={h.kind === 'local' ? 'accent' : 'warn'}>
                    {h.kind === 'local' ? '本机' : '历史远程记录'}
                  </Badge>
                  <HostLinkBadge online={Boolean(h.online)} lastScanAt={h.last_scan_at}
                    transport={h.transport} reason={h.online_reason} />
                </span>}
                subtitle={`id ${h.id} · ${h.os || '系统未知'} · ${h.arch || '—'} · 上次清点 ${
                  h.last_scan_at ? fmtTime(h.last_scan_at) : '未清点'}`}
                right={<Link to={`/hosts/${encodeURIComponent(h.id)}`}
                  className="btn-outline btn-sm">详情 <ChevronRight size={12} /></Link>}
              />
              <HostSummary host={h} compact />
              <div className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-2.5">
                <Link to="/cores" className="btn-outline btn-sm"><Boxes size={12} /> 内核管理</Link>
                <Link to="/clients" className="btn-outline btn-sm"><ShieldCheck size={12} /> 客户端状态</Link>
                {h.kind === 'local' && (
                  <button className="btn-ghost btn-sm" onClick={() => void scan(h)} disabled={scanning === h.id}>
                    {scanning === h.id ? <Spinner /> : <RefreshCw size={12} />} 扫描本机
                  </button>
                )}
              </div>
            </Card>
          ))}
        </div>
      )}

      {local && (
        <div className="text-[11px] leading-relaxed text-faint">
          本机记录：{local.name}（{local.id}）。客户端状态读取自本机四个客户端；服务器上的
          远程执行能力不在当前产品范围内。
        </div>
      )}
    </div>
  )
}

function HostSummary({ host, compact = false }: { host: Host; compact?: boolean }) {
  const m = host.metrics
  const cpu = m?.cpu != null ? `${m.cpu}%` : '—'
  const mem = m?.mem != null ? `${m.mem}%` : '—'
  const disk = m?.disk != null ? `${m.disk}%` : '—'
  const installed = (host.cores ?? []).filter((c) => c.installed).length
  const total = (host.cores ?? []).length
  return (
    <div className="grid gap-x-5 gap-y-0 px-4 py-2 text-[11px] sm:grid-cols-3">
      <div>
        <KV k="执行方式" v={host.exec?.transport === 'ssh' ? 'SSH' : '本机'} />
        <KV k="待处理任务" v={String(host.pending_tasks ?? 0)} />
      </div>
      <div>
        <KV k="CPU / 内存 / 磁盘" v={`${cpu} / ${mem} / ${disk}`} />
        <KV k="节点总数" v={String((host.cores ?? []).reduce((n, c) => n + Number(c.node_count ?? 0), 0))} />
      </div>
      <div>
        <KV k="已安装内核" v={total ? `${installed} / ${total}` : '—'} />
        <KV k="IP" v={host.ipv4 || host.ipv6 || '—'} mono />
      </div>
      {!compact && host.notes ? (
        <div className="text-[10.5px] leading-relaxed text-faint sm:col-span-3">{host.notes}</div>
      ) : null}
    </div>
  )
}

function HostCores({ host }: { host: Host }) {
  const rows = host.cores ?? []
  return (
    <Card>
      <CardHeader title="本机内核快照" icon={<Boxes size={13} />} dense
        subtitle="来自最近一次清点（DB 快照）；实时状态看内核管理" />
      {rows.length === 0 ? (
        <EmptyState compact icon={<Boxes size={18} />} title="还没有清点结果"
          hint="点上面的「扫描本机」重新探测。"
          action={host.kind === 'local'
            ? <Link to="/cores" className="btn-outline btn-sm">去内核管理</Link> : undefined} />
      ) : (
        <div className="divide-y divide-line">
          {rows.map((c, i) => (
            <div key={`${c.project_id}-${c.role}-${i}`} className="flex flex-wrap items-center gap-2 px-4 py-2 text-[11.5px]">
              <span className="font-medium">{coreTitle(c)}</span>
              <Badge tone={c.role === 'server' ? 'accent' : 'info'}>{c.role === 'server' ? '服务端' : '客户端'}</Badge>
              <Badge tone={c.installed ? 'ok' : 'neutral'}>{c.installed ? '已安装' : '未安装'}</Badge>
              <span className="text-muted">服务：{c.service_status || '—'}</span>
              <span className="text-muted">节点：{c.node_count ?? 0}</span>
              <span className="text-faint">版本：{c.project_version || c.engine_version || '—'}</span>
              {c.last_error && <span className="text-danger">{c.last_error}</span>}
            </div>
          ))}
        </div>
      )}
    </Card>
  )
}
