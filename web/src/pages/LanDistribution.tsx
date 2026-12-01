/**
 * 局域网分发（LAN）页 —— 与「公共分享服务」完全分离的独立视图。
 *
 * 边界（架构约定）：
 *   * 数据只来自 GET /api/hosts/{id}/lan 与 POST /api/hosts/{id}/clients/refresh；
 *   * 不导入 Sharing.tsx、不跳转 /sharing、不共享任何 row / state，两个页面互不引用；
 *   * 只展示真实探测结果：未检测到 / 原项目不提供时给出明确文案，不补占位数据。
 */
import React, { useEffect, useState } from 'react'
import { copyHint, copyText } from '../lib/clipboard'
import clsx from 'clsx'
import { Copy, Globe2, RefreshCw, Server, Share2, ShieldCheck } from 'lucide-react'
import { api, fmtTime, timeAgo } from '../lib/api'
import {
  Badge, Card, CardHeader, EmptyState, KV, Progress, Spinner, useToast,
} from '../components/ui'

/* ------------------------------------------------------------------ 局部类型（api.ts 由 Lead 统一维护，这里不改） */
type BadgeTone = NonNullable<React.ComponentProps<typeof Badge>['tone']>

export interface LanFields {
  supported: boolean
  service?: string
  status?: string
  bind?: string
  port?: number | null
  url?: string
  url_masked?: string
  token_ready?: boolean
  remote?: boolean
  token_masked?: string
  token_path?: string
  config_path?: string
  refreshed_at?: number | null
  last_request?: string
  log_hint?: string
  notes?: string
}

export interface LanRow extends LanFields {
  client_id: string
  client_status?: string
}

interface LanSummary { supported: number; active: number; total: number }
interface LanResponse {
  host: { id: string; name: string; lan_ip?: string; transport?: string; remote?: boolean }
  lan: LanRow[]; summary: LanSummary
}
interface HostLite {
  id: string; name: string; online?: boolean
  kind?: string; ipv4?: string | null; address?: string | null
}
interface SnapLite { status?: string; lan?: LanFields }

const CLIENT_ORDER = ['xray', 'mihomo', 'sing-box', 'hysteria2'] as const
const CLIENT_NAME: Record<string, string> = {
  xray: 'Xray', mihomo: 'Mihomo', 'sing-box': 'Sing-box', hysteria2: 'Hysteria2',
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

// 把刷新响应里的 lan 片段补成完整的 LanFields（缺失字段保持空值，不伪造内容）
function lanFromSnap(snap: SnapLite): LanFields {
  const l = snap.lan ?? { supported: false }
  return {
    supported: !!l.supported,
    service: l.service ?? '',
    status: l.status ?? '',
    bind: l.bind ?? '',
    port: l.port ?? null,
    url: l.url ?? '',
    token_masked: l.token_masked ?? '',
    token_path: l.token_path ?? '',
    config_path: l.config_path ?? '',
    refreshed_at: l.refreshed_at ?? null,
    last_request: l.last_request ?? '',
    log_hint: l.log_hint ?? '',
    notes: l.notes ?? '',
  }
}

/* ------------------------------------------------------------------ 状态映射 */
// 支持 = 有真实实例；否则区分「原项目不提供」与「未检测到/未启用」
export function lanNotProvided(row: LanFields): boolean {
  if (row.supported) return false
  return /原项目|不提供/.test(row.notes ?? '')
}

function lanStatusTone(status: string | undefined): { tone: BadgeTone; label: string } {
  switch ((status ?? '').toLowerCase()) {
    case 'active': return { tone: 'ok', label: '运行中' }
    case 'inactive':
    case 'dead':
    case 'disabled': return { tone: 'warn', label: '已停止' }
    case 'failed': return { tone: 'bad', label: '失败' }
    case 'activating': return { tone: 'info', label: '启动中' }
    default: return { tone: 'neutral', label: '未运行' }
  }
}

export function LanStatusBadge({ status }: { status?: string }) {
  const { tone, label } = lanStatusTone(status)
  return (
    <span className="inline-flex flex-col items-start gap-0.5">
      <Badge tone={tone} dot>{label}</Badge>
      {status ? <span className="font-mono text-[10px] leading-none text-muted">{status}</span> : null}
    </span>
  )
}

/* ------------------------------------------------------------------ LAN 卡片（Clients 详情页复用） */
export function LanCard({ clientId, lan, busy, onRefresh, title = '局域网分发' }: {
  clientId: string
  lan: LanFields
  busy?: boolean
  onRefresh?: () => void
  title?: string
}) {
  const { push } = useToast()
  const name = CLIENT_NAME[clientId] ?? clientId
  const notProvided = lanNotProvided(lan)

  const shown = lan.url_masked || lan.url || ''
  const copyUrl = async () => {
    const ok = await copyText(lan.url || shown)
    push(ok ? 'ok' : 'info', ok
      ? '已复制完整地址（含访问令牌，仅在你信任的局域网内分享）'
      : copyHint(false))
  }

  return (
    <Card>
      <CardHeader
        icon={<Globe2 size={14} />}
        title={`${title} · ${name}`}
        subtitle="客户端原项目自带的内网分发，与「公共分享服务」完全独立、互不影响"
        right={(
          <div className="flex items-center gap-2">
            {lan.supported
              ? <LanStatusBadge status={lan.status} />
              : <Badge tone="neutral" dot>{notProvided ? '原项目不提供' : '未检测到'}</Badge>}
            {onRefresh && (
              <button className="btn-outline btn-sm" onClick={onRefresh} disabled={busy}>
                {busy ? <Spinner /> : <RefreshCw size={12} />} 刷新
              </button>
            )}
          </div>
        )}
      />
      {lan.supported ? (
        <div className="px-4 py-2">
          <KV k="systemd 服务" v={lan.service || '—'} mono />
          <KV k="服务状态" v={<LanStatusBadge status={lan.status} />} />
          <KV k="监听地址" v={lan.bind || '—'} mono />
          <KV k="端口" v={lan.port ?? '—'} mono />
          <KV k="局域网地址" v={
            <span className="inline-flex flex-wrap items-center justify-end gap-2">
              <span className="break-all font-mono text-[11px]">{shown || '—'}</span>
              {(lan.url || shown) ? <button className="btn-outline btn-sm" onClick={() => void copyUrl()}>
                <Copy size={10} /> 复制
              </button> : null}
            </span>
          } />
          <KV k="Token（脱敏）" v={lan.token_masked || '—'} mono />
          <KV k="Token 文件" v={lan.token_path || '—'} mono />
          <KV k="配置路径" v={lan.config_path || '—'} mono />
          <KV k="刷新时间" v={lan.refreshed_at ? `${fmtTime(lan.refreshed_at)} · ${timeAgo(lan.refreshed_at)}` : '—'} />
          <KV k="最近请求" v={lan.last_request || '—'} />
          <KV k="备注" v={lan.notes || '—'} />
          {lan.log_hint ? <KV k="日志入口" v={<span className="font-mono text-[11px]">{lan.log_hint}</span>} /> : null}
        </div>
      ) : (
        <div className="space-y-2 px-4 py-3">
          <div className="rounded-md border border-line bg-elevated/50 px-2.5 py-2 text-[11.5px] leading-relaxed text-muted">
            {notProvided
              ? '原项目不提供局域网分发功能。'
              : '未检测到该客户端的局域网分发实例（服务未安装或未启动）。'}
            {lan.notes ? <span className="mt-1 block text-muted/90">{lan.notes}</span> : null}
          </div>
          <div className="text-[10.5px] leading-relaxed text-muted/80">
            地址 / Token / 配置路径全部来自真实探测，读不到就不展示，不填充占位数据。
          </div>
        </div>
      )}
    </Card>
  )
}

/* ------------------------------------------------------------------ 页面 */
export default function LanDistribution() {
  const { push } = useToast()
  const [hosts, setHosts] = useState<HostLite[]>([])
  const [hostId, setHostId] = useState('')
  const [data, setData] = useState<LanResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [allBusy, setAllBusy] = useState(false)
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const [err, setErr] = useState('')
  const [rowErr, setRowErr] = useState<Record<string, string>>({})

  /* 主机选择（与 Clients 页一致：读 /api/hosts） */
  useEffect(() => {
    let stop = false
    ;(async () => {
      try {
        const r = await api.get<{ hosts: HostLite[] }>('/api/hosts')
        if (stop) return
        const list = r.hosts ?? []
        setHosts(list)
        const local = list.find((h) => h.kind === 'local')
        setHostId((cur) => (cur && list.some((h) => h.id === cur)
          ? cur : (local?.id ?? list[0]?.id ?? '')))
      } catch (e) {
        if (!stop) setErr(errText(e))
      }
    })()
    return () => { stop = true }
  }, [])

  const load = async (hid: string) => {
    setLoading(true); setErr(''); setRowErr({})
    try {
      const r = await api.get<LanResponse>(`/api/hosts/${hid}/lan`)
      setData(r)
    } catch (e) {
      setErr(errText(e)); setData(null)
    } finally { setLoading(false) }
  }
  useEffect(() => {
    if (!hostId) return
    void load(hostId)
  }, [hostId])

  const hostRemote = data?.host?.remote ?? false
  const lanIp = data?.host?.lan_ip ?? ''
  const summary = data?.summary ?? { supported: 0, active: 0, total: 0 }
  const rows = data?.lan ?? []
  const pct = summary.total ? Math.round((summary.active / summary.total) * 100) : 0

  /* 单个客户端刷新（只探测该客户端，不影响其余） */
  const refreshOne = async (cid: string) => {
    if (!hostId) return
    setBusy((b) => ({ ...b, [cid]: true }))
    setRowErr((m) => ({ ...m, [cid]: '' }))
    try {
      const r = await api.post<{ clients: Record<string, SnapLite> }>(
        `/api/hosts/${hostId}/clients/refresh`, { clients: [cid] })
      const snap = r.clients?.[cid]
      if (!snap) throw new Error(`刷新 ${CLIENT_NAME[cid] ?? cid} 未返回数据`)
      setData((prev) => {
        const next: LanRow[] = (prev?.lan ?? []).map((row): LanRow =>
          row.client_id === cid
            ? { client_id: cid, client_status: snap.status, ...lanFromSnap(snap) }
            : row)
        return {
          host: prev?.host ?? { id: hostId, name: hosts.find((h) => h.id === hostId)?.name ?? hostId },
          lan: next,
          summary: {
            supported: next.filter((x) => x.supported).length,
            active: next.filter((x) => x.status === 'active').length,
            total: next.length,
          },
        }
      })
      push('ok', `${CLIENT_NAME[cid] ?? cid} 局域网分发已重新探测`)
    } catch (e) {
      setRowErr((m) => ({ ...m, [cid]: errText(e) }))
      push('err', `${CLIENT_NAME[cid] ?? cid} 刷新失败：${errText(e)}`)
    } finally {
      setBusy((b) => ({ ...b, [cid]: false }))
    }
  }

  /* 全部刷新 */
  const refreshAll = async () => {
    if (!hostId) return
    setAllBusy(true); setRowErr({})
    try {
      const r = await api.post<{ clients: Record<string, SnapLite> }>(
        `/api/hosts/${hostId}/clients/refresh`, {})
      const map = r.clients ?? {}
      const next: LanRow[] = CLIENT_ORDER.filter((c) => map[c]).map(
        (c): LanRow => ({
          client_id: c, client_status: map[c].status, ...lanFromSnap(map[c]),
        }))
      setData((prev) => ({
        host: prev?.host ?? { id: hostId, name: hosts.find((h) => h.id === hostId)?.name ?? hostId },
        lan: next,
        summary: {
          supported: next.filter((x) => x.supported).length,
          active: next.filter((x) => x.status === 'active').length,
          total: next.length,
        },
      }))
      push('ok', '四个客户端的局域网分发已全部重新探测')
    } catch (e) {
      setErr(errText(e))
      push('err', `全部刷新失败：${errText(e)}`)
    } finally { setAllBusy(false) }
  }

  /* 复制局域网地址（navigator.clipboard + toast 反馈） */
  const copyAddress = async (url: string) => {
    try {
      const ok = await copyText(url)
      push(ok ? 'ok' : 'info', copyHint(ok))
    } catch {
      push('err', copyHint(false))
    }
  }

  return (
    <div className="space-y-4">
      {/* 与公共分享服务分离的说明：一句话，且不引用分享服务页面 */}
      <div className="rounded-lg border border-sky-500/25 bg-sky-500/10 px-3 py-2 text-[11.5px] leading-relaxed text-sky-300">
        <ShieldCheck size={13} className="mr-1.5 inline align-[-2px]" />
        本页的「局域网分发」是各客户端原项目自带的内网订阅服务（Token 由本机文件持有、仅局域网可达），
        与独立部署的「公共分享服务」完全分离：两者互不引用、互不影响，本页不读写任何公共分享链接。
      </div>

      {hostRemote && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] leading-relaxed text-amber-300">
          当前选的是**远程主机**（{data?.host?.name}），它不在你的局域网里：下面的地址只有该主机所在的网络能访问，
          复制到手机/电脑上大概率打不开。局域网分发请选「（本机）」。
        </div>
      )}
      {!hostRemote && lanIp && (
        <div className="text-[11px] leading-relaxed text-muted">
          本机局域网地址：<span className="mono text-ink">{lanIp}</span> —— 同一局域网内的手机/电脑可以直接用下面的订阅地址。
        </div>
      )}

      {/* 主机 + 操作 */}
      <Card>
        <div className="flex flex-col gap-2 p-3 lg:flex-row lg:items-center">
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <Server size={14} className="shrink-0 text-muted" />
            <select className="input w-auto max-w-[16rem]" value={hostId}
              onChange={(e) => setHostId(e.target.value)} disabled={hosts.length === 0}>
              {hosts.length === 0 && <option value="">（没有主机）</option>}
              {[...hosts].sort((a, b) => (a.kind === 'local' ? -1 : b.kind === 'local' ? 1 : 0))
                .map((h) => (
                  <option key={h.id} value={h.id}>
                    {h.name}{h.kind === 'local' ? '（本机）' : '（远程，不在你的局域网）'}
                  </option>
                ))}
            </select>
            {hosts.find((h) => h.id === hostId) && (
              <span className="hidden truncate font-mono text-[10.5px] text-muted sm:inline">
                {hosts.find((h) => h.id === hostId)?.ipv4
                  ?? hosts.find((h) => h.id === hostId)?.address ?? ''}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="ok" dot>active {summary.active}</Badge>
            <Badge tone="neutral">有分发 {summary.supported}/{summary.total}</Badge>
            <button className="btn-outline btn-sm" onClick={() => void load(hostId)}
              disabled={loading || !hostId}>
              {loading ? <Spinner /> : <RefreshCw size={13} />} 重新读取
            </button>
            <button className="btn-primary btn-sm" onClick={() => void refreshAll()}
              disabled={allBusy || !hostId}>
              {allBusy ? <Spinner /> : <RefreshCw size={13} />} 全部刷新
            </button>
          </div>
        </div>
        <div className="px-3 pb-3">
          <Progress value={pct} tone={summary.active > 0 ? 'ok' : 'accent'} />
          <div className="mt-1.5 text-[10.5px] text-muted">
            {summary.total} 个客户端中 {summary.active} 个局域网分发服务处于 active。
            「原项目不提供」的内核不会伪造地址或 Token。
          </div>
        </div>
      </Card>

      {err && (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
            <div className="min-w-0 break-all font-mono text-[11.5px] text-red-400">{err}</div>
            <button className="btn-outline btn-sm" onClick={() => void load(hostId)}>重试</button>
          </div>
        </Card>
      )}

      <Card>
        <CardHeader
          icon={<Globe2 size={14} />}
          title="局域网分发状态"
          subtitle="服务状态颜色：绿色 = active，琥珀 = inactive，灰色 = 原项目不提供 / 未启用"
          right={<span className="text-[10.5px] text-muted">不执行任何命令，仅展示探测结果</span>}
        />
        {loading && rows.length === 0 ? (
          <div className="flex items-center justify-center gap-2 px-4 py-12 text-[12px] text-muted">
            <Spinner /> 正在探测各客户端的局域网分发…
          </div>
        ) : rows.length === 0 && !err ? (
          <EmptyState icon={<Share2 size={18} />} title="没有可展示的局域网分发"
            hint="选择一台已安装 Agent 的主机；未检测到分发实例时这里会显示原因，而不是空白。" />
        ) : (
          <div className="table-wrap">
            <table className="w-full min-w-[1180px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th">内核</th>
                  <th className="th">服务状态</th>
                  <th className="th">systemd 服务</th>
                  <th className="th">监听</th>
                  <th className="th">端口</th>
                  <th className="th">局域网地址</th>
                  <th className="th">Token（脱敏）</th>
                  <th className="th">配置路径</th>
                  <th className="th">备注</th>
                  <th className="th text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const cid = row.client_id
                  const name = CLIENT_NAME[cid] ?? cid
                  const notProvided = lanNotProvided(row)
                  const live = row.supported
                  return (
                    <tr key={cid} className="row">
                      <td className="td">
                        <div className="flex items-center gap-2">
                          <span className={clsx('h-1.5 w-1.5 shrink-0 rounded-full',
                            live ? (row.status === 'active' ? 'bg-emerald-500'
                              : row.status === 'failed' ? 'bg-red-500' : 'bg-amber-500')
                              : 'bg-slate-500')} />
                          <div className="min-w-0">
                            <div className="text-[12.5px] font-medium">{name}</div>
                            <div className="font-mono text-[10px] text-muted">
                              {row.client_status ?? '—'}
                            </div>
                            {rowErr[cid] ? (
                              <div className="mt-0.5 max-w-[15rem] break-all font-mono text-[10px] text-red-400">
                                {rowErr[cid]}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      </td>
                      <td className="td">
                        {live
                          ? <LanStatusBadge status={row.status} />
                          : <Badge tone="neutral" dot>{notProvided ? '原项目不提供' : '未启用'}</Badge>}
                      </td>
                      <td className="td font-mono text-[10.5px] text-muted">
                        {live && row.service ? row.service : '—'}
                      </td>
                      <td className="td font-mono text-[10.5px]">
                        {live && row.bind ? row.bind : '—'}
                      </td>
                      <td className="td font-mono text-[10.5px]">
                        {live && row.port != null ? row.port : '—'}
                      </td>
                      <td className="td">
                        {live && row.url ? (
                          <div className="flex items-center gap-1.5">
                            <span className="max-w-[15rem] break-all font-mono text-[10.5px] text-muted">
                              {row.url}
                            </span>
                            <button className="btn-outline btn-sm shrink-0"
                              onClick={() => void copyAddress(row.url ?? '')}
                              title="复制局域网地址">
                              <Copy size={10} /> 复制地址
                            </button>
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted">
                            {notProvided ? '原项目不提供' : (live ? '未读取到地址' : '未启用')}
                          </span>
                        )}
                      </td>
                      <td className="td font-mono text-[10.5px] text-muted">
                        {live && row.token_masked ? row.token_masked : '—'}
                      </td>
                      <td className="td">
                        <span className="block max-w-[15rem] break-all font-mono text-[10px] text-muted">
                          {live && row.config_path ? row.config_path : '—'}
                        </span>
                      </td>
                      <td className="td">
                        <span className="block max-w-[16rem] text-[10.5px] leading-relaxed text-muted"
                          title={row.notes ?? ''}>
                          {row.notes || '—'}
                        </span>
                      </td>
                      <td className="td">
                        <div className="flex justify-end gap-1">
                          {row.refreshed_at ? (
                            <span className="mr-1 self-center text-[10px] text-muted">
                              {timeAgo(row.refreshed_at)}
                            </span>
                          ) : null}
                          <button className="btn-ghost btn-sm" title={`重新探测 ${name}`}
                            onClick={() => void refreshOne(cid)} disabled={!!busy[cid]}>
                            {busy[cid] ? <Spinner /> : <RefreshCw size={12} />} 刷新
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <div className="text-[10.5px] leading-relaxed text-muted/80">
        局域网分发只在内网可达，Token 存放在主机上的本地文件里（本页仅显示脱敏值）。
        公共分享服务是独立部署的另一套能力，二者不共享配置、Token 或日志。
      </div>
    </div>
  )
}
