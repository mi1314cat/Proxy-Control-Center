import React, { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, Copy, KeyRound, Link2, RefreshCw, Trash2,
  Ban, PlayCircle, ListChecks, Plus,
} from 'lucide-react'
import clsx from 'clsx'
import { api, fmtTime, KERNEL_LABEL, MIHOMO_ALL, SUB_CHANNELS, type ChannelStatus, type SubscriptionRow } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, CopyButton, EmptyState, Field, Help, LoadingState, Modal, PageHeader, Spinner, useToast } from '../components/ui'
import ClientSubPanel from './ClientSubPanel'

/** 通道显示名：四内核沿用 KERNEL_LABEL，聚合通道单独给一个名字。
 *  聚合**不是内核**（没有安装目录/服务单元），所以不写进 coreCards 的 KERNEL_NAMES。 */
const CHANNEL_LABEL: Record<string, string> = {
  ...KERNEL_LABEL,
  [MIHOMO_ALL]: 'Mihomo 聚合（四核合一）',
}

const STATE_LABEL: Record<string, string> = {
  active: '生效中', disabled: '已禁用', revoked: '已撤销',
  expired: '已过期', quota_exhausted: '额度用尽',
}
const STATE_TONE: Record<string, 'ok' | 'bad' | 'neutral' | 'warn'> = {
  active: 'ok', disabled: 'warn', revoked: 'bad', expired: 'bad', quota_exhausted: 'warn',
}

export default function Subscription() {
  const { role, can } = useStore()
  const { push } = useToast()
  const isServer = role === 'server'

  const [rows, setRows] = useState<SubscriptionRow[]>([])
  const [channels, setChannels] = useState<Record<string, ChannelStatus>>({})
  const [loading, setLoading] = useState(true)
  const [publicBase, setPublicBase] = useState('')
  const [rotated, setRotated] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const [creating, setCreating] = useState(false)
  const [justCreated, setJustCreated] = useState<{ url: string; label: string } | null>(null)
  const [logsFor, setLogsFor] = useState<SubscriptionRow | null>(null)

  const load = useCallback(async () => {
    if (!isServer) { setLoading(false); return }
    try {
      const d = await api.get<{ public_base?: string; subscriptions: SubscriptionRow[]; channels: Record<string, ChannelStatus> }>('/api/subscriptions')
      setRows(d.subscriptions ?? [])
      setPublicBase(d.public_base ?? '')
      setChannels(d.channels ?? {})
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [isServer])

  useEffect(() => { void load() }, [load])

  const act = async (row: SubscriptionRow, action: string) => {
    if (action === 'delete' && !confirm(`确认删除订阅「${row.label || row.id}」？访问记录会一并删除。`)) return
    if (action === 'rotate' && !confirm(
      '重新生成后，旧链接会立即失效，需要把新链接重新填到客户端。\n继续？')) return
    try {
      const r = await api.post<{ url?: string }>(`/api/subscriptions/${row.id}/action`, { action })
      if (r?.url) {
        setRotated(r.url)
        push('ok', '已生成新链接（只显示这一次）')
      } else {
        push('ok', '已执行：' + action)
      }
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  if (!isServer) {
    return <ClientSubPanel />
  }

  if (loading) {
    return <LoadingState label="正在读取订阅…" />
  }

  return (
    <div className="space-y-4">
      <Modal open={!!rotated} onClose={() => setRotated(null)} title="新的订阅链接"
        footer={<button className="btn-primary btn-sm" onClick={() => setRotated(null)}>我已保存</button>}>
        <div className="space-y-2">
          <div data-keep className="text-[11.5px] text-muted">
            这个链接只会显示这一次（服务端只存哈希）。请立刻复制到客户端。
          </div>
          <code className="block break-all rounded-lg border border-line bg-elevated px-3 py-2 font-mono text-[11.5px]">
            {rotated}
          </code>
          {rotated && <CopyButton text={rotated} label="复制链接" />}
        </div>
      </Modal>
      {publicBase && (
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
          当前对外地址：<code className="rounded bg-surface px-1.5 py-0.5 font-mono text-[10.5px]">{publicBase}</code>
          <Help what="订阅链接应以它开头。旧链接里若是内网主机名，先在「系统设置 → 对外地址」改好，再新建订阅。" />
        </div>
      )}
      <PageHeader
        title="统一订阅"
        subtitle="一条主链接分发四内核产物，外加一份 mihomo 聚合配置；PCC 只打包原项目产物，不生成节点"
        badge={<Badge tone="accent">Server</Badge>}
        actions={
          <button className="btn-primary btn-sm" onClick={() => setCreating(true)}>
            <Plus size={13} /> 新建订阅
          </button>
        }
      />
      {err && (
        <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[12px]">{err}</div>
      )}

      {/* 通道状态 */}
      <Card>
        <CardHeader title="通道内容状态" icon={<ListChecks size={14} />}
          subtitle="内容来自原项目产物，PCC 不生成任何代理配置" />
        <div className="grid gap-2 p-4 sm:grid-cols-2 lg:grid-cols-5">
          {SUB_CHANNELS.map((k) => {
            const c = channels[k]
            return (
              <div key={k} className={clsx('rounded-lg border p-3',
                c?.available ? 'tone-ok tone-panel' : 'border-line')}>
                <div className="flex items-center justify-between">
                  <span className="text-[12.5px] font-medium">{CHANNEL_LABEL[k]}</span>
                  {c?.available
                    ? <CheckCircle2 size={14} className="tone-ok" />
                    : <AlertTriangle size={14} className="tone-warn" />}
                </div>
                <div className="mt-1 truncate font-mono text-[10.5px] text-muted">
                  {c?.available ? `${c.format} · ${c.count} 个 · ${c.bytes} B` : (c?.reason || '无产物')}
                </div>
              </div>
            )
          })}
        </div>
      </Card>

      {/* 列表 */}
      <Card>
        <CardHeader title="订阅" icon={<KeyRound size={14} />}
          subtitle="一条主链接管理四个内核"
 />
        {rows.length === 0 ? (
          <EmptyState icon={<KeyRound size={18} />} title="还没有订阅"
            hint="新建一条订阅，客户端只需保存这一个链接" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>标签</th><th>通道</th><th>状态</th><th>已用 / 上限</th>
                  <th>到期</th><th>通道拉取</th><th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id}>
                    <td className="font-medium">{r.label || r.id}</td>
                    <td>
                      <div className="flex flex-wrap gap-1">
                        {r.kernels.map((k) => <Badge key={k}>{CHANNEL_LABEL[k] ?? k}</Badge>)}
                      </div>
                    </td>
                    <td><Badge tone={STATE_TONE[r.state] ?? 'neutral'}>{STATE_LABEL[r.state] ?? r.state}</Badge></td>
                    <td className="tabular-nums">{r.sync_count} / {r.max_syncs || '∞'}</td>
                    <td className="text-[11.5px] text-muted">{r.expires_at ? fmtTime(r.expires_at) : '永久'}</td>
                    <td className="text-[11px] text-muted">
                      {SUB_CHANNELS.map((k) => {
                        const n = r.kernel_stats?.[k]?.fetch_count ?? 0
                        return <span key={k} className="mr-1.5">{CHANNEL_LABEL[k]}:{n}</span>
                      })}
                    </td>
                    <td className="text-right">
                      <div className="flex justify-end gap-1">
                        <button className="btn-ghost btn-sm" title="访问记录" onClick={() => setLogsFor(r)}>
                          <ListChecks size={13} />
                        </button>
                        {r.state === 'active' ? (
                          <button className="btn-ghost btn-sm" title="禁用" onClick={() => void act(r, 'disable')}>
                            <Ban size={13} />
                          </button>
                        ) : r.state === 'disabled' ? (
                          <button className="btn-ghost btn-sm" title="启用" onClick={() => void act(r, 'enable')}>
                            <PlayCircle size={13} />
                          </button>
                        ) : null}
                        <button className="btn-ghost btn-sm" title="重新生成链接（旧链接立即失效）"
                          onClick={() => void act(r, 'rotate')} disabled={r.state === 'revoked'}>
                          <RefreshCw size={13} />
                        </button>
                        {r.state !== 'revoked' && (
                          <button className="btn-ghost btn-sm" title="撤销" onClick={() => void act(r, 'revoke')}>
                            <Trash2 size={13} />
                          </button>
                        )}
                        <button className="btn-ghost btn-sm" title="删除" onClick={() => void act(r, 'delete')}>
                          <Trash2 size={13} className="tone-danger" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <CreateModal open={creating} onClose={() => setCreating(false)}
        channels={channels}
        onCreated={(r) => { setCreating(false); setJustCreated(r); void load() }} />

      <Modal open={!!justCreated} onClose={() => setJustCreated(null)} title="订阅已创建">
        <div className="space-y-3">
          <div data-keep className="tone-warn tone-panel rounded-lg border px-3 py-2 text-[11.5px]">
            完整链接只显示这一次。服务端只保存令牌哈希，无法再次还原。
          </div>
          <div className="code-block rounded-lg p-3">
            <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-code-ok">
              {justCreated?.url}
            </pre>
          </div>
          <div className="flex justify-end">
            <button className="btn-primary btn-sm"
              onClick={() => { void navigator.clipboard?.writeText(justCreated?.url ?? ''); push('ok', '已复制') }}>
              <Copy size={13} /> 复制链接
            </button>
          </div>
        </div>
      </Modal>

      <LogsModal row={logsFor} onClose={() => setLogsFor(null)} />
    </div>
  )
}

function CreateModal({ open, onClose, channels, onCreated }: {
  open: boolean
  onClose: () => void
  channels: Record<string, ChannelStatus>
  onCreated: (r: { url: string; label: string }) => void
}) {
  const { push } = useToast()
  const [label, setLabel] = useState('')
  const [kernels, setKernels] = useState<string[]>([...SUB_CHANNELS])
  const [ttlDays, setTtlDays] = useState('30')
  const [maxSyncs, setMaxSyncs] = useState('0')
  const [busy, setBusy] = useState(false)

  const toggle = (k: string) =>
    setKernels((v) => v.includes(k) ? v.filter((x) => x !== k) : [...v, k])

  const submit = async () => {
    if (!kernels.length) { push('err', '至少选择一个通道'); return }
    setBusy(true)
    try {
      const r = await api.post<{ url: string }>('/api/subscriptions', {
        label, kernels,
        ttl_days: Number(ttlDays) || 0,
        max_syncs: Number(maxSyncs) || 0,
      })
      onCreated({ url: r.url, label })
      push('ok', '订阅已创建')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="新建订阅"
      footer={<>
        <button className="btn-ghost btn-sm" onClick={onClose}>取消</button>
        <button className="btn-primary btn-sm" onClick={() => void submit()} disabled={busy}>
          {busy ? <Spinner /> : <Plus size={14} />} 创建
        </button>
      </>}>
      <div className="space-y-3">
        <Field label="标签" hint="用于区分用途，例如「主用线路」">
          <input className="input" value={label} onChange={(e) => setLabel(e.target.value)}
            placeholder="主用线路" />
        </Field>
        <Field label="通道">
          <div className="grid grid-cols-2 gap-1.5">
            {SUB_CHANNELS.map((k) => {
              const c = channels[k]
              return (
                <label key={k} className={clsx(
                  'flex cursor-pointer items-center gap-2 rounded-lg border px-2.5 py-2 text-[12px]',
                  kernels.includes(k) ? 'border-accent/50 bg-accent/8' : 'border-line')}>
                  <input type="checkbox" checked={kernels.includes(k)} onChange={() => toggle(k)} />
                  <span className="flex-1">{CHANNEL_LABEL[k]}</span>
                  {c?.available
                    ? <span className="tone-ok text-[10px]">可用</span>
                    : <span className="tone-warn text-[10px]">缺产物</span>}
                </label>
              )
            })}
          </div>
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="有效期（天）" hint="0 = 永久">
            <input className="input" value={ttlDays} onChange={(e) => setTtlDays(e.target.value)} />
          </Field>
          <Field label="最大成功同步次数" hint="0 = 不限；一次同步算 1 次">
            <input className="input" value={maxSyncs} onChange={(e) => setMaxSyncs(e.target.value)} />
          </Field>
        </div>
        <div className="rounded-lg border border-line px-3 py-2 text-[11px] leading-relaxed text-muted">
          计数规则：一次「同步全部」记 1 次；只同步某个内核也记 1 次；
          同一次同步内部的多次下载只算 1 次；失败的请求不计次数。
        </div>
      </div>
    </Modal>
  )
}

function LogsModal({ row, onClose }: { row: SubscriptionRow | null; onClose: () => void }) {
  const [data, setData] = useState<{ logs: any[]; kernel_stats: any[] } | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!row) { setData(null); return }
    setLoading(true)
    api.get<{ logs: any[]; kernel_stats: any[] }>(`/api/subscriptions/${row.id}/logs?limit=100`)
      .then(setData)
      .catch(() => setData(null))
      .finally(() => setLoading(false))
  }, [row])

  return (
    <Modal open={!!row} onClose={onClose} title={`访问记录 · ${row?.label || row?.id || ''}`} width="lg">
      {loading ? <div className="flex h-24 items-center justify-center"><Spinner /></div> : (
        <div className="space-y-3">
          <div className="grid grid-cols-4 gap-2">
            {SUB_CHANNELS.map((k) => {
              const s = data?.kernel_stats?.find((x) => x.kernel === k)
              return (
                <div key={k} className="rounded-lg border border-line p-2 text-center">
                  <div className="text-[10.5px] text-muted">{CHANNEL_LABEL[k]}</div>
                  <div className="text-[15px] font-semibold tabular-nums">{s?.fetch_count ?? 0}</div>
                </div>
              )
            })}
          </div>
          {!data?.logs?.length ? (
            <div className="py-6 text-center text-[12px] text-muted">还没有访问记录</div>
          ) : (
            <div className="max-h-72 overflow-y-auto">
              <table className="table">
                <thead><tr><th>时间</th><th>通道</th><th>结果</th><th className="text-right">大小</th></tr></thead>
                <tbody>
                  {data.logs.map((l) => (
                    <tr key={l.id}>
                      <td className="text-[11px] text-muted">{fmtTime(l.ts)}</td>
                      <td className="text-[11px]">{l.kernels || '—'}</td>
                      <td>
                        <Badge tone={l.result === 'ok' ? 'ok' : 'bad'}>{l.result}</Badge>
                        {l.detail && <span className="ml-1 text-[10.5px] text-muted">{l.detail}</span>}
                      </td>
                      <td className="text-right text-[11px] tabular-nums">{l.bytes ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}
