import React, { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import QRCode from 'qrcode'
import {
  Ban, Copy, ExternalLink, Link2, QrCode, RefreshCw, RotateCcw, Search, Share2, Trash2,
} from 'lucide-react'
import { api, fmtTime, timeAgo, type ShareRow } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, IconAction, LoadingState, Modal, ProjectMark,
  RowActions, Spinner, useToast,
} from '../components/ui'
import { AsyncButton } from '../components/AsyncButton'
import { TaskDrawer } from '../components/ActionRunner'

const SHARE_PROVIDERS = ['xray', 'mihomo', 'sing-box', 'hysteria2', 'catmi']

export default function Sharing() {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const [rows, setRows] = useState<ShareRow[]>([])
  const [stats, setStats] = useState({ total: 0, active: 0, disabled: 0 })
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')
  const [fProj, setFProj] = useState('')
  const [fState, setFState] = useState('')
  const [qr, setQr] = useState<{ row: ShareRow; svg: string } | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [health, setHealth] = useState<{ ok: boolean; port?: string; providers?: string[] } | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const qs = new URLSearchParams()
      if (fProj) qs.set('project_id', fProj)
      if (fState) qs.set('state', fState)
      const r = await api.get<{ shares: ShareRow[]; stats: typeof stats }>(`/api/shares?${qs}`)
      setRows(r.shares ?? []); setStats(r.stats ?? { total: 0, active: 0, disabled: 0 })
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [fProj, fState])

  /** 分享管理只服务三个完整管理内核；share-service 等非内核条目不显示 */
  const KERNEL_ONLY = ['xray', 'mihomo', 'sing-box']

  const filtered = useMemo(() => {
    const base = rows.filter((r) => KERNEL_ONLY.includes(String(r.project_id ?? '')))
    const n = q.trim().toLowerCase()
    if (!n) return base
    return base.filter((r) =>
      [r.share_id, r.node_id, r.protocol, r.project_id, r.url].some((v) =>
        String(v ?? '').toLowerCase().includes(n)))
  }, [rows, q])

  const grouped = useMemo(() => {
    const g: Record<string, ShareRow[]> = {}
    for (const r of filtered) {
      const k = r.project_id || 'unknown'
      ;(g[k] ??= []).push(r)
    }
    return Object.entries(g).sort((a, b) => a[0].localeCompare(b[0]))
  }, [filtered])

  const doQr = async (row: ShareRow) => {
    try {
      const svg = await QRCode.toString(absoluteUrl(row.url), { type: 'svg', margin: 1, width: 240 })
      setQr({ row, svg })
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }

  /** 行内动作：确认取消 → `false`（按钮回 idle，不闪对勾）；失败 → toast + error 态。 */
  const act = async (row: ShareRow, op: string): Promise<boolean> => {
    const label = { disable: '停用', enable: '启用', revoke: '撤销', regenerate: '重新生成', delete: '删除' }[op] ?? op
    if (['delete', 'regenerate', 'revoke'].includes(op)) {
      if (!window.confirm(`确认对分享 ${row.share_id.slice(0, 12)}… 执行「${label}」？${
        op === 'regenerate' ? '\n旧链接会立即失效。' : op === 'delete' ? '\n该操作不可恢复。' : ''}`)) return false
    }
    try {
      const r = await api.post<{ task_id: string }>(`/api/shares/${row.share_id}/action`,
        { op })
      setTaskId(r.task_id)
      push('ok', `已下发「${label}」`)
      setTimeout(() => void load(), 2500)
      return true
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      push('err', `「${label}」没有下发成功：${msg}`)
      throw new Error(msg)
    }
  }

  return (
    <div className="space-y-4">
      {/* stats */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MiniStat label="分享总数" value={stats.total} />
        <MiniStat label="有效" value={stats.active} tone="ok" />
        <MiniStat label="已停用" value={stats.disabled} tone="warn" />
        <MiniStat label="覆盖内核" value={grouped.length} />
      </div>

      <Card>
        <div className="flex flex-col gap-2 p-3 lg:flex-row lg:items-center">
          <div className="relative flex-1">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
            <input className="input pl-8" placeholder="搜索 token / 节点 / 链接"
              value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <select className="input w-auto" value={fProj} onChange={(e) => setFProj(e.target.value)}>
            <option value="">全部内核</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            <option value="catmi">catmi（历史命名空间）</option>
          </select>
          <select className="input w-auto" value={fState} onChange={(e) => setFState(e.target.value)}>
            <option value="">全部状态</option>
            <option value="active">有效</option>
            <option value="disabled">已停用</option>
          </select>
          <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />}
          </button>
        </div>
        <div className="border-t border-line/70 px-3 py-2 text-[11px] text-muted">
          分享记录由独立的 Share-Service 持有，按 provider（内核命名空间）隔离。
          本页只是索引与操作入口，不会重建或清空既有数据库。
        </div>
      </Card>

      {grouped.length === 0 && loading ? (
        <Card>
          <LoadingState label="正在读取分享记录…" />
        </Card>
      ) : grouped.length === 0 ? (
        <Card>
          <EmptyState icon={<Share2 size={18} />} title="没有分享记录"
            hint="分享由各内核调用 Share-Service 生成；Agent 上报后会出现在这里。" />
        </Card>
      ) : (
        grouped.map(([pid, list]) => {
          const p = projects.find((x) => x.id === pid)
          return (
            <Card key={pid}>
              <CardHeader title={
                <div className="flex items-center gap-2">
                  <ProjectMark projectId={pid} size="sm" />
                  <span>{p?.name ?? pid}</span>
                  <Badge tone="info">{list.length}</Badge>
                </div>
              } subtitle={`provider = ${pid} · 与其他内核的分享相互隔离`} />
              <div className="table-wrap">
                <table className="w-full min-w-[900px]">
                  <thead className="bg-elevated/40">
                    <tr>
                      <th className="th">Token</th>
                      <th className="th">节点 / tag</th>
                      <th className="th">类型</th>
                      <th className="th">链接</th>
                      <th className="th">使用</th>
                      <th className="th">状态</th>
                      <th className="th">创建</th>
                      <th className="th text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((r) => (
                      <tr key={r.id} className="row">
                        <td className="td font-mono text-[11px]">
                          {r.share_id.slice(0, 14)}…
                        </td>
                        <td className="td max-w-[12rem]">
                          <div className="truncate text-[12px]">{r.node_id ?? '—'}</div>
                          <div className="truncate text-[10px] text-muted">{r.protocol ?? '—'}</div>
                        </td>
                        <td className="td text-[11px] text-muted">{(r as any).type ?? 'node'}</td>
                        <td className="td">
                          <div className="flex items-center gap-1">
                            <span className="max-w-[14rem] truncate font-mono text-[10.5px] text-muted">
                              {r.url}
                            </span>
                            <CopyButton text={absoluteUrl(r.url)} label="" />
                          </div>
                        </td>
                        <td className="td font-mono text-[11px]">
                          {r.used_count ?? 0}/{r.max_uses ? r.max_uses : '∞'}
                        </td>
                        <td className="td">
                          {r.state === 'active'
                            ? <Badge tone="ok" dot>有效</Badge>
                            : <Badge tone="warn" dot>已停用</Badge>}
                          {r.expires_at ? (
                            <div className="mt-0.5 text-[10px] text-muted">
                              {r.expires_at * 1000 < Date.now() ? '已过期' : `${fmtTime(r.expires_at)} 到期`}
                            </div>
                          ) : null}
                        </td>
                        <td className="td text-[10.5px] text-muted">{timeAgo(r.created_at)}</td>
                        <td className="td">
                          <RowActions>
                            <IconAction title="二维码" onClick={() => void doQr(r)}>
                              <QrCode size={14} />
                            </IconAction>
                            <a className="btn-ghost btn-sm icon-action" title="打开链接" href={absoluteUrl(r.url)}
                              target="_blank" rel="noreferrer"><ExternalLink size={14} /></a>
                            <AsyncButton variant="ghost" size="sm" className="icon-action"
                              title="重新生成" aria-label="重新生成" icon={<RotateCcw size={14} />}
                              onAction={() => act(r, 'regenerate')} />
                            <AsyncButton variant="ghost" size="sm" className="icon-action"
                              title={r.state === 'active' ? '停用' : '启用'}
                              aria-label={r.state === 'active' ? '停用' : '启用'}
                              icon={r.state === 'active' ? <Ban size={14} /> : <RefreshCw size={14} />}
                              onAction={() => act(r, r.state === 'active' ? 'disable' : 'enable')} />
                            <AsyncButton variant="ghost" size="sm" className="icon-action is-danger"
                              title="删除" aria-label="删除" icon={<Trash2 size={14} />}
                              onAction={() => act(r, 'delete')} />
                          </RowActions>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          )
        })
      )}

      <Modal open={!!qr} onClose={() => setQr(null)} title={
        <div className="flex items-center gap-2"><Link2 size={14} /> 分享二维码</div>
      } width="sm" footer={<button className="btn-primary" onClick={() => setQr(null)}>关闭</button>}>
        {qr && (
          <div className="flex flex-col items-center gap-3">
            <div className="rounded-xl bg-white p-3"
              dangerouslySetInnerHTML={{ __html: qr.svg }} />
            <div className="w-full break-all rounded-lg bg-elevated/60 p-2 text-center font-mono text-[10.5px]">
              {absoluteUrl(qr.row.url)}
            </div>
            <CopyButton text={absoluteUrl(qr.row.url)} label="复制链接" />
            <div className="text-[10.5px] text-muted">provider: {qr.row.project_id}</div>
          </div>
        )}
      </Modal>

      <TaskDrawer taskId={taskId} onClose={() => { setTaskId(null); void load() }} />
    </div>
  )
}

function absoluteUrl(u: string | null): string {
  if (!u) return ''
  if (/^https?:\/\//.test(u)) return u
  return `${window.location.origin}${u.startsWith('/') ? '' : '/'}${u}`
}

function MiniStat({ label, value, tone }: { label: string; value: number; tone?: 'ok' | 'warn' }) {
  return (
    <div className="card px-3.5 py-3">
      <div className="text-[11px] text-muted">{label}</div>
      <div className={clsx('mt-1 text-xl font-semibold tabular-nums',
        tone === 'ok' ? 'tone-ok' : tone === 'warn' ? 'tone-warn' : '')}>{value}</div>
    </div>
  )
}
