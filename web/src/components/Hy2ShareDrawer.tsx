/** 单节点「分享」抽屉：一份 HY2 节点配置 → M（mihomo）/ SB（sing-box）/ X（xray）能吃的片段，
 *  外加分享链接与订阅拉取链接。
 *
 *  用户原话要点（决定了这里的产品形状）：
 *    * "能给同一份节点配置生成不同客户端的配置/拉取链接" →
 *      每张客户端卡片里**两段式切换**（`节点配置` / `订阅链接`）+ **一个主按钮**，
 *      不是一个卡片堆四个按钮；
 *    * "开了 ECH 只能用它自己的客户端连" → 实测**不成立**（不带 ECH 也连得上，只是 SNI 明文；
 *      hysteria/mihomo/sing-box/xray 四家都能真的用上 ECH）。所以这里按**每个客户端能不能携带
 *      tls.ech** 给徽标，只有真的用不了的格式才置灰并写明原因（当前四家都可用）；
 *    * "分享链接含凭据，请勿公开发布" → 顶部/底部各一处警示，撕不掉的。
 *
 *  数据来源只有一条：`GET/POST /api/client/hysteria2/node/export`（PCC 只透传 kctl，
 *  四类片段全部由内核 `kctl server node export` 生成）。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, Check, Copy, Download, ExternalLink, Link2, Lock, RefreshCw, ShieldCheck, X,
} from 'lucide-react'
import clsx from 'clsx'
import { api, ApiError } from '../lib/api'
import { copyHint, copyText as copyToClipboard } from '../lib/clipboard'
import { Badge, Help, Modal, Spinner, useToast } from './ui'

/* ------------------------------------------------------------------ 后端契约 */
export interface ExportEch {
  supported?: boolean
  embedded?: boolean
  field?: string
  value?: string | null
}
export interface ExportFormat {
  id: string
  label: string
  supported: boolean
  reason: string
  config: string
  share_url: string
  lang: string
  download_name: string
  ech?: ExportEch
  credentials_masked?: boolean
  note?: string
}
export interface ExportShareService {
  ok: boolean
  port?: string
  reason?: string
}
export interface ExportOps {
  export: boolean
  subscription: boolean
  reason?: string
  share_service?: ExportShareService
}
export interface ExportView {
  node: string
  file: string
  host: string
  port: number
  port_spec: string
  hop: { enabled: boolean; range: string; first_port: number; range_length: number }
  auth: { auth_type: string; password_set: boolean; password_masked: string; revealed: boolean }
  obfs: { type: string; enabled: boolean; password_set: boolean; password_masked: string }
  tls: {
    sni: string; insecure: boolean; pin_sha256: string; cert_mode: string; cert_trusted: boolean
    ech: {
      enabled: boolean; public_name: string; gate_active: boolean; policy: string
      clients: Record<string, { supported: boolean; field: string; reason: string }>
      unsupported_reason: string
    }
  }
  formats: ExportFormat[]
  share_url: string
  /** 这条 URL 现在还带不带**真实**口令（false = 已脱敏，复制后要替换） */
  share_url_contains_credentials?: boolean
  /** 脱敏模式是否真的把 URL 里的口令换掉了 */
  share_url_masked?: boolean
  /** 内核漏脱敏、被 PCC 兜底抹掉的格式 id（空数组 = 内核自己脱敏到位） */
  credentials_scrubbed_in?: string[]
  contains_credentials: boolean
  masked: boolean
  warnings: string[]
  notes: string[]
  ops: ExportOps
  kctl?: { args?: string[]; code?: string }
}
export interface SubFormat {
  supported: boolean
  url: string
  token?: string
  scope: string
  created?: boolean
  reason: string
  content_bytes?: number
  expires_at?: number | null
  max_uses?: number
  used_count?: number
  revoke_hint?: string
}
export interface SubResult {
  node: string
  available: boolean
  reason: string
  share_service: ExportShareService
  formats: Record<string, SubFormat>
  created: number
  /** 这次发布选的有效期（小时）与次数上限（PCC 不提供 0/0） */
  ttl_hours?: number
  max_uses?: number
  notes: string[]
  contains_credentials: boolean
}

/** 卡片上要显示哪一个格式（hysteria 卡同时承载「分享链接」，因为 URI 只有它和 mihomo 认）。 */
const CARD_IDS = ['hysteria', 'mihomo', 'sing-box', 'xray'] as const
type CardId = typeof CARD_IDS[number]
const CARD_META: Record<CardId, { short: string; sub: string; kernel: string }> = {
  hysteria: { short: 'hysteria', sub: '官方客户端', kernel: '原生 yaml / hysteria2:// 链接' },
  mihomo: { short: 'mihomo', sub: 'Clash.Meta', kernel: 'proxies 片段 / 订阅' },
  'sing-box': { short: 'sing-box', sub: 'SagerNet', kernel: 'outbounds 片段 / 订阅' },
  xray: { short: 'xray', sub: 'Xray-core', kernel: 'xray ≥26.x（协议名 hysteria）' },
}
type Mode = 'config' | 'subscription'

/** 订阅发布的预设：**没有"永久 / 无限次"**（`/share/<token>` 无认证，永久链接 = 永久泄露）。
 *  与后端 `hy2.SUBSCRIPTION_TTL_PRESETS` / `SUBSCRIPTION_MAX_USES_PRESETS` 同一组值；
 *  用户必须显式选一个（默认 24h / 10 次，界面上看得见）。 */
const TTL_PRESETS = [
  { id: '1h', label: '1 小时', ttl_hours: 1 },
  { id: '24h', label: '24 小时', ttl_hours: 24 },
  { id: '7d', label: '7 天', ttl_hours: 168 },
] as const
const USES_PRESETS = [
  { id: '10', label: '10 次', max_uses: 10 },
  { id: '100', label: '100 次', max_uses: 100 },
] as const

export function nodeAddrText(v: ExportView | null): string {
  if (!v) return '—'
  const host = v.host.includes(':') ? `[${v.host}]` : v.host
  return `${host}:${v.port_spec || v.port || '—'}`
}

/* ------------------------------------------------------------------ 小组件 */
function KV({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <div className="text-[10px] uppercase tracking-wide text-faint">{k}</div>
      <div className={clsx('truncate text-[11.5px]', mono && 'font-mono')} title={typeof v === 'string' ? v : undefined}>
        {v}
      </div>
    </div>
  )
}

/** 代码块：等宽 + 可滚动；长内容不撑破卡片。 */
function CodeBlock({ text, tone }: { text: string; tone?: 'muted' }) {
  return (
    <pre className={clsx(
      'scroll-thin max-h-56 overflow-auto rounded-lg border border-line bg-ink/[0.03] p-2.5',
      'whitespace-pre text-[11px] leading-[1.55] font-mono',
      tone === 'muted' ? 'text-faint' : 'text-ink',
    )}>{text || '（空）'}</pre>
  )
}

function Segmented({ value, onChange, options }: {
  value: Mode
  onChange: (m: Mode) => void
  options: { id: Mode; label: string; badge?: string; disabled?: boolean }[]
}) {
  return (
    <div className="inline-flex rounded-lg border border-line bg-elevated p-0.5">
      {options.map(o => (
        <button key={o.id} type="button"
          disabled={o.disabled}
          title={o.disabled ? `${o.label}（不可用）` : o.label}
          onClick={() => onChange(o.id)}
          className={clsx(
            'rounded-md px-2 py-0.5 text-[11px] transition-colors',
            value === o.id ? 'bg-surface text-ink shadow-sm' : 'text-muted hover:text-ink',
            o.disabled && 'cursor-not-allowed opacity-40',
          )}>
          {o.label}{o.badge ? <span className="ml-1 text-[9.5px] text-faint">{o.badge}</span> : null}
        </button>
      ))}
    </div>
  )
}

function CopyBtn({ text, label = '复制', disabled, title }: {
  text: string; label?: string; disabled?: boolean; title?: string
}) {
  const { push } = useToast()
  const [done, setDone] = useState(false)
  return (
    <button className="btn-primary btn-sm" disabled={disabled || !text}
      title={title || (disabled || !text ? '没有可复制的内容' : '复制到剪贴板')}
      onClick={async () => {
        try {
          const ok = await copyToClipboard(text)
          push(ok ? 'ok' : 'info', copyHint(ok))
          if (ok) { setDone(true); setTimeout(() => setDone(false), 1600) }
        } catch {
          push('err', '浏览器拒绝了剪贴板访问')
        }
      }}>
      {done ? <Check size={12} /> : <Copy size={12} />} {done ? '已复制' : label}
    </button>
  )
}

function DownloadBtn({ text, name, disabled }: { text: string; name: string; disabled?: boolean }) {
  const { push } = useToast()
  const mime = name.endsWith('.json') ? 'application/json' : 'text/yaml'
  return (
    <button className="btn-outline btn-sm" disabled={disabled || !text}
      title={disabled || !text ? '没有可下载的内容' : `下载 ${name}`}
      onClick={() => {
        try {
          const blob = new Blob([text], { type: `${mime};charset=utf-8` })
          const url = URL.createObjectURL(blob)
          const a = document.createElement('a')
          a.href = url; a.download = name; a.click()
          setTimeout(() => URL.revokeObjectURL(url), 2000)
          push('ok', `已下载 ${name}`)
        } catch {
          push('err', '浏览器拒绝下载')
        }
      }}>
      <Download size={12} /> 下载
    </button>
  )
}

/* ------------------------------------------------------------------ 抽屉主体 */
export function Hy2ShareDrawer({ node, open, onClose }: {
  node: string
  open: boolean
  onClose: () => void
}) {
  const [view, setView] = useState<ExportView | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  // ⭐ 默认**脱敏**：打开抽屉只拿前缀；往内核要明文必须用户主动点「显示完整凭据」
  //    （reveal=1 是管理员操作 + 写审计；非管理员会拿到 403）。
  const [reveal, setReveal] = useState(false)
  const [revealErr, setRevealErr] = useState('')
  const [mode, setMode] = useState<Record<string, Mode>>({})
  const [subs, setSubs] = useState<SubResult | null>(null)
  const [subBusy, setSubBusy] = useState(false)
  const [subErr, setSubErr] = useState('')
  // 订阅发布必须**显式选**有效期与次数上限（后端对 0 直接 400：不允许永久/无限）
  const [ttlPreset, setTtlPreset] = useState('24h')
  const [usesPreset, setUsesPreset] = useState('10')
  const { push } = useToast()

  const load = useCallback(async (withReveal: boolean) => {
    if (!node) return
    setLoading(true)
    setRevealErr('')
    try {
      const q = new URLSearchParams({ node, format: 'all' })
      if (withReveal) q.set('reveal', '1')
      const v = await api.get<ExportView>(`/api/client/hysteria2/node/export?${q.toString()}`)
      setView(v)
      setReveal(withReveal)
      setErr('')
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const msg = ae?.message ?? (e instanceof Error ? e.message : String(e))
      // 要完整凭据但没权限（403）→ 只把原因摆在开关旁边，**不影响**当前脱敏视图。
      // 失败时也不清空 view：上一次成功的内容仍然有效（首帧本来就没有内容）。
      if (withReveal) setRevealErr(msg || '没有权限显示完整凭据（需要管理员）')
      else setErr(msg)
    } finally {
      setLoading(false)
    }
  }, [node])

  useEffect(() => {
    if (!open || !node) return
    setSubs(null); setSubErr(''); setMode({}); setRevealErr('')
    // 首帧**不带** reveal：打开抽屉看到的一定是脱敏值
    void load(false)
  }, [open, node, load])  // eslint-disable-line react-hooks/exhaustive-deps

  const formats = useMemo(() => {
    const by = new Map<string, ExportFormat>()
    for (const f of view?.formats || []) by.set(f.id, f)
    return by
  }, [view])

  const shareUrl = view?.share_url || formats.get('hysteria')?.share_url || ''
  // 脱敏模式（后端已把 URL 里的口令换成前缀）→ 这条链接复制后不能直接用，要替换口令
  const shareUrlMasked = !!view?.masked && !view?.auth.revealed

  const ttl = TTL_PRESETS.find(p => p.id === ttlPreset) || TTL_PRESETS[1]
  const uses = USES_PRESETS.find(p => p.id === usesPreset) || USES_PRESETS[0]

  const generateSubs = useCallback(async () => {
    if (!node) return
    setSubBusy(true); setSubErr('')
    try {
      const r = await api.post<SubResult>('/api/client/hysteria2/node/export',
        { node, ttl_hours: ttl.ttl_hours, max_uses: uses.max_uses,
          formats: ['mihomo', 'sing-box', 'xray', 'hysteria'] })
      setSubs(r)
      if (r.available) push('ok', r.created
        ? `已生成 ${r.created} 条订阅链接（${ttl.label} · 最多 ${uses.label}）`
        : '复用已有订阅链接')
      else push('info', r.reason || '分享服务不可用，暂时生成不了订阅链接')
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setSubErr(ae?.message ?? (e instanceof Error ? e.message : String(e)))
    } finally {
      setSubBusy(false)
    }
  }, [node, push, ttl, uses])

  const echClients = view?.tls.ech.clients || {}
  const echEnabled = !!view?.tls.ech.enabled

  // 每张卡默认落在"节点配置"；订阅链接只对 mihomo/sing-box 有（xray 核心没有订阅机制、
  // hysteria 原生只认配置文件 —— 后端对这两个会明确拒绝，前端就不给按钮）
  const modeOf = (id: string): Mode => mode[id] || 'config'

  return (
    <Modal open={open} onClose={onClose} width="xl"
      title={<span className="flex items-center gap-2">
        <Link2 size={14} /> 分享节点 <span className="font-mono">{node}</span>
        {echEnabled
          ? <Badge tone="accent" dot title="节点已启用 ECH（Encrypted Client Hello）">ECH 已开启</Badge>
          : <Badge tone="neutral">未开 ECH</Badge>}
      </span>}>
      {loading && !view && (
        <div className="flex h-32 items-center justify-center gap-2 text-[12px] text-muted">
          <Spinner /> 正在让内核导出这个节点的四类配置…
        </div>
      )}
      {err && !view && (
        <div className="rounded-lg border border-bad/25 bg-bad-soft p-3">
          <div className="flex items-center gap-1.5 text-[12.5px] font-medium text-bad">
            <AlertTriangle size={13} /> 导不出来
          </div>
          <div className="mt-1 text-[11.5px] leading-relaxed text-muted">{err}</div>
          <button className="btn-outline btn-sm mt-2" onClick={() => void load(reveal)}>
            <RefreshCw size={12} /> 重试
          </button>
        </div>
      )}

      {err && view && (
        <div className="rounded-lg border border-warn/30 bg-warn-soft px-2.5 py-2 text-[11.5px] text-warn">
          这次重新导出失败了（仍在显示上一次成功的结果）：{err}
        </div>
      )}

      {view && (
        <div className="space-y-3">
          {/* ---------- 顶部：节点事实 ---------- */}
          <div className="rounded-xl border border-line bg-elevated/40 p-3">
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <KV k="节点" v={<span className="font-medium">{view.node}</span>} />
              <KV k="地址" v={nodeAddrText(view)} mono />
              <KV k="端口跳跃" v={view.hop.enabled
                ? `${view.hop.range}（${view.hop.range_length} 个）`
                : '未开启（单端口）'} mono />
              <KV k="证书模式" v={<span className="flex items-center gap-1">
                <span className="tag">{view.tls.cert_mode || '—'}</span>
                {view.tls.insecure
                  ? <Badge tone="warn" title="不是公共 CA 签发：客户端必须 insecure=true（已附 pinSHA256）">自签/未知</Badge>
                  : <Badge tone="ok" title="公共 CA 签发，客户端可正常校验证书">公共 CA</Badge>}
              </span>} />
            </div>
            <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <KV k="SNI" v={view.tls.sni || '—'} mono />
              <KV k="认证" v={view.auth.password_set
                ? (view.auth.revealed
                  ? '已显示完整凭据'
                  : `已脱敏 ${view.auth.password_masked}（配置与分享链接里的口令都已脱敏）`)
                : '未设置'} />
              <KV k="obfs" v={view.obfs.enabled
                ? `salamander${view.obfs.password_set ? '（口令已设）' : ''}` : '未开启'} />
              <KV k="ECH" v={echEnabled
                ? `开（外层幌子 ${view.tls.ech.public_name || '—'}）` : '关'} />
            </div>
          </div>

          {/* ---------- ECH 说明（实测口径，不编） ---------- */}
          {echEnabled && (
            <div className="rounded-lg border border-accent/25 bg-accent-soft px-2.5 py-2 text-[11.5px] leading-relaxed">
              <div className="flex items-center gap-1.5 font-medium">
                <ShieldCheck size={13} /> 这个节点开了 ECH：能带 <code className="font-mono">tls.ech</code> 的客户端已经
                把 ECH 材料写进配置了
              </div>
              <div className="mt-1 text-muted">
                实测（内核 v2.12.3 / mihomo 1.19.32 / sing-box 1.14.7 / xray 26.3.27）四家都<b>真的</b>
                用上了 ECH；<b>不带 ECH 的客户端也照样能连上</b>，只是 SNI 变成明文 ——
                所以 ECH 是"隐私开关"，不是"访问控制"，这里不拿它当白名单（证据见内核
                <code className="font-mono"> docs/ECH-GATE.md</code>）。
                xray 的字段是 <code className="font-mono">tlsSettings.echConfigList</code>（base64）。
              </div>
            </div>
          )}

          {/* ---------- 四张卡 ---------- */}
          <div className="grid gap-2.5 lg:grid-cols-2">
            {CARD_IDS.map((id) => {
              const f = formats.get(id)
              const meta = CARD_META[id]
              const supported = !!f?.supported
              const echSupported = echClients[id]?.supported
              const m = modeOf(id)
              const sub = subs?.formats?.[id]
              const subSupported = id === 'mihomo' || id === 'sing-box'
              const configText = f?.config || ''
              const copyText = m === 'config' ? configText : (sub?.url ? absoluteShareUrl(sub.url, subs) : '')
              const subDisabled = !supported || !subSupported
              return (
                <div key={id} className={clsx(
                  'flex flex-col rounded-xl border p-2.5',
                  supported ? 'border-line bg-surface' : 'border-line/70 bg-elevated/30',
                )}>
                  {/* 卡片头：名字 + 可用性 + ECH 徽标 */}
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="text-[12.5px] font-semibold">{meta.short}</span>
                        <span className="text-[10.5px] text-faint">{meta.sub}</span>
                      </div>
                      <div className="truncate text-[10.5px] text-faint">{meta.kernel}</div>
                    </div>
                    <div className="flex shrink-0 flex-col items-end gap-1">
                      {supported
                        ? <Badge tone="ok" dot>可用</Badge>
                        : <Badge tone="neutral" dot>不可用</Badge>}
                      {echEnabled && supported && (
                        echSupported === false
                          ? <Badge tone="warn" title={echClients[id]?.reason || '这个客户端格式没有 tls.ech 字段'}>
                            无 ECH 字段
                          </Badge>
                          : <Badge tone="accent" title={`ECH 已写进配置：${f?.ech?.field || 'tls.ech'}`}>
                            ECH 已下发
                          </Badge>
                      )}
                    </div>
                  </div>

                  {/* 不可用 → 只给原因，不给假配置 */}
                  {!supported && (
                    <div className="mt-2 rounded-lg border border-line bg-elevated/50 p-2 text-[11px] leading-relaxed text-muted">
                      {f?.reason || '内核没有给出这个格式'}
                    </div>
                  )}

                  {supported && (
                    <>
                      {/* 一个开关 + 一个主按钮 */}
                      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                        <Segmented value={m} onChange={(v) => setMode(prev => ({ ...prev, [id]: v }))}
                          options={[
                            { id: 'config', label: '节点配置' },
                            {
                              id: 'subscription', label: '订阅链接',
                              disabled: subDisabled,
                              badge: subDisabled ? '×' : undefined,
                            },
                          ]} />
                        <div className="flex items-center gap-1.5">
                          {m === 'config' && (
                            <DownloadBtn text={configText} name={f?.download_name || `${view.node}.${f?.lang || 'txt'}`} />
                          )}
                          {m === 'subscription' && sub?.url && (
                            <button className="btn-outline btn-sm"
                              title="在新标签打开：这就是客户端的拉取地址"
                              onClick={() => window.open(absoluteShareUrl(sub.url, subs), '_blank', 'noopener')}>
                              <ExternalLink size={12} /> 打开
                            </button>
                          )}
                          <CopyBtn text={copyText} label="复制"
                            title={m === 'subscription'
                              ? (sub?.url ? '复制订阅链接（含凭据）' : '还没生成订阅链接')
                              : '复制配置片段'} />
                        </div>
                      </div>

                      {m === 'config' ? (
                        <div className="mt-2">
                          <CodeBlock text={configText} />
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10.5px] text-faint">
                            {f?.credentials_masked
                              ? <span className="text-warn">凭据已脱敏（只显示前缀）；要能直接用请勾选底部「显示完整凭据」（管理员，会记录审计）</span>
                              : <span>含完整凭据，可直接粘贴使用</span>}
                            {f?.ech?.field && echEnabled
                              ? <span className="ml-1 font-mono">ECH 字段：{f.ech.field}</span> : null}
                          </div>
                          {f?.note ? (
                            <div className="mt-1 rounded-lg border border-line bg-elevated/40 p-2 text-[10.5px] leading-relaxed text-muted">
                              {f.note}
                            </div>
                          ) : null}
                          {id === 'hysteria' && shareUrl && (
                            <div className="mt-2 rounded-lg border border-line bg-elevated/40 p-2">
                              <div className="flex items-center justify-between gap-2">
                                <div className="text-[11px] font-medium">分享链接（<code className="font-mono">hysteria2://</code>）</div>
                                <div className="flex gap-1.5">
                                  <button className="btn-outline btn-sm"
                                    title={shareUrlMasked
                                      ? '复制分享链接（口令已脱敏，复制后需替换真实凭据）'
                                      : '复制分享链接（含完整凭据）'}
                                    onClick={async () => {
                                      const ok = await copyToClipboard(shareUrl)
                                      push(ok ? 'ok' : 'info', copyHint(ok))
                                    }}>
                                    <Copy size={12} /> 复制链接
                                  </button>
                                </div>
                              </div>
                              <div className="mt-1 break-all rounded border border-line bg-ink/[0.03] p-1.5 font-mono text-[10.5px]">
                                {shareUrl}
                              </div>
                              <div className="mt-1 text-[10.5px] text-warn">
                                {shareUrlMasked
                                  ? <>脱敏模式：这条 URL 里的授权密码与 obfs 口令也已换成前缀（
                                    <b>复制后需替换真实凭据</b>）；要能直接用的完整链接请点
                                    「显示完整凭据」（管理员，会记录审计）。</>
                                  : <>这条链接里含完整授权密码与 obfs 口令，发给别人等于把节点给出去了。</>}
                              </div>
                            </div>
                          )}
                        </div>
                      ) : (
                        <div className="mt-2">
                          {!sub && (
                            <div className="rounded-lg border border-line bg-elevated/40 p-2 text-[11px] leading-relaxed text-muted">
                              订阅链接由你的分享服务（proxy-share-service）托管，内容就是<b>这一个节点</b>的
                              {meta.short} 配置（scope=single-node）。
                              <div className="mt-1.5 rounded border border-warn/25 bg-warn-soft px-2 py-1 text-[10.5px] text-warn">
                                发布出去的是<b>含口令的公开链接</b>（<code className="font-mono">/share/&lt;token&gt;</code>
                                无认证）。PCC 不提供「不过期 / 无限次」，有效期与领取次数必须选：
                              </div>
                              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                                <span className="text-[10.5px] text-faint">有效期</span>
                                {TTL_PRESETS.map(p => (
                                  <button key={p.id} type="button"
                                    className={clsx('btn-sm rounded-md border px-2 py-0.5 text-[11px]',
                                      ttlPreset === p.id
                                        ? 'border-accent bg-accent-soft text-accent-ink'
                                        : 'border-line bg-surface text-muted')}
                                    onClick={() => setTtlPreset(p.id)}>
                                    {p.label}
                                  </button>
                                ))}
                                <span className="ml-2 text-[10.5px] text-faint">最多领取</span>
                                {USES_PRESETS.map(p => (
                                  <button key={p.id} type="button"
                                    className={clsx('btn-sm rounded-md border px-2 py-0.5 text-[11px]',
                                      usesPreset === p.id
                                        ? 'border-accent bg-accent-soft text-accent-ink'
                                        : 'border-line bg-surface text-muted')}
                                    onClick={() => setUsesPreset(p.id)}>
                                    {p.label}
                                  </button>
                                ))}
                              </div>
                              <button className="btn-primary btn-sm mt-2" disabled={subBusy}
                                onClick={() => void generateSubs()}>
                                {subBusy ? <Spinner /> : <Link2 size={12} />}
                                生成订阅链接（{ttl.label} · 最多 {uses.label}）
                              </button>
                            </div>
                          )}
                          {sub && !sub.supported && (
                            <div className="rounded-lg border border-line bg-elevated/50 p-2 text-[11px] leading-relaxed text-muted">
                              {sub.reason || '这个格式没有订阅链接'}
                            </div>
                          )}
                          {sub && sub.supported && (
                            <div className="rounded-lg border border-line bg-elevated/40 p-2">
                              <div className="break-all rounded border border-line bg-ink/[0.03] p-1.5 font-mono text-[10.5px]">
                                {absoluteShareUrl(sub.url, subs)}
                              </div>
                              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10.5px] text-faint">
                                <Badge tone="info">{sub.scope === 'single-node' ? '只含这一个节点' : sub.scope}</Badge>
                                {sub.created ? <Badge tone="ok">新建</Badge> : <Badge tone="neutral">复用已有</Badge>}
                                {typeof sub.content_bytes === 'number'
                                  ? <span>{sub.content_bytes} B</span> : null}
                                {sub.expires_at
                                  ? <span>到期 {new Date(sub.expires_at * 1000).toLocaleString()}</span>
                                  : <span className="text-warn">有效期待确认（分享服务没回 expires_at）</span>}
                                {sub.max_uses ? <span>最多 {sub.max_uses} 次</span>
                                  : <span className="text-warn">次数上限待确认</span>}
                              </div>
                              <div className="mt-1 text-[10.5px] text-warn">
                                订阅链接里含凭据（等价密码），单独泄露就单独去分享服务里撤销（revoke）这一条。
                              </div>
                            </div>
                          )}
                          {id === 'hysteria' && (
                            <div className="mt-1 text-[10.5px] text-faint">
                              hysteria 原生客户端没有订阅机制（只认配置文件/链接），所以这张卡只有「节点配置」。
                            </div>
                          )}
                          {id === 'xray' && (
                            <div className="mt-1 text-[10.5px] text-faint">
                              xray 核心本身没有订阅/URL 拉取机制（那是 v2rayN / v2rayA 这类客户端的事），
                              所以这张卡只有「节点配置」——配置是<b>整份</b>的，存成 json 直接
                              <code className="mx-0.5 font-mono">xray run -c</code> 就能跑。
                            </div>
                          )}
                        </div>
                      )}
                    </>
                  )}
                </div>
              )
            })}
          </div>

          {subErr && (
            <div className="rounded-lg border border-bad/25 bg-bad-soft px-2.5 py-2 text-[11.5px] text-bad">
              订阅链接生成失败：{subErr}
            </div>
          )}
          {subs?.notes?.length ? (
            <ul className="list-disc space-y-1 pl-4 text-[10.5px] leading-relaxed text-faint">
              {subs.notes.map((n, i) => <li key={i}>{n}</li>)}
            </ul>
          ) : null}
          {view.warnings.length ? (
            <ul className="list-disc space-y-1 pl-4 text-[10.5px] leading-relaxed text-faint">
              {view.warnings.map((w, i) => <li key={i}>{w}</li>)}
            </ul>
          ) : null}

          {/* ---------- 底部：凭据警示（撕不掉） ---------- */}
          <div className="rounded-lg border border-bad/30 bg-bad-soft px-3 py-2">
            <div className="flex items-center gap-1.5 text-[12px] font-medium text-bad">
              <Lock size={13} /> 分享链接与订阅链接含凭据，请勿公开发布
            </div>
            <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
              这些 URL 里带的是节点的完整授权密码（等价于把这个节点给出去）。
              只发给你信任的人；发错了就去分享服务里单独撤销那一条，再重新生成一条新的。
            </div>
          </div>
        </div>
      )}

      {view && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2">
          <div className="min-w-0">
            <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
              <input type="checkbox" checked={reveal}
                onChange={(e) => { setRevealErr(''); void load(e.target.checked) }} />
              显示完整凭据
              <span className="text-warn">（会记录审计：谁在什么时候看了这个节点的凭据）</span>
            </label>
            <div className="mt-0.5 text-[10.5px] leading-relaxed text-faint">
              默认脱敏：四份配置与 <code className="font-mono">hysteria2://</code> 链接里的口令都只显示前缀。
              要明文必须管理员操作；非管理员点这里会收到 403，脱敏视图保持不变。
            </div>
            {revealErr && (
              <div className="mt-1 rounded-lg border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] text-warn">
                没能显示完整凭据：{revealErr}（当前显示的仍是脱敏值）
              </div>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Help name="四张卡各自的坑" source="docs/XRAY-HY2-EXPORT.md"
              what="四类配置全部由内核 `kctl server node export` 生成：hysteria 原生 / mihomo / sing-box / xray（四家都可用）。"
              when="xray 只吃 ≥26.x：协议名是 hysteria（不是 hysteria2），端口跳跃要 finalmask.quicParams.udpHop 且 interval 必填、带宽要带单位。xray run -test 通过不代表字段生效（搬家的字段只打 warning 或被静默丢弃）。"
              risk="别把不同客户端的片段混用：sing-box 的 tls.ech 必须是 PEM，hysteria/xray 的 ECH 是 base64，混了就握手失败。" />
            <button className="btn-outline btn-sm" onClick={() => void load(reveal)} disabled={loading}>
              {loading ? <Spinner /> : <RefreshCw size={12} />} 重新导出
            </button>
          </div>
        </div>
      )}
    </Modal>
  )
}

/** 分享服务托管的是相对路径 `/share/<token>`，要拼成能点的绝对地址。 */
export function absoluteShareUrl(url: string, subs: SubResult | null): string {
  if (!url) return ''
  if (/^https?:\/\//.test(url)) return url
  const port = subs?.share_service?.port || ''
  const loc = typeof window !== 'undefined' ? window.location : null
  if (!loc) return url
  const host = loc.hostname
  return port ? `${loc.protocol}//${host}:${port}${url}` : `${loc.protocol}//${host}${url}`
}

export const Hy2ShareDrawerClose = X
