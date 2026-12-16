import React, { useCallback, useEffect, useState } from 'react'
import { Link2, Plus, RefreshCw, ShieldAlert, ShieldCheck, Trash2, Save, AlertTriangle, CheckCircle2, XCircle, Database, Layers } from 'lucide-react'
import clsx from 'clsx'
import { api, fmtTime, KERNELS, KERNEL_LABEL } from '../lib/api'
import { Badge, Card, CardHeader, EmptyState, Field, Help, PageHeader, Spinner, useToast } from '../components/ui'
import { useStore } from '../lib/store'

interface Source {
  id: string
  label: string
  prefix: string
  url_masked: string
  configured: boolean
  pin_sha256: string
  enabled: boolean
  saved_at: number | null
  last_sync: number | null
  last_result: string
  /** 内核里**真实登记**的 source id（按内核各一份）。内核撞名时会加成 `prefix-2`，
   *  删除/回收都用它；空 = 还没回读过（老来源）。 */
  kernel_source_id?: Record<string, string>
  /** 首次导入前该内核的节点数（基线），回收后拿它判断有没有回落。 */
  kernel_baseline?: Record<string, number>
}

/** 内核台账里的一条来源（只读；来自 sing-box 自己的 subscriptions.json + nodes/） */
interface KernelSource {
  prefix: string
  name: string
  source_id: string
  kind: string
  url_host: string
  added_at: string | null
  nodes: number
  nodes_declared: number | null
  fragment: { name: string; exists: boolean; path: string; size: number; mtime: number | null }
  last_result: { at: string | number | null; ok: boolean | null; message: string; from?: string } | null
  pcc: { source_id: string; label: string; prefix: string; enabled: boolean; last_sync: number | null; last_result: string } | null
}

/** 内核侧只读实况（GET /api/client/subscriptions 的 kernel_sources 字段） */
interface KernelView {
  kernel: string
  available: boolean
  installed: boolean
  state: string
  reason: string
  root: string
  conf_dir: string
  ledger: { path: string; present: boolean; error: string }
  sources: KernelSource[]
  pcc_only: { source_id: string; label: string; prefix: string; enabled: boolean }[]
  totals: { sources: number; nodes: number; nodes_declared: number; fragments: number }
}


interface SyncResult {
  kernel: string
  source?: string
  ok: boolean
  stage: string
  message: string
  renamed?: string[]
}

/** 最近一次同步的人话（内核台账优先；内核没记就用 PCC 自己的记录，并标注来源） */
function kernelLast(k: KernelSource): string {
  const at = k.last_result?.at
  if (typeof at === 'number') return fmtTime(at)
  if (typeof at === 'string' && at) return at
  if (k.pcc?.last_sync) return `PCC ${fmtTime(k.pcc.last_sync)}`
  return '—'
}

function kernelNodes(k: KernelSource): { label: string; tone: 'ok' | 'warn' | 'neutral' } {
  const declared = k.nodes_declared
  if (declared == null) return { label: `${k.nodes} 个节点`, tone: 'neutral' }
  if (declared === k.nodes) return { label: `${k.nodes} 个节点`, tone: 'ok' }
  return { label: `${k.nodes} / 台账 ${declared}`, tone: 'warn' }
}

export default function ClientSubPanel() {
  const { push } = useToast()
  const { role } = useStore()
  const isServer = role === 'server'
  const [sources, setSources] = useState<Source[]>([])
  const [proxy, setProxy] = useState<{ host: string; port: number } | null>(null)
  const [fragSupport, setFragSupport] = useState<string[]>([])
  const [cliInfo, setCliInfo] = useState<Record<string, any>>({})
  const [kernelView, setKernelView] = useState<KernelView | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [results, setResults] = useState<SyncResult[] | null>(null)
  const [conflicts, setConflicts] = useState<any[]>([])
  const [cert, setCert] = useState<{ sourceId: string; fingerprint: string; subject?: string } | null>(null)

  const [url, setUrl] = useState('')
  const [label, setLabel] = useState('')
  const [prefix, setPrefix] = useState('')
  const [showAdd, setShowAdd] = useState(false)

  const load = useCallback(async () => {
    try {
      const r = await api.get<{ sources: Source[]; proxy: any; fragment_support: string[]; kernel_sources?: KernelView }>(
        '/api/client/subscriptions')
      setSources(r.sources ?? [])
      setProxy(r.proxy ?? null)
      setFragSupport(r.fragment_support ?? [])
      setKernelView(r.kernel_sources ?? null)
      try {
        const c = await api.get<{ kernels: Record<string, any> }>('/api/kernels/cli')
        setCliInfo(c.kernels ?? {})
      } catch { /* 老版本后端没有该接口时静默跳过 */ }
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }, [push])
  useEffect(() => { void load() }, [load])

  // 手动重探四核能力：kctl.sh 刚被 install.sh 下发/更新时，缓存里的能力可能还是旧的。
  // 后端 GET /api/kernels/cli?refresh=1 就是"清缓存重探"，这里复用它（不再新开接口）。
  const refreshCaps = async () => {
    setBusy('caps')
    try {
      const c = await api.get<{ kernels: Record<string, any> }>('/api/kernels/cli?refresh=1')
      setCliInfo(c.kernels ?? {})
      push('ok', '已重探四核能力（kctl.sh 有变动时点这里）')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const addSource = async () => {
    if (!url.trim()) return
    setBusy('add')
    try {
      const r = await api.post<{ source: Source; probe: any }>('/api/client/subscriptions',
        { url: url.trim(), label: label.trim(), prefix: prefix.trim() })
      if (r.probe?.code === 'untrusted_cert') {
        setCert({ sourceId: r.source.id, fingerprint: r.probe.fingerprint, subject: r.probe.subject })
        push('info', '已添加来源；服务端证书不受信任，请确认指纹')
      } else if (r.probe?.ok) {
        push('ok', '来源已添加并通过探测')
      } else {
        push('err', r.probe?.message || '已添加但探测失败')
      }
      setUrl(''); setLabel(''); setPrefix(''); setShowAdd(false)
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const trustCert = async () => {
    if (!cert) return
    setBusy('cert')
    try {
      await api.post(`/api/client/subscriptions/${cert.sourceId}/accept-cert`,
        { fingerprint: cert.fingerprint })
      setCert(null)
      push('ok', '已按指纹信任该来源的证书')
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const sync = async (sourceId: string | null, dryRun: boolean) => {
    setBusy(sourceId ?? 'all')
    try {
      const r = await api.post<{ results: SyncResult[]; conflicts: any[] }>(
        '/api/client/subscription/sync',
        { kernels: [...KERNELS], dry_run: dryRun, source_id: sourceId ?? undefined })
      setResults(r.results ?? [])
      setConflicts(r.conflicts ?? [])
      const okN = (r.results ?? []).filter((x) => x.ok).length
      push(okN === (r.results ?? []).length ? 'ok' : 'info',
        `${dryRun ? '预演' : '同步'}完成：${okN}/${(r.results ?? []).length}`)
      await load()
    } catch (e: any) {
      if (e?.code === 'untrusted_cert') {
        const d = e.detail ?? {}
        setCert({ sourceId: sourceId ?? '', fingerprint: d.fingerprint, subject: d.subject })
        push('info', '服务端证书不受信任，请先信任')
      } else {
        push('err', e instanceof Error ? e.message : String(e))
      }
    } finally { setBusy(null) }
  }

  const removeSource = async (id: string, lbl: string) => {
    if (!confirm(`删除来源「${lbl || id}」？删除时会先按来源回收它导入的节点（结果会显示出来）。`)) return
    setBusy(id)
    try {
      // 回执口径：ok=true 才代表"来源删了 + 节点真的回收了"；否则后端给
      // reason + manual[].hint（怎么在客户端里手工删），必须显示出来，
      // 不能像以前那样不管返回什么都报"已删除来源"（假成功）。
      const r = await api.del<{
        ok: boolean; source_removed?: boolean; partial?: boolean; reclaimed: number
        reason?: string
        manual?: { kernel?: string; why?: string; hint?: string }[]
        nodes_after?: number | null; expected_baseline?: number | null; delta?: number | null
      }>(`/api/client/subscriptions/${id}`)
      if (r.ok) {
        push('ok', r.reclaimed > 0
          ? `已删除来源，回收 ${r.reclaimed} 个节点`
          : '已删除来源（没有需要回收的节点）')
      } else {
        const parts: string[] = [r.reason || '节点没有回收干净']
        if (r.nodes_after != null || r.expected_baseline != null) {
          parts.push(`客户端节点数 ${r.nodes_after ?? '?'}，期望回到基线 ${r.expected_baseline ?? '?'}`)
        }
        const hints = (r.manual ?? []).map((m, i) => {
          const who = m.kernel || `通道 ${i + 1}`
          return m.hint || m.why ? `${who}：${m.hint || m.why}` : ''
        }).filter(Boolean)
        if (hints.length) parts.push(hints.join(' / '))
        push('warn', `来源已删除，但回收未完成：${parts.join('；')}`)
      }
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const toggle = async (s: Source) => {
    try {
      await api.patch(`/api/client/subscriptions/${s.id}`, { enabled: !s.enabled })
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="订阅管理"
        subtitle="可以同时挂多个服务端；每个来源独立写入，互不覆盖"
        badge={<Badge tone="info">Client</Badge>}
        actions={
          <>
            <button className="btn-outline btn-sm" onClick={() => void sync(null, true)} disabled={!!busy}>
              <RefreshCw size={13} /> 预演全部
            </button>
            <button className="btn-primary btn-sm" onClick={() => void sync(null, false)} disabled={!!busy}>
              {busy === 'all' ? <Spinner /> : <RefreshCw size={13} />} 同步全部
            </button>
            <button className="btn-outline btn-sm" onClick={() => setShowAdd((v) => !v)}>
              <Plus size={13} /> 添加来源
            </button>
          </>
        }
      />

      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated px-3 py-2 text-[11px]">
        <span className="text-muted">拉取通道</span>
        {proxy
          ? <><Badge tone="ok" dot>本地代理</Badge>
              <code className="font-mono text-[10.5px]">{proxy.host}:{proxy.port}</code></>
          : <><Badge tone="warn" dot>直连</Badge></>}
        <span className="text-faint">·</span>
        <span className="text-muted">分片写入支持：</span>
        {fragSupport.length
          ? fragSupport.map((k) => <Badge key={k} tone="ok">{KERNEL_LABEL[k] ?? k}</Badge>)
          : <Badge tone="warn">无</Badge>}
        <Help what="其余内核需接入它自己的原生导入器；PCC 只写自己那份片段，不会覆盖你的配置。" />
      </div>

      {Object.keys(cliInfo).length > 0 && (
        <details className="rounded-xl border border-line bg-surface">
          <summary className="cursor-pointer select-none px-4 py-2 text-[11.5px] font-medium text-muted">
            高级 / 详情：各内核导入路径与能力
          </summary>
          <Card className="border-0 shadow-none">
            <CardHeader title="各内核导入路径" icon={<Link2 size={13} />} dense
            subtitle="PCC 如何把订阅写进内核：走它的 CLI，还是回退到 PCC 写片段"
            right={
              <button className="btn-ghost btn-sm" onClick={() => void refreshCaps()}
                disabled={busy === 'caps'}
                title="清空能力缓存后重探（kctl.sh 刚装/刚更新时用；缓存 TTL 30s）">
                {busy === 'caps' ? <Spinner /> : <RefreshCw size={12} />} 重探能力
              </button>
            } />
          <div className="divide-y divide-line">
            {['xray', 'mihomo', 'sing-box'].map((k) => {
              const info = cliInfo[k] ?? {}
              const path = info.client_import?.path ?? 'unsupported'
              const tone = path === 'cli' ? 'ok' : path === 'fragment' ? 'info' : 'warn'
              const label = path === 'cli' ? '内核 CLI' : path === 'fragment' ? 'PCC 片段' : '不支持'
              return (
                <div key={k} className="flex flex-wrap items-center gap-2 px-4 py-2">
                  <span className="w-24 text-[12.5px] font-medium">{KERNEL_LABEL[k] ?? k}</span>
                  <Badge tone={tone as any}>{label}</Badge>
                  {info.available
                    ? <span className="text-[10.5px] text-faint">已发现 kctl.sh</span>
                    : <span className="text-[10.5px] text-faint">未发现 kctl.sh</span>}
                  {/* 只对本机角色（server/client）的落点提示：另一角色的目录存在与否
                      跟这台机器的 install.sh --mode update 无关，不该引导用户去修。 */}
                  {info.vendor?.role === role && info.vendor?.state === 'stale' && (
                    <Badge tone="warn">kctl 落后于发布版 · 跑一次 install.sh --mode update</Badge>
                  )}
                  {info.vendor?.role === role && info.vendor?.state === 'missing' && (
                    <Badge tone="warn">该装但没装 kctl.sh · 跑一次 install.sh --mode update</Badge>
                  )}
                  {path === 'fragment' ? null : null}
                  {path === 'unsupported' && (
                    <span data-keep className="text-[10.5px] text-faint">
                      · 既无 CLI 也不支持分片，导入会被拒绝（不会写坏配置）
                    </span>
                  )}
                </div>
              )
            })}
            </div>
          </Card>
        </details>
      )}

      {cert && (
        <Card className="border-warn/40 bg-warn-soft/40">
          <CardHeader title="服务端证书不受信任" icon={<ShieldAlert size={14} />} dense
            subtitle="常见于自签证书（例如还没配反向代理的服务器）" />
          <div className="space-y-2 p-4">
            <code className="block break-all rounded-lg border border-line bg-surface px-3 py-2 font-mono text-[12px]">
              {(cert.fingerprint || '').replace(/(.{2})(?=.)/g, '$1:')}
            </code>
            <button className="btn-primary btn-sm" onClick={() => void trustCert()} disabled={busy === 'cert'}>
              {busy === 'cert' ? <Spinner /> : <ShieldCheck size={13} />} 信任此证书
            </button>
          </div>
        </Card>
      )}

      {showAdd && (
        <Card>
          <CardHeader title="添加订阅来源" icon={<Plus size={13} />} dense
            subtitle="每个来源代表一台服务端；不同来源写不同片段，不会互相覆盖" />
          <div className="grid gap-3 p-4 sm:grid-cols-2">
            <Field label="订阅地址" hint="形如 https://<server>/sub/<订阅令牌>">
              <input className="input" value={url} onChange={(e) => setUrl(e.target.value)}
                placeholder="https://…/sub/…" />
            </Field>
            <Field label="来源标签" hint="用于界面上区分服务器，例如 server-a">
              <input className="input" value={label} onChange={(e) => setLabel(e.target.value)}
                placeholder="server-a" />
            </Field>
            <Field label="节点名前缀" hint="同名节点会加上这个前缀，避免两台服务器撞名">
              <input className="input" value={prefix} onChange={(e) => setPrefix(e.target.value)}
                placeholder="hk" maxLength={24} />
            </Field>
            <div className="flex items-end">
              <button className="btn-primary btn-sm" onClick={() => void addSource()} disabled={busy === 'add'}>
                {busy === 'add' ? <Spinner /> : <Save size={13} />} 添加并验证
              </button>
            </div>
          </div>
        </Card>
      )}

      <Card>
        <CardHeader title="订阅来源" icon={<Link2 size={13} />} dense
          subtitle={`${sources.length} 个来源`} />
        {loading ? (
          <div className="flex h-24 items-center justify-center"><Spinner /></div>
        ) : sources.length === 0 ? (
          <div className="px-4 py-10 text-center text-[12px] text-muted">
            还没有来源。点右上「添加来源」保存第一台服务端的订阅链接。
          </div>
        ) : (
          <div className="divide-y divide-line">
            {sources.map((s) => (
              <div key={s.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[12.5px] font-medium">{s.label || s.id}</span>
                    {s.prefix && <span className="tag">前缀 {s.prefix}</span>}
                    {Object.entries(s.kernel_source_id ?? {}).filter(([, v]) => !!v).map(([k, v]) => (
                      <span key={k} className="tag" title="内核里真实登记的 source id（删除/回收用它）">
                        {k} · {v}
                      </span>
                    ))}
                    {s.pin_sha256
                      ? <Badge tone="ok">已信任证书</Badge>
                      : <Badge tone="warn">证书未信任</Badge>}
                    {!s.enabled && <Badge tone="neutral">已停用</Badge>}
                  </div>
                  <div className="mt-0.5 truncate text-[10.5px] text-faint">{s.url_masked || '—'}</div>
                  <div className="mt-0.5 text-[10.5px] text-faint">
                    {s.last_sync ? `上次同步 ${fmtTime(s.last_sync)}` : '尚未同步'}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button className="btn-ghost btn-sm" onClick={() => void sync(s.id, true)} disabled={!!busy}>预演</button>
                  <button className="btn-outline btn-sm" onClick={() => void sync(s.id, false)} disabled={!!busy}>
                    {busy === s.id ? <Spinner /> : <RefreshCw size={12} />} 同步
                  </button>
                  <button className="btn-ghost btn-sm" onClick={() => void toggle(s)}>
                    {s.enabled ? '停用' : '启用'}
                  </button>
                  <button className="btn-ghost btn-sm text-danger" onClick={() => void removeSource(s.id, s.label)}>
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      {!isServer && kernelView && kernelView.state !== 'role_not_client' && (
        <Card>
          <CardHeader title="内核侧实况（Sing-box）" icon={<Database size={13} />} dense
            subtitle={kernelView.available
              ? `${kernelView.totals.sources} 个来源 · ${kernelView.totals.nodes} 个节点 · ${kernelView.totals.fragments} 个 PCC 片段`
              : '读取不到内核台账'} />
          {!kernelView.available ? (
            <EmptyState
              icon={<Database size={16} />}
              title={kernelView.installed ? '内核台账读取不到' : '未找到 sing-box 客户端'}
              hint={kernelView.reason || '原因未知（内核侧没有返回说明）'}
              compact />
          ) : kernelView.sources.length === 0 ? (
            <EmptyState
              icon={<Layers size={16} />}
              title="内核里还没有登记任何订阅"
              hint={kernelView.reason || '用 sing-box 面板导入订阅后，这里会按来源分组显示。'}
              compact />
          ) : (
            <div className="divide-y divide-line">
              {kernelView.sources.map((k) => {
                const nk = kernelNodes(k)
                return (
                  <div key={k.prefix || k.source_id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-[12.5px] font-medium">{k.name || k.prefix || k.source_id}</span>
                        {k.prefix && <span className="tag">前缀 {k.prefix}</span>}
                        {k.kind && <Badge tone="neutral">{k.kind}</Badge>}
                        {k.pcc
                          ? <Badge tone="ok">PCC 已登记{k.pcc.label ? ` · ${k.pcc.label}` : ''}</Badge>
                          : <Badge tone="warn">PCC 台账里没有</Badge>}
                      </div>
                      <div className="mt-0.5 truncate text-[10.5px] text-faint">
                        {k.url_host || '（台账无来源地址）'}
                        {k.added_at ? ` · 登记于 ${String(k.added_at)}` : ''}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge tone={nk.tone as any}>{nk.label}</Badge>
                      <span className="text-[10.5px] text-faint">最近同步 {kernelLast(k)}</span>
                      {k.fragment.exists
                        ? <Badge tone="ok" dot>片段 {k.fragment.name}</Badge>
                        : <Badge tone="neutral">无 PCC 片段</Badge>}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
          <div className="border-t border-line px-4 py-2 text-[10.5px] leading-relaxed text-faint">
            只读：节点数与片段状态直接来自内核的 <code className="font-mono">subscriptions.json</code> +
            <code className="ml-1 font-mono">nodes/</code>
            {kernelView.root ? <>，根目录 <code className="font-mono">{kernelView.root}</code></> : null}
          </div>
          {kernelView.pcc_only.length > 0 && (
            <div className="border-t border-warn/30 bg-warn-soft/30 px-4 py-2 text-[11px] text-muted">
              <AlertTriangle size={12} className="mr-1 inline align-[-1px] text-warn" />
              PCC 台账里有、内核台账里没有的来源：
              {kernelView.pcc_only.map((s) => (
                <span key={s.source_id} className="tag ml-1.5">{s.label || s.source_id}</span>
              ))}
              <span className="ml-1.5 text-faint">（同步一次通常会补上）</span>
            </div>
          )}
        </Card>
      )}

      {conflicts.length > 0 && (
        <Card className="border-warn/40">
          <CardHeader title="节点名冲突" icon={<AlertTriangle size={13} />} dense
            subtitle="不同来源出现同名节点；请给来源设置不同的「节点名前缀」" />
          <div className="divide-y divide-line">
            {conflicts.map((c, i) => (
              <div key={i} className="px-4 py-2 text-[11.5px]">
                <span className="tag mr-2">{c.kernel}</span>
                <span className="font-medium">{c.name}</span>
                <span className="ml-2 text-faint">来源：{(c.sources || []).join(' / ')}</span>
              </div>
            ))}
          </div>
        </Card>
      )}

      {results && results.length > 0 && (
        <Card>
          <CardHeader title="同步结果" icon={<CheckCircle2 size={13} />} dense />
          <div className="divide-y divide-line">
            {results.map((r, i) => (
              <div key={i} className="flex items-start gap-2 px-4 py-2">
                {r.ok ? <CheckCircle2 size={13} className="mt-0.5 shrink-0 text-ok" />
                  : <XCircle size={13} className="mt-0.5 shrink-0 text-danger" />}
                <div className="min-w-0 flex-1">
                  <div className="text-[12px]">
                    <span className="font-medium">{KERNEL_LABEL[r.kernel] ?? r.kernel}</span>
                    {r.source && <span className="ml-1 text-faint">· {r.source}</span>}
                    <span className={clsx('ml-2 text-[10.5px]', r.ok ? 'text-ok' : 'text-danger')}>{r.stage}</span>
                  </div>
                  <div className="text-[11px] text-muted">{r.message}</div>
                  {r.renamed && r.renamed.length > 0 && (
                    <div className="mt-0.5 text-[10.5px] text-faint">tag 去重：{r.renamed.join('、')}</div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}
