import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle, ChevronRight, MonitorSmartphone, RefreshCw, ShieldCheck,
} from 'lucide-react'
import {
  api, fmtTime, KERNEL_LABEL, type Host,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, KV, LoadingState, PageHeader, Spinner,
} from '../components/ui'

interface ClientLan {
  supported?: boolean
  status?: string
  port?: number | null
  url_masked?: string
  notes?: string
}

interface ClientSnap {
  client_id: string
  status: string
  error?: string
  installed: boolean
  project_version?: string
  engine_version?: string
  service_name?: string
  service_status?: string
  node_count?: number
  config_path?: string
  install_dir?: string
  config_mtime?: number | null
  lan?: ClientLan
  last_error?: string
  notes?: string[]
  field_errors?: Record<string, string>
  checked_at?: number
  subscription_count?: number
}

interface ClientsResp {
  clients: Record<string, ClientSnap>
  summary?: { total?: number; ok?: number; not_installed?: number; failed?: number
    unsupported?: number; unverified?: number }
  client_ids?: string[]
  host?: { id: string; name: string; transport?: string }
}

const CLIENT_STATUS: Record<string, { label: string; tone: 'ok' | 'warn' | 'bad' | 'neutral' | 'info' }> = {
  ok: { label: '正常', tone: 'ok' },
  not_installed: { label: '未安装', tone: 'warn' },
  failed: { label: '读取失败', tone: 'bad' },
  unsupported: { label: '不支持', tone: 'neutral' },
  unverified: { label: '未验证', tone: 'neutral' },
}

/** 客户端状态：本机四个客户端的安装、服务、节点与局域网分发摘要。
 *
 *  数据全部来自 `/api/hosts/{id}/clients`（只读；失败按客户端隔离，失败原因
 *  原样显示，不伪造"正常"）。当前版本只有本机一行，所以默认 host=本机。
 */
export default function Clients() {
  const { role } = useStore()
  const [params, setParams] = useSearchParams()
  const [hosts, setHosts] = useState<Host[]>([])
  const [resp, setResp] = useState<ClientsResp | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')

  const localId = useMemo(
    () => hosts.find((h) => h.kind === 'local')?.id ?? hosts[0]?.id ?? 'local', [hosts])
  const hostId = params.get('host') || localId

  const loadHosts = useCallback(async () => {
    try {
      const r = await api.get<{ hosts: Host[] }>('/api/hosts')
      setHosts(r.hosts ?? [])
    } catch { /* host 列表失败时仍可读 local */ }
  }, [])

  const load = useCallback(async (id: string) => {
    setLoading(true)
    setErr('')
    try {
      const r = await api.get<ClientsResp>(`/api/hosts/${encodeURIComponent(id)}/clients`)
      setResp(r)
    } catch (e) {
      setResp(null)
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadHosts() }, [loadHosts])
  useEffect(() => { void load(hostId) }, [hostId, load])

  const ids = resp?.client_ids?.length ? resp.client_ids
    : Object.keys(resp?.clients ?? {})
  const summary = resp?.summary ?? {}
  const hostName = resp?.host?.name || hosts.find((h) => h.id === hostId)?.name || hostId

  return (
    <div className="space-y-4">
      <PageHeader
        title="客户端状态"
        subtitle={`${hostName} · 四个客户端的安装/服务/节点与局域网分发（只读）`}
        badge={<Badge tone={role === 'server' ? 'accent' : 'info'}>{role === 'server' ? 'Server' : 'Client'}</Badge>}
        actions={<button className="btn-outline btn-sm" onClick={() => void load(hostId)} disabled={loading}>
          {loading ? <Spinner /> : <RefreshCw size={13} />} 重新读取
        </button>}
      />

      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px]">
        <MonitorSmartphone size={12} className="text-muted" />
        <span className="text-muted">主机</span>
        {hosts.length > 1 ? (
          <select className="input h-7 w-auto text-[11.5px]" value={hostId}
            onChange={(e) => setParams({ host: e.target.value })}>
            {hosts.map((h) => (
              <option key={h.id} value={h.id}>{h.name}{h.kind === 'local' ? '（本机）' : ''}</option>
            ))}
          </select>
        ) : (
          <Badge tone="accent">{hostName}{localId === hostId ? ' · 本机' : ''}</Badge>
        )}
        <span className="ml-auto flex flex-wrap items-center gap-2 text-[11px]">
          <Badge tone="ok" dot>正常 {summary.ok ?? 0}</Badge>
          <Badge tone="warn" dot>未安装 {summary.not_installed ?? 0}</Badge>
          <Badge tone="bad" dot>失败 {summary.failed ?? 0}</Badge>
        </span>
      </div>

      {err && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[11.5px] leading-relaxed text-danger">
          <AlertTriangle size={12} className="mr-1 inline" />
          读取客户端状态失败：{err}
        </div>
      )}

      {loading && !resp ? (
        <Card><LoadingState label="正在读取四个客户端状态（本机探测，可能需要几秒）…" /></Card>
      ) : !resp ? (
        <Card><EmptyState icon={<MonitorSmartphone size={18} />} title="读不到客户端状态"
          hint="确认 PCC 服务正在运行，或先到「服务器与客户端」检查本机记录。"
          action={<button className="btn-outline btn-sm" onClick={() => void load(hostId)}>重试</button>} /></Card>
      ) : ids.length === 0 ? (
        <Card><EmptyState icon={<MonitorSmartphone size={18} />} title="没有客户端数据"
          hint="后端没有返回四个客户端中的任何一个。" /></Card>
      ) : (
        <div className="grid gap-3 lg:grid-cols-2">
          {ids.map((id) => {
            const s = resp.clients?.[id]
            if (!s) return null
            const st = CLIENT_STATUS[s.status] ?? { label: s.status || '未知', tone: 'neutral' as const }
            const lan = s.lan
            return (
              <Card key={id}>
                <CardHeader
                  title={<span className="flex flex-wrap items-center gap-2">
                    <span>{KERNEL_LABEL[id] ?? id}</span>
                    <Badge tone={st.tone} dot>{st.label}</Badge>
                    <Badge tone={s.installed ? 'ok' : 'neutral'}>{s.installed ? '已安装' : '未安装'}</Badge>
                    {s.service_status && <Badge tone={s.service_status === 'active' ? 'ok' : 'neutral'}>
                      {s.service_status === 'active' ? '运行中' : s.service_status}
                    </Badge>}
                  </span>}
                  subtitle={`客户端 ${id} · 读取于 ${s.checked_at ? fmtTime(s.checked_at) : '—'}`}
                />
                <div className="space-y-0.5 px-4 py-2 text-[11px]">
                  <KV k="版本" v={s.project_version || s.engine_version || '—'} />
                  <KV k="服务单元 / 状态" v={`${s.service_name || '—'} · ${s.service_status || '—'}`} mono />
                  <KV k="节点数" v={String(s.node_count ?? 0)} />
                  <KV k="配置路径" v={s.config_path || '—'} mono />
                  <KV k="安装目录" v={s.install_dir || '—'} mono />
                  {s.error && (
                    <div className="mt-1 rounded-md border border-danger/25 bg-danger-soft px-2 py-1 text-[10.5px] leading-relaxed text-danger">
                      读取失败：{s.error}
                    </div>
                  )}
                  {s.last_error && s.last_error !== s.error && (
                    <div className="mt-1 rounded-md border border-danger/25 bg-danger-soft px-2 py-1 text-[10.5px] leading-relaxed text-danger">
                      {s.last_error}
                    </div>
                  )}
                  {lan?.supported && (
                    <div className="mt-1 rounded-md border border-line bg-elevated px-2 py-1 text-[10.5px] leading-relaxed text-muted">
                      局域网分发：{lan.status || '—'}
                      {lan.url_masked ? <span className="ml-1 font-mono text-[10px]">{lan.url_masked}</span> : null}
                      {lan.notes ? <div>{lan.notes}</div> : null}
                    </div>
                  )}
                  {(s.notes ?? []).map((n, i) => (
                    <div key={i} className="text-[10.5px] leading-relaxed text-muted">{n}</div>
                  ))}
                  {s.field_errors && Object.keys(s.field_errors).length > 0 && (
                    <details className="mt-1 text-[10.5px] text-faint">
                      <summary className="cursor-pointer select-none">
                        高级 / 详情：{Object.keys(s.field_errors).length} 项字段未读到
                      </summary>
                      <ul className="mt-1 space-y-0.5">
                        {Object.entries(s.field_errors).map(([k, v]) => (
                          <li key={k}>· {k}：{v}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}

      {!loading && resp && (summary.not_installed ?? 0) > 0 && role === 'client' && (
        <div className="text-[11.5px] text-muted">
          有客户端未安装：
          <Link to="/setup" className="ml-1 inline-flex items-center gap-1 font-medium text-accent-ink">
            去一键安装 <ChevronRight size={12} />
          </Link>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 text-[11px] text-faint">
        <ShieldCheck size={12} />
        数据来自本机真实探测（systemd / 配置文件 / 内核台账），不显示未读到的字段；失败原因按客户端隔离。
        <Link to="/hosts" className="ml-1 inline-flex items-center gap-1 text-accent-ink">
          服务器与客户端 <ChevronRight size={12} />
        </Link>
      </div>
    </div>
  )
}
