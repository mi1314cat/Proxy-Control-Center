import React, { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import QRCode from 'qrcode'
import {
  Ban, ExternalLink, Link2, QrCode, RefreshCw, RotateCcw, Search, Share2, Trash2,
} from 'lucide-react'
import {
  api, fmtTime, timeAgo, type CoreState, type LiveShareRow, type ShareRow,
} from '../lib/api'
import { useStore } from '../lib/store'
import { absoluteShareUrl } from '../lib/shareUrl'
import { shouldAutoScan } from '../lib/coreCards'
import { onCoresChanged } from '../lib/nodesChanged'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, IconAction, LoadingState, Modal, PageHeader,
  ProjectMark, RowActions, Spinner, useToast,
} from '../components/ui'
import { AsyncButton } from '../components/AsyncButton'
import { TaskDrawer } from '../components/ActionRunner'
import { NodeShareDialog } from '../components/NodeShareDialog'
import { SharedServiceBlock } from '../components/SharedServiceBlock'
import MihomoAllCard from '../components/MihomoAllCard'

const UNKNOWN_PROVIDER = '__unknown__'
const UNKNOWN_LABEL = '未知 / 历史'
/** 与 /cores 共用同一个会话节流标记：两页来回切不会重复清点。 */
const SNAPSHOT_AUTO_SCAN_KEY = 'pcc.cores.lastAutoScan'

function providerLabel(pid: string | undefined): string {
  return (pid || '').trim() || UNKNOWN_LABEL
}

function stateOf(r: LiveShareRow): { key: 'active' | 'disabled' | 'expired' | 'used_up' | 'other'
  label: string; tone: 'ok' | 'warn' | 'neutral' } {
  const now = Date.now()
  if (r.expires_at && Number(r.expires_at) * 1000 < now) {
    return { key: 'expired', label: '已过期', tone: 'warn' }
  }
  if (r.max_uses && Number(r.max_uses) > 0
    && Number(r.used_count ?? 0) >= Number(r.max_uses)) {
    return { key: 'used_up', label: '已用完', tone: 'warn' }
  }
  if (r.state === 'active') return { key: 'active', label: '有效', tone: 'ok' }
  if (r.state === 'disabled') return { key: 'disabled', label: '已停用', tone: 'warn' }
  return { key: 'other', label: r.state || '—', tone: 'neutral' }
}

function legacyToLive(r: ShareRow): LiveShareRow {
  return {
    share_id: r.share_id, token: r.share_id, token_masked: '',
    provider: r.project_id || '', project_id: r.project_id || '',
    type: 'node', meta: { node: r.node_id, kernel: r.protocol },
    node: r.node_id || '', protocol: r.protocol || '', format: '',
    url: r.url || '', state: r.state || '',
    created_at: r.created_at, expires_at: r.expires_at,
    max_uses: r.max_uses, used_count: r.used_count,
  }
}

export default function Sharing() {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const [cores, setCores] = useState<CoreState[]>([])
  const [coresReady, setCoresReady] = useState(false)
  const [scanError, setScanError] = useState('')
  const localHost = useMemo(
    () => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])
  const hostId = localHost?.id ?? 'local'
  const [rows, setRows] = useState<LiveShareRow[]>([])
  const [sharePort, setSharePort] = useState('')
  const [serviceOk, setServiceOk] = useState<boolean | null>(null)
  const [liveError, setLiveError] = useState('')
  const [legacy, setLegacy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')
  const [fProj, setFProj] = useState('')
  const [fState, setFState] = useState('')
  const [qr, setQr] = useState<{ row: LiveShareRow; svg: string } | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [shareProject, setShareProject] = useState<string | null>(null)

  const kernelProjects = useMemo(
    () => projects.filter((p) => p.kind === 'kernel'), [projects])

  const load = useCallback(async (opts: { forceScan?: boolean } = {}) => {
    setLoading(true)
    // 共享服务版本/状态来自本机 cores 快照，而 GET /api/cores 只读数据库。
    // 进入 /sharing 时按与 /cores 相同的会话节流清点一次（POST /scan），
    // 避免首屏复述升级前的旧快照；手动刷新一定重新探测。清点失败就如实说明
    // 下面仍是上次清点结果 —— 不伪造、也不假装版本身份已刷新。
    let lastAuto = 0
    try {
      lastAuto = Number(window.sessionStorage.getItem(SNAPSHOT_AUTO_SCAN_KEY) || 0)
    } catch { lastAuto = 0 }
    let scanErr = ''
    if (opts.forceScan || shouldAutoScan(localHost?.last_scan_at, lastAuto)) {
      try {
        await api.post(`/api/hosts/${encodeURIComponent(hostId)}/scan`)
        try {
          window.sessionStorage.setItem(SNAPSHOT_AUTO_SCAN_KEY, String(Date.now()))
        } catch { /* 隐私模式 */ }
      } catch (e) {
        scanErr = e instanceof Error ? e.message : String(e)
      }
    }
    setScanError(scanErr)
    // 分享服务状态/控制卡需要本机 cores 行（category=service）；读不到不影响分享列表。
    try {
      const c = await api.get<{ cores?: CoreState[] }>('/api/cores')
      setCores(c.cores ?? [])
    } catch { setCores([]) } finally { setCoresReady(true) }
    let liveRows: LiveShareRow[] = []
    let liveOk = false
    try {
      const r = await api.get<{
        ok: boolean; service_ok?: boolean; shares?: LiveShareRow[]
        error?: string; share_port?: string
      }>('/api/shares/live')
      liveRows = r.shares ?? []
      setSharePort(String(r.share_port || ''))
      setServiceOk(Boolean(r.ok && r.service_ok !== false))
      setLiveError(r.ok ? '' : (r.error || '分享服务不可用'))
      liveOk = Boolean(r.ok)
    } catch (e) {
      setServiceOk(false)
      setLiveError(e instanceof Error ? e.message : String(e))
    }
    // 兼容旧本地镜像表：只在 live 没数据/不可用时作为兜底，不抢真实数据源。
    if (!liveOk || liveRows.length === 0) {
      try {
        const l = await api.get<{ shares?: ShareRow[] }>('/api/shares')
        const old = (l.shares ?? []).map(legacyToLive)
        if (old.length) {
          setRows(old)
          setLegacy(true)
          setLoading(false)
          return
        }
      } catch { /* 本地表也没有就保持 live 的结果 */ }
    }
    setRows(liveRows)
    setLegacy(false)
    setLoading(false)
  }, [hostId, localHost?.last_scan_at])
  useEffect(() => { void load() }, [load])
  useEffect(() => onCoresChanged(() => { void load() }), [load])

  const filtered = useMemo(() => {
    const n = q.trim().toLowerCase()
    return rows.filter((r) => {
      if (fProj) {
        if (fProj === UNKNOWN_PROVIDER) { if ((r.provider || '').trim()) return false }
        else if ((r.provider || '') !== fProj) return false
      }
      if (fState && stateOf(r).key !== fState) return false
      if (!n) return true
      return [r.node, r.protocol, r.provider, r.url, r.token_masked, r.format,
        String(r.meta?.kernel ?? '')].some((v) =>
        String(v ?? '').toLowerCase().includes(n))
    })
  }, [rows, q, fProj, fState])

  const grouped = useMemo(() => {
    const g: Record<string, LiveShareRow[]> = {}
    for (const r of filtered) {
      const k = (r.provider || '').trim() || UNKNOWN_PROVIDER
      ;(g[k] ??= []).push(r)
    }
    return Object.entries(g).sort((a, b) => {
      if (a[0] === UNKNOWN_PROVIDER) return 1
      if (b[0] === UNKNOWN_PROVIDER) return -1
      return a[0].localeCompare(b[0])
    })
  }, [filtered])

  const stats = useMemo(() => {
    let active = 0
    let disabled = 0
    for (const r of rows) {
      const s = stateOf(r).key
      if (s === 'active') active += 1
      else if (s === 'disabled') disabled += 1
    }
    return { total: rows.length, active, disabled }
  }, [rows])

  const urlFor = (r: LiveShareRow) => absoluteShareUrl(r.url, sharePort)

  const doQr = async (row: LiveShareRow) => {
    try {
      const svg = await QRCode.toString(urlFor(row), { type: 'svg', margin: 1, width: 240 })
      setQr({ row, svg })
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }

  const act = async (row: LiveShareRow, op: string): Promise<boolean> => {
    const label = { disable: '停用', enable: '启用', revoke: '撤销', regenerate: '重新生成', delete: '删除' }[op] ?? op
    if (['delete', 'regenerate', 'revoke'].includes(op)) {
      if (!window.confirm(`确认对分享 ${row.token_masked || row.token.slice(0, 12)}… 执行「${label}」？${
        op === 'regenerate' ? '\n旧链接会立即失效。' : op === 'delete' ? '\n该操作不可恢复。' : ''}`)) return false
    }
    try {
      if (legacy) {
        // 旧本地镜像：保留原来的任务式入口（真实 live 数据走下面的 action）
        const r = await api.post<{ task_id?: string }>(
          `/api/shares/${encodeURIComponent(row.share_id)}/action`, { op })
        if (r.task_id) setTaskId(r.task_id)
        push('ok', `已下发「${label}」`)
        setTimeout(() => void load(), 2000)
        return true
      }
      const r = await api.post<{ ok?: boolean; response?: unknown }>('/api/shares/live/action', {
        op, token: row.token, provider: row.provider,
      })
      if (r.ok === false) {
        throw new Error(typeof r.response === 'string' ? r.response : JSON.stringify(r.response ?? r))
      }
      push('ok', `已执行「${label}」`)
      await load()
      return true
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      push('err', `「${label}」没有完成：${msg}`)
      throw new Error(msg)
    }
  }

  const openShare = () => {
    if (fProj && fProj !== UNKNOWN_PROVIDER) { setShareProject(fProj); return }
    const first = kernelProjects[0]?.id
    if (!first) { push('err', '当前没有可用的内核项目'); return }
    setShareProject(first)
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="分享服务"
        subtitle="公共分享服务的状态/启停、分享列表与 Mihomo 总配置（唯一控制入口）"
        badge={<Badge tone="accent">Server</Badge>}
      />

      {/* 公共服务唯一控制面：状态/启停/日志/更新都在这里，/cores 只留只读摘要。 */}
      {coresReady ? (
        <SharedServiceBlock cores={cores} hostId={hostId}
          onChanged={() => { void load() }}
          onRefresh={() => { void load({ forceScan: true }) }} />
      ) : (
        <Card><LoadingState compact label="正在读取共享服务状态…" /></Card>
      )}
      {scanError && (
        <div className="tone-warn tone-panel rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
          本机快照没有刷新成功：{scanError}。下面的共享服务版本/状态仍是上次清点结果
          {localHost?.last_scan_at ? `（${fmtTime(localHost.last_scan_at)}）` : ''}，
          可能不是服务当前状态。
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MiniStat label="分享总数" value={stats.total} />
        <MiniStat label="有效" value={stats.active} tone="ok" />
        <MiniStat label="已停用" value={stats.disabled} tone="warn" />
        <MiniStat label="覆盖来源内核" value={new Set(rows.map((r) => r.provider || '')).size} />
      </div>

      {/* 四内核聚合 Mihomo 总配置：与统一订阅的 mihomo-all 同源，分享后在这里可管理 */}
      <MihomoAllCard />

      <Card>
        <div className="flex flex-col gap-2 p-3 lg:flex-row lg:items-center">
          <div className="relative flex-1">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
            <input className="input pl-8" placeholder="搜索节点 / 协议 / 链接 / 来源内核"
              value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <select className="input w-auto" value={fProj} onChange={(e) => setFProj(e.target.value)}>
            <option value="">全部来源内核</option>
            {kernelProjects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            <option value="hysteria2">Hysteria2</option>
            <option value="mihomo-all">Mihomo 总配置（四内核合集）</option>
            <option value={UNKNOWN_PROVIDER}>{UNKNOWN_LABEL}</option>
          </select>
          <select className="input w-auto" value={fState} onChange={(e) => setFState(e.target.value)}>
            <option value="">全部状态</option>
            <option value="active">有效</option>
            <option value="disabled">已停用</option>
            <option value="expired">已过期</option>
            <option value="used_up">已用完</option>
          </select>
          <button className="btn-primary btn-sm" onClick={openShare}
            title="选节点、有效期、次数与两种格式，不是 share.manage 的技术表单">
            <Share2 size={13} /> 生成分享
          </button>
          <button className="btn-outline btn-sm" onClick={() => void load({ forceScan: true })}
            disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />}
          </button>
        </div>
        <div className="border-t border-line/70 px-3 py-2 text-[11px] text-muted">
          数据优先来自 Share-Service（`/api/shares/live`）；无法确认来源内核的历史记录显示为「{UNKNOWN_LABEL}」。
          链接拼在分享服务端口 {sharePort || '（未读到）'} 上，不是 PCC 面板自己的地址。
          <details className="mt-1">
            <summary className="cursor-pointer select-none text-faint">高级 / 详情</summary>
            <span className="font-mono text-[10px] text-faint">数据源：/api/shares/live · 字段：provider / token</span>
          </details>
          {serviceOk === false && (
            <span className="ml-1 text-warn">分享服务当前不可达：{liveError || '请确认 Share-Service 在运行'}</span>
          )}
          {legacy && <span className="ml-1 text-warn">当前展示的是旧本地镜像表（仅兼容），不是 Share-Service 实时数据。</span>}
        </div>
      </Card>

      {grouped.length === 0 && loading ? (
        <Card><LoadingState label="正在读取分享记录…" /></Card>
      ) : grouped.length === 0 ? (
        <Card>
          <EmptyState icon={<Share2 size={18} />} title="还没有分享链接"
            hint="点右上「生成分享」选节点、有效期和次数；也可以在节点表或 Argo 挂载行直接点「分享」。" />
        </Card>
      ) : (
        grouped.map(([pid, list]) => {
          const isUnknown = pid === UNKNOWN_PROVIDER
          const p = kernelProjects.find((x) => x.id === pid) ?? projects.find((x) => x.id === pid)
          return (
            <Card key={pid}>
              <CardHeader title={
                <div className="flex items-center gap-2">
                  {isUnknown
                    ? <Badge tone="neutral">?</Badge>
                    : <ProjectMark projectId={pid} size="sm" />}
                  <span>{isUnknown ? UNKNOWN_LABEL : (p?.name ?? pid)}</span>
                  <Badge tone="info">{list.length}</Badge>
                </div>
              } subtitle={isUnknown
                ? '来源内核为空的旧记录（无法确认归属）：如实显示，不静默隐藏'
                : `来源内核：${p?.name ?? pid} · 与其他内核的分享相互隔离`} />
              <div className="table-wrap">
                <table className="w-full min-w-[900px]">
                  <thead className="bg-elevated/40">
                    <tr>
                      <th className="th">节点</th>
                      <th className="th">格式</th>
                      <th className="th">类型</th>
                      <th className="th">链接</th>
                      <th className="th">使用</th>
                      <th className="th">状态</th>
                      <th className="th">创建</th>
                      <th className="th text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((r) => {
                      const st = stateOf(r)
                      const abs = urlFor(r)
                      return (
                        <tr key={r.token || r.share_id} className="row">
                          <td className="td max-w-[12rem]">
                            <div className="truncate text-[12px]">{r.node || '—'}</div>
                            <div className="truncate text-[10px] text-muted">{r.protocol || '—'}</div>
                          </td>
                          <td className="td text-[11px] text-muted">{r.format || r.type || '—'}</td>
                          <td className="td text-[11px] text-muted">{r.type || 'node'}</td>
                          <td className="td">
                            <div className="flex items-center gap-1">
                              <span className="max-w-[14rem] truncate font-mono text-[10.5px] text-muted"
                                title={abs}>{r.url}</span>
                              <CopyButton text={abs} label="" />
                            </div>
                          </td>
                          <td className="td font-mono text-[11px]">
                            {r.used_count ?? 0}/{r.max_uses ? r.max_uses : '—'}
                          </td>
                          <td className="td">
                            <Badge tone={st.tone} dot>{st.label}</Badge>
                            {r.expires_at ? (
                              <div className="mt-0.5 text-[10px] text-muted">{fmtTime(r.expires_at)} 到期</div>
                            ) : null}
                          </td>
                          <td className="td text-[10.5px] text-muted">{timeAgo(r.created_at)}</td>
                          <td className="td">
                            <RowActions>
                              <IconAction title="二维码" onClick={() => void doQr(r)}>
                                <QrCode size={14} />
                              </IconAction>
                              <a className="btn-ghost btn-sm icon-action" title="打开链接" href={abs}
                                target="_blank" rel="noreferrer"><ExternalLink size={14} /></a>
                              {!legacy && (
                                <>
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
                                </>
                              )}
                            </RowActions>
                          </td>
                        </tr>
                      )
                    })}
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
              {urlFor(qr.row)}
            </div>
            <CopyButton text={urlFor(qr.row)} label="复制链接" />
            <div className="text-[10.5px] text-muted">来源内核：{providerLabel(qr.row.provider)}</div>
          </div>
        )}
      </Modal>

      <NodeShareDialog open={!!shareProject} onClose={() => setShareProject(null)}
        project={shareProject || ''} role="server" />

      <TaskDrawer taskId={taskId} onClose={() => { setTaskId(null); void load() }} />
    </div>
  )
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
