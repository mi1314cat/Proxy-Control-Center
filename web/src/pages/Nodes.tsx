import React, { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import clsx from 'clsx'
import { Filter, Network, RefreshCw, Search, Trash2, X } from 'lucide-react'
import { api, type Host, type NodeRow } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, Field, KV, Modal, ProjectMark, Spinner,
  StatusPill, useToast,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

export default function Nodes() {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const [sp, setSp] = useSearchParams()
  const [rows, setRows] = useState<NodeRow[]>([])
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [detail, setDetail] = useState<NodeRow | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [confirmDel, setConfirmDel] = useState(false)

  const fHost = sp.get('host') ?? ''
  const fProj = sp.get('project') ?? ''
  const fRole = sp.get('role') ?? ''
  const fProto = sp.get('protocol') ?? ''

  const setFilter = (k: string, v: string) => {
    const n = new URLSearchParams(sp)
    if (v) n.set(k, v); else n.delete(k)
    setSp(n, { replace: true })
  }

  const load = async () => {
    setLoading(true)
    try {
      const qs = new URLSearchParams()
      if (fHost) qs.set('host_id', fHost)
      if (fProj) qs.set('project_id', fProj)
      if (fRole) qs.set('role', fRole)
      if (fProto) qs.set('protocol', fProto)
      qs.set('limit', '2000')
      const r = await api.get<{ nodes: NodeRow[] }>(`/api/nodes?${qs}`)
      setRows(r.nodes ?? [])
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [fHost, fProj, fRole, fProto])

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    if (!needle) return rows
    return rows.filter((n) =>
      [n.name, n.node_key, n.protocol, n.address, n.host_name]
        .some((v) => String(v ?? '').toLowerCase().includes(needle)))
  }, [rows, q])

  const protocols = useMemo(() =>
    Array.from(new Set(rows.map((r) => r.protocol).filter(Boolean))) as string[], [rows])

  const toggle = (id: string) => {
    setSelected((s) => {
      const n = new Set(s)
      n.has(id) ? n.delete(id) : n.add(id)
      return n
    })
  }

  const bulkDelete = async () => {
    try {
      const r = await api.post<{ task_ids: string[]; skipped: unknown[]; count: number }>(
        '/api/nodes/bulk-delete', { ids: Array.from(selected), confirm: 'node.delete' })
      push('ok', `已下发删除任务（${r.count} 个节点）`)
      setConfirmDel(false); setSelected(new Set())
      if (r.task_ids?.[0]) setTaskId(r.task_ids[0])
      setTimeout(() => void load(), 2500)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="space-y-4">
      {/* filters */}
      <Card>
        <div className="flex flex-col gap-3 p-3 lg:flex-row lg:items-center">
          <div className="relative flex-1">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
            <input className="input pl-8" placeholder="搜索节点名称 / key / 协议 / 地址"
              value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <div className="flex flex-wrap gap-2">
            <select className="input w-auto" value={fHost} onChange={(e) => setFilter('host', e.target.value)}>
              <option value="">全部主机</option>
              {hosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
            <select className="input w-auto" value={fProj} onChange={(e) => setFilter('project', e.target.value)}>
              <option value="">全部内核</option>
              {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
            <select className="input w-auto" value={fRole} onChange={(e) => setFilter('role', e.target.value)}>
              <option value="">全部角色</option>
              <option value="server">服务端</option>
              <option value="client">客户端</option>
            </select>
            <select className="input w-auto" value={fProto} onChange={(e) => setFilter('protocol', e.target.value)}>
              <option value="">全部协议</option>
              {protocols.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
            <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
              {loading ? <Spinner /> : <RefreshCw size={13} />}
            </button>
          </div>
        </div>
        {selected.size > 0 && (
          <div className="flex items-center justify-between gap-2 border-t border-line bg-accent/8 px-3 py-2">
            <span className="text-[12px]">已选择 {selected.size} 个节点</span>
            <div className="flex gap-2">
              <button className="btn-ghost btn-sm" onClick={() => setSelected(new Set())}>
                <X size={12} /> 取消
              </button>
              <button className="btn-danger btn-sm" onClick={() => setConfirmDel(true)}>
                <Trash2 size={12} /> 批量删除
              </button>
            </div>
          </div>
        )}
      </Card>

      <Card>
        <CardHeader title={`节点索引 · ${filtered.length}`}
          subtitle="管理中心只保存展示索引；真实配置与删除逻辑归原项目" />
        {filtered.length === 0 ? (
          <EmptyState icon={<Network size={18} />} title={loading ? '加载中…' : '没有匹配的节点'}
            hint={rows.length === 0 ? 'Agent 上报或创建节点后会出现在这里。' : '试试清除筛选条件。'} />
        ) : (
          <div className="table-wrap">
            <table className="w-full min-w-[980px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th w-8">
                    <input type="checkbox"
                      checked={selected.size === filtered.length && filtered.length > 0}
                      onChange={(e) => setSelected(e.target.checked
                        ? new Set(filtered.map((n) => n.id)) : new Set())} />
                  </th>
                  <th className="th">节点</th>
                  <th className="th">主机</th>
                  <th className="th">内核 / 角色</th>
                  <th className="th">协议</th>
                  <th className="th">传输 / 安全</th>
                  <th className="th">地址</th>
                  <th className="th">状态</th>
                  <th className="th text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((n) => (
                  <tr key={n.id} className={clsx('row', selected.has(n.id) && 'bg-accent/5')}>
                    <td className="td">
                      <input type="checkbox" checked={selected.has(n.id)} onChange={() => toggle(n.id)} />
                    </td>
                    <td className="td max-w-[16rem]">
                      <button className="truncate text-left text-[12.5px] font-medium hover:text-accent"
                        onClick={() => setDetail(n)}>{n.name}</button>
                      <div className="truncate font-mono text-[10px] text-muted">{n.node_key}</div>
                    </td>
                    <td className="td">
                      <Link to={`/hosts/${n.host_id}`} className="text-[12px] hover:text-accent">
                        {n.host_name ?? n.host_id}
                      </Link>
                    </td>
                    <td className="td">
                      <div className="flex items-center gap-1.5">
                        <ProjectMark projectId={n.project_id} size="sm" />
                        <span className="text-[11.5px]">{n.project_id}</span>
                        <Badge tone={n.role === 'server' ? 'accent' : 'info'}>
                          {n.role === 'server' ? 'S' : 'C'}
                        </Badge>
                      </div>
                    </td>
                    <td className="td"><Badge tone="info">{n.protocol ?? '—'}</Badge></td>
                    <td className="td text-[11px] text-muted">{n.transport ?? '—'} / {n.security ?? '—'}</td>
                    <td className="td font-mono text-[11px]">
                      {n.address ? `${n.address}` : '—'}{n.port ? `:${n.port}` : ''}
                    </td>
                    <td className="td">
                      <div className="flex flex-col gap-1">
                        {n.status && <StatusPill state={n.status} />}
                        {n.config_state && n.config_state !== 'ok' && (
                          <Badge tone="warn">{n.config_state}</Badge>
                        )}
                      </div>
                    </td>
                    <td className="td">
                      <div className="flex justify-end gap-1">
                        <button className="btn-ghost btn-sm" onClick={() => setDetail(n)}>详情</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {/* detail drawer */}
      <Modal open={!!detail} onClose={() => setDetail(null)} title={
        detail && (
          <div className="flex items-center gap-2">
            <ProjectMark projectId={detail.project_id} size="sm" />
            <span>{detail.name}</span>
            <Badge tone={detail.role === 'server' ? 'accent' : 'info'}>
              {detail.role === 'server' ? '服务端' : '客户端'}
            </Badge>
          </div>
        )
      } width="lg" footer={
        <>
          <button className="btn-outline" onClick={() => setDetail(null)}>关闭</button>
          <Link className="btn-outline" to={`/cores/${detail?.project_id}?host=${detail?.host_id}&role=${detail?.role}`}>
            打开内核页
          </Link>
        </>
      }>
        {detail && (
          <div className="space-y-3">
            <div className="grid gap-x-6 sm:grid-cols-2">
              <KV k="节点 Key" v={detail.node_key} mono />
              <KV k="协议" v={detail.protocol ?? '—'} />
              <KV k="传输" v={detail.transport ?? '—'} />
              <KV k="安全" v={detail.security ?? '—'} />
              <KV k="地址" v={detail.address ?? '—'} mono />
              <KV k="端口" v={String(detail.port ?? '—')} mono />
              <KV k="所属主机" v={detail.host_name ?? detail.host_id} />
              <KV k="状态" v={<StatusPill state={detail.status} />} />
              <KV k="配置状态" v={detail.config_state ?? '—'} />
              <KV k="分享状态" v={detail.share_state ?? '—'} />
            </div>
            <Field label="源配置引用（只读）" hint="管理中心不持有第二份真实配置">
              <div className="rounded-lg bg-elevated/60 p-2.5 font-mono text-[11px] break-all">
                {detail.source_config_ref ?? '—'}
              </div>
            </Field>
            <div className="rounded-lg border border-line bg-elevated/40 px-3 py-2 text-[11px] leading-relaxed text-muted">
              编辑与删除都通过该项目的 Adapter 调用原项目入口完成。若原项目没有可机器调用的删除方式，
              管理中心会明确报错而不是直接改配置文件。
            </div>
          </div>
        )}
      </Modal>

      {/* bulk delete confirm */}
      <Modal open={confirmDel} onClose={() => setConfirmDel(false)} title="批量删除节点"
        footer={<>
          <button className="btn-outline" onClick={() => setConfirmDel(false)}>取消</button>
          <button className="btn-danger" onClick={() => void bulkDelete()}>
            <Trash2 size={14} /> 确认删除 {selected.size} 个
          </button>
        </>}>
        <div className="space-y-3">
          <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2.5 text-[12px] leading-relaxed text-red-300">
            删除节点会调用各项目自己的删除入口。删除节点不等于卸载内核，也不会影响其他项目或分享服务。
          </div>
          <div className="max-h-48 overflow-auto rounded-lg border border-line scroll-thin">
            {Array.from(selected).map((id) => {
              const n = rows.find((r) => r.id === id)
              return (
                <div key={id} className="flex items-center justify-between gap-2 border-b border-line/60 px-3 py-1.5 last:border-0">
                  <span className="truncate text-[11.5px]">{n?.name ?? id}</span>
                  <span className="shrink-0 text-[10.5px] text-muted">
                    {n?.project_id} · {n?.role === 'server' ? 'S' : 'C'}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      </Modal>

      <TaskDrawer taskId={taskId} onClose={() => { setTaskId(null); void load() }} />
    </div>
  )
}
