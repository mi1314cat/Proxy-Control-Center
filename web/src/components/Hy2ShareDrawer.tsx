/** 节点「分享」抽屉（两步，2026-12 简化）：
 *  一份 HY2 节点配置 → hysteria / mihomo / sing-box / xray 能吃的东西 + 订阅拉取链接。
 *
 *  用户原话（决定了这里的产品形状）：
 *    * "这里面有两套密码和认证，客户端这边怎么配置？" + 原来那版让他填 host/reveal/ttl/
 *      max_uses 一堆"不知道是什么"的东西 → **只问两件事**：
 *        ① 分享给谁（四家客户端，可多选） ② 范围（单节点 / 全节点）；
 *      其余（host / reveal / 有效期 / 次数）**全部给合理默认**并收进「高级选项」（默认隐藏）。
 *    * "结果直接给：订阅链接 + 配置片段 + 一行'这串包含凭据，别外发'"。
 *    * "开了 ECH 只能用它自己的客户端连" → 实测**不成立**（不带 ECH 也连得上，只是 SNI 明文；
 *      hysteria/mihomo/sing-box/xray 四家都能真的用上 ECH）。所以按**每个客户端能不能携带
 *      tls.ech** 给徽标，只有真的用不了的格式才置灰并写明原因（当前四家都可用）。
 *
 *  数据来源只有一条：`GET/POST /api/client/hysteria2/node/export`（PCC 只透传 kctl，
 *  片段全部由内核 `kctl server node export` 生成；全节点范围也只做拼接，见后端
 *  `_merge_node_configs`）。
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
  /** scope=all-nodes 时：聚合了多少个节点 / 哪些节点没导出成功 */
  nodes?: number
  skipped_nodes?: string[]
}
export interface SubResult {
  node: string
  /** single-node / all-nodes（全节点聚合订阅的 scope） */
  scope?: string
  nodes?: string[]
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
type Step = 1 | 2
type Scope = 'single' | 'all'

/** 范围（第一步的第二个问题）：单节点 / 全节点订阅。 */
const SCOPES: { id: Scope; label: string; hint: string }[] = [
  { id: 'single', label: '单节点', hint: '订阅内容只含当前这一个节点（mihomo/sing-box）' },
  { id: 'all', label: '全节点', hint: '把本机全部节点聚合进一份订阅（只支持 mihomo/sing-box）' },
]

/** 高级选项里的口径说明（默认值就写在这里，不让人猜）。 */
const ADVANCED_DEFAULTS = {
  ttl: '24h',
  uses: '10',
  reveal: false,
}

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
  // 第一步的两个问题：分享给谁（可多选）+ 范围
  const [picked, setPicked] = useState<Record<CardId, boolean>>({
    hysteria: true, mihomo: true, 'sing-box': true, xray: true,
  })
  const [scope, setScope] = useState<Scope>('single')
  const [step, setStep] = useState<Step>(1)
  // 高级选项（默认折叠）：节点 / reveal / 有效期 / 次数 —— 都有合理默认值。
  //   ★ 节点是**下拉**（默认就选中你点「分享」的那个节点），不允许手输节点名/ID：
  //     用户原话"还是要让我输入什么 X 什么 ID" —— 抽屉里不该出现任何一个要背下来的标识。
  const [nodeName, setNodeName] = useState(node)
  const [nodeOpts, setNodeOpts] = useState<{ name: string; active?: boolean }[]>([])
  const [ttlPreset, setTtlPreset] = useState(ADVANCED_DEFAULTS.ttl)
  const [usesPreset, setUsesPreset] = useState(ADVANCED_DEFAULTS.uses)
  /** 真正生效的节点：默认 = 打开抽屉时的那个节点（自动带出，不用填） */
  const effNode = nodeName || node
  // 结果
  const [subs, setSubs] = useState<SubResult | null>(null)
  const [subBusy, setSubBusy] = useState(false)
  const [subErr, setSubErr] = useState('')
  const { push } = useToast()

  const load = useCallback(async (withReveal: boolean, targetNode?: string) => {
    const want = (targetNode || node || nodeName || '').trim()
    if (!want) return
    setLoading(true)
    setRevealErr('')
    try {
      // host 不再让用户填：后端默认自动挑（节点地址 → 出口源地址 → hostname -I）
      const q = new URLSearchParams({ node: want, format: 'all' })
      if (withReveal) q.set('reveal', '1')
      const v = await api.get<ExportView>(`/api/client/hysteria2/node/export?${q.toString()}`)
      setView(v)
      setReveal(withReveal)
      setErr('')
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const msg = ae?.message ?? (e instanceof Error ? e.message : String(e))
      // 要完整凭据但没权限（403）→ 只把原因摆在开关旁边，**不影响**当前脱敏视图。
      if (withReveal) setRevealErr(msg || '没有权限显示完整凭据（需要管理员）')
      else setErr(msg)
    } finally {
      setLoading(false)
    }
  }, [node, nodeName])

  useEffect(() => {
    if (!open || !node) return
    setSubs(null); setSubErr(''); setRevealErr(''); setStep(1)
    setNodeName(node)                       // 当前节点自动选中（下拉，不用手输）
    setPicked({ hysteria: true, mihomo: true, 'sing-box': true, xray: true })
    setScope('single')
    setTtlPreset(ADVANCED_DEFAULTS.ttl); setUsesPreset(ADVANCED_DEFAULTS.uses)
    // 首帧**不带** reveal：打开抽屉看到的一定是脱敏值
    void load(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, node])

  // 节点下拉的数据源：overview 里那份 `kctl server nodes`（只读，不用用户记节点名/ID）
  useEffect(() => {
    if (!open) return
    let alive = true
    api.get<{ nodes?: { name: string; active?: boolean }[] }>('/api/client/hysteria2/overview')
      .then((v) => { if (alive) setNodeOpts((v.nodes || []).map(n => ({ name: n.name, active: !!n.active }))) })
      .catch(() => { if (alive) setNodeOpts([]) })
    return () => { alive = false }
  }, [open])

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

  const chosen = CARD_IDS.filter(id => picked[id])
  // 订阅只对 mihomo / sing-box 有意义（hysteria 原生只认配置文件、xray 核心没有订阅机制）
  const subCapable = chosen.filter(id => id === 'mihomo' || id === 'sing-box')

  /** 第一步 → 第二步：真的要订阅链接时才打 POST（其余格式只展示片段）。 */
  const generate = useCallback(async () => {
    setStep(2)
    setSubErr(''); setSubs(null)
    if (!effNode) return
    if (!subCapable.length) {
      push('info', '这次没选 mihomo / sing-box：它们之外的格式没有订阅机制，下面只给配置片段')
      return
    }
    setSubBusy(true)
    try {
      const r = await api.post<SubResult>('/api/client/hysteria2/node/export',
        { node: effNode, scope, ttl_hours: ttl.ttl_hours, max_uses: uses.max_uses,
          formats: subCapable })
      setSubs(r)
      if (r.available) push('ok', r.created
        ? `已生成 ${r.created} 条订阅链接（${scope === 'all' ? '全节点' : '单节点'} · ${ttl.label} · 最多 ${uses.label}）`
        : '复用已有订阅链接')
      else push('info', r.reason || '分享服务不可用，暂时生成不了订阅链接')
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setSubErr(ae?.message ?? (e instanceof Error ? e.message : String(e)))
    } finally {
      setSubBusy(false)
    }
  }, [effNode, scope, subCapable, push, ttl, uses])

  const echClients = view?.tls.ech.clients || {}
  const echEnabled = !!view?.tls.ech.enabled

  return (
    <Modal open={open} onClose={onClose} width="xl"
      title={<span className="flex items-center gap-2">
        <Link2 size={14} /> 分享节点 <span className="font-mono">{effNode}</span>
        {echEnabled
          ? <Badge tone="accent" dot title="节点已启用 ECH（Encrypted Client Hello）">ECH 已开启</Badge>
          : <Badge tone="neutral">未开 ECH</Badge>}
        <span className="ml-1 text-[10.5px] font-normal text-faint">
          {step === 1 ? '第 1 步 / 2 · 只问两件事' : '第 2 步 / 2 · 结果'}
        </span>
      </span>}>
      {loading && !view && (
        <div className="flex h-32 items-center justify-center gap-2 text-[12px] text-muted">
          <Spinner /> 正在让内核导出这个节点的配置…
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

      {/* ============================== 第 1 步：只问两件事 */}
      {view && step === 1 && (
        <div className="space-y-3">
          {/* ---- 首屏（data-screen=share-first）：**只有两个选择 + 一个按钮**，其余全进「高级选项」 */}
          <div data-screen="share-first" className="rounded-xl border border-line bg-elevated/40 p-3">
            <div data-choice="1" className="flex flex-wrap items-center gap-2">
              <span className="text-[12px] font-semibold">① 分享给谁</span>
              <span className="text-[10.5px] text-faint">可多选；只给选中的客户端生成内容</span>
            </div>
            <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {CARD_IDS.map((id) => {
                const f = formats.get(id)
                const supported = !!f?.supported
                const on = picked[id]
                return (
                  <button key={id} type="button" disabled={!supported}
                    title={supported ? `包含 ${CARD_META[id].short} 的配置片段`
                      : (f?.reason || '内核没有给出这个格式')}
                    onClick={() => setPicked(prev => ({ ...prev, [id]: !prev[id] }))}
                    className={clsx('flex items-start gap-2 rounded-xl border p-2.5 text-left transition-colors',
                      on && supported ? 'border-accent bg-accent-soft/40'
                        : supported ? 'border-line bg-surface hover:border-line-strong'
                          : 'cursor-not-allowed border-line/70 bg-elevated/30 opacity-60')}>
                    <span className={clsx('mt-[3px] flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded border',
                      on && supported ? 'border-accent bg-accent text-white' : 'border-line-strong')}>
                      {on && supported ? <Check size={9} /> : null}
                    </span>
                    <span className="min-w-0">
                      <span className="block text-[12px] font-medium">{CARD_META[id].short}</span>
                      <span className="block truncate text-[10.5px] text-faint">{CARD_META[id].kernel}</span>
                      {!supported ? <span className="block text-[10px] text-warn">不可用</span> : null}
                    </span>
                  </button>
                )
              })}
            </div>

            <div data-choice="2" className="mt-3 flex flex-wrap items-center gap-2">
              <span className="text-[12px] font-semibold">② 范围</span>
              {SCOPES.map(s => (
                <button key={s.id} type="button" title={s.hint}
                  onClick={() => setScope(s.id)}
                  className={clsx('rounded-lg border px-2.5 py-1 text-[11.5px]',
                    scope === s.id ? 'border-accent bg-accent-soft text-accent-ink'
                      : 'border-line bg-surface text-muted hover:text-ink')}>
                  {s.label}
                </button>
              ))}
              <span className="text-[10.5px] text-faint">
                {SCOPES.find(s => s.id === scope)?.hint}
              </span>
            </div>

            {/* ---------- 高级选项：默认折叠，全部有合理默认值 ---------- */}
            <details className="mt-3 rounded-lg border border-line bg-surface px-2.5 py-2">
              <summary className="cursor-pointer text-[11.5px] font-medium">
                高级选项（默认隐藏 · 不填也能用）
                <span className="ml-1 font-normal text-faint">
                  默认：地址自动 / 脱敏 / {ttl.label} / 最多 {uses.label}
                </span>
              </summary>
              <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                <label className="block">
                  <span className="text-[10.5px] text-faint">节点（下拉选择，不用手输名字 / ID）</span>
                  <select className="input mt-0.5 h-8 w-full text-[11.5px]" value={effNode}
                    disabled={!nodeOpts.length}
                    onChange={(e) => {
                      const next = e.target.value
                      setNodeName(next); setSubs(null); setSubErr('')
                      void load(false, next)     // 换节点 = 重新导出（仍然默认脱敏）
                    }}>
                    {!nodeOpts.some(o => o.name === effNode) && (
                      <option value={effNode}>{effNode}（当前节点）</option>
                    )}
                    {nodeOpts.map(o => (
                      <option key={o.name} value={o.name}>
                        {o.name}{o.active ? ' · 运行中' : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <div>
                  <span className="text-[10.5px] text-faint">有效期</span>
                  <div className="mt-0.5 flex flex-wrap gap-1">
                    {TTL_PRESETS.map(p => (
                      <button key={p.id} type="button"
                        className={clsx('rounded-md border px-2 py-0.5 text-[11px]',
                          ttlPreset === p.id ? 'border-accent bg-accent-soft text-accent-ink'
                            : 'border-line bg-surface text-muted')}
                        onClick={() => setTtlPreset(p.id)}>{p.label}</button>
                    ))}
                  </div>
                </div>
                <div>
                  <span className="text-[10.5px] text-faint">最多领取</span>
                  <div className="mt-0.5 flex flex-wrap gap-1">
                    {USES_PRESETS.map(p => (
                      <button key={p.id} type="button"
                        className={clsx('rounded-md border px-2 py-0.5 text-[11px]',
                          usesPreset === p.id ? 'border-accent bg-accent-soft text-accent-ink'
                            : 'border-line bg-surface text-muted')}
                        onClick={() => setUsesPreset(p.id)}>{p.label}</button>
                    ))}
                  </div>
                </div>
                <div>
                  <span className="text-[10.5px] text-faint">凭据</span>
                  <label className="mt-1 flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
                    <input type="checkbox" checked={reveal}
                      onChange={(e) => { setRevealErr(''); void load(e.target.checked) }} />
                    显示完整凭据
                    <span className="text-warn">（会记录审计）</span>
                  </label>
                </div>
              </div>
              <div className="mt-1.5 text-[10.5px] leading-relaxed text-faint">
                对外地址：<b className="text-muted">自动</b>（内核挑：节点地址 → 出口源地址 → hostname -I）
                —— 这一项不需要你填，也就没有输入框。
                默认脱敏：四份配置与 <code className="font-mono">hysteria2://</code> 链接里的口令都只显示前缀。
                要明文必须管理员操作（非管理员点这里会收到 403，脱敏视图保持不变）。
                PCC 不提供「不过期 / 无限次」：<code className="font-mono">/share/&lt;token&gt;</code> 无认证，
                所以有效期与次数只能是上面的预设值。
              </div>
              {revealErr && (
                <div className="mt-1 rounded-lg border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] text-warn">
                  没能显示完整凭据：{revealErr}（当前显示的仍是脱敏值）
                </div>
              )}
            </details>

            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button className="btn-primary btn-sm" disabled={subBusy}
                onClick={() => void generate()}>
                {subBusy ? <Spinner /> : <Link2 size={12} />}
                生成分享内容（{chosen.length} 种客户端 · {scope === 'all' ? '全节点' : '单节点'}）
              </button>
              <span className="text-[10.5px] text-faint">
                其余选项都用了默认值；要改就展开「高级选项」。
              </span>
            </div>
          </div>

          <div className="rounded-lg border border-bad/30 bg-bad-soft px-3 py-2">
            <div className="flex items-center gap-1.5 text-[12px] font-medium text-bad">
              <Lock size={13} /> 分享链接与订阅链接含凭据，请勿公开发布
            </div>
          </div>
        </div>
      )}

      {/* ============================== 第 2 步：结果（订阅链接 + 配置片段） */}
      {view && step === 2 && (
        <div data-screen="share-result" className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <button className="btn-outline btn-sm"
              onClick={() => { setStep(1); setSubs(null); setSubErr('') }}>
              ← 改选择
            </button>
            <Badge tone="neutral">{scope === 'all' ? '全节点' : '单节点'}</Badge>
            {chosen.map(id => <Badge key={id} tone={formats.get(id)?.supported ? 'ok' : 'neutral'}>
              {CARD_META[id].short}
            </Badge>)}
            <span className="text-[11px] font-medium text-warn">
              这串包含凭据，别外发。
            </span>
            <div className="ml-auto">
              <button className="btn-ghost btn-sm" onClick={() => void load(reveal)} disabled={loading}>
                {loading ? <Spinner /> : <RefreshCw size={12} />} 重新导出
              </button>
            </div>
          </div>

          {scope === 'all' && (
            <div className="rounded-lg border border-line bg-elevated/50 px-2.5 py-2 text-[11px] leading-relaxed text-muted">
              全节点范围只影响<b>订阅链接</b>（把本机全部节点聚合进一份 mihomo / sing-box 订阅）；
              下面的配置片段仍然是<b>当前这个节点</b>的（一份片段里塞多个节点不是合法配置）。
            </div>
          )}

          {/* 订阅只有 mihomo / sing-box 有；先在顶部给"链接区" */}
          <div className="rounded-xl border border-line bg-elevated/30 p-2.5">
            <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
              <span className="text-[11.5px] font-semibold">订阅链接</span>
              <span className="text-[10.5px] text-faint">
                客户端拉取用；内容来自你的分享服务（PCC 不托管 /share/）
              </span>
            </div>
            {subBusy && <div className="flex items-center gap-1.5 text-[11px] text-muted">
              <Spinner /> 正在发布到分享服务…
            </div>}
            {subErr && (
              <div className="rounded-lg border border-bad/25 bg-bad-soft px-2.5 py-2 text-[11.5px] text-bad">
                订阅链接生成失败：{subErr}
              </div>
            )}
            {!subBusy && !subs && !subErr && (
              <div className="text-[11px] leading-relaxed text-muted">
                还没生成：{subCapable.length
                  ? '点上面的「生成分享内容」'
                  : '这次没选 mihomo / sing-box —— hysteria 原生没有订阅机制、xray 核心也没有，'
                    + '它们只给下面的配置片段'}。
              </div>
            )}
            {subs && (
              <div className="space-y-1.5">
                {subs.available === false && (
                  <div className="text-[11px] text-warn">{subs.reason || '分享服务不可用'}</div>
                )}
                {Object.entries(subs.formats).map(([id, sub]) => (
                  <div key={id} className="rounded-lg border border-line bg-surface px-2 py-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[11.5px] font-medium">{CARD_META[id as CardId]?.short || id}</span>
                      {sub.supported
                        ? <Badge tone="ok" dot>{sub.created ? '新建' : '复用已有'}</Badge>
                        : <Badge tone="neutral" dot>没有订阅</Badge>}
                      {sub.scope === 'all-nodes' ? <Badge tone="info">全节点</Badge>
                        : sub.scope ? <Badge tone="info">只含这一个节点</Badge> : null}
                      {typeof sub.nodes === 'number'
                        ? <span className="text-[10px] text-faint">{sub.nodes} 个节点</span> : null}
                      {typeof sub.content_bytes === 'number'
                        ? <span className="text-[10px] text-faint">{sub.content_bytes} B</span> : null}
                      {sub.expires_at
                        ? <span className="text-[10px] text-faint">
                            到期 {new Date(sub.expires_at * 1000).toLocaleString()}</span> : null}
                    </div>
                    {sub.supported && sub.url ? (
                      <>
                        <div className="mt-1 break-all rounded border border-line bg-ink/[0.03] p-1.5 font-mono text-[10.5px]">
                          {absoluteShareUrl(sub.url, subs)}
                        </div>
                        <div className="mt-1 flex items-center gap-1.5">
                          <CopyBtn text={absoluteShareUrl(sub.url, subs)} label="复制订阅链接"
                            title="复制订阅链接（含凭据，别外发）" />
                          <button className="btn-outline btn-sm"
                            title="在新标签打开：这就是客户端的拉取地址"
                            onClick={() => window.open(absoluteShareUrl(sub.url, subs), '_blank', 'noopener')}>
                            <ExternalLink size={12} /> 打开
                          </button>
                        </div>
                      </>
                    ) : (
                      <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
                        {sub.reason || '这个格式没有订阅链接'}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 配置片段（每个选中的客户端一张卡）—— 结果区三样之一：可复制/可下载 */}
          <div className="text-[11.5px] font-semibold">配置片段（可复制 / 可下载）</div>
          <div className="grid gap-2.5 lg:grid-cols-2">
            {chosen.map((id) => {
              const f = formats.get(id)
              const meta = CARD_META[id]
              const supported = !!f?.supported
              const echSupported = echClients[id]?.supported
              const configText = f?.config || ''
              return (
                <div key={id} className={clsx(
                  'flex flex-col rounded-xl border p-2.5',
                  supported ? 'border-line bg-surface' : 'border-line/70 bg-elevated/30',
                )}>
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

                  {!supported && (
                    <div className="mt-2 rounded-lg border border-line bg-elevated/50 p-2 text-[11px] leading-relaxed text-muted">
                      {f?.reason || '内核没有给出这个格式'}
                    </div>
                  )}

                  {supported && (
                    <>
                      <div className="mt-2 flex items-center justify-between gap-1.5">
                        <span className="text-[10.5px] font-medium text-muted">节点配置</span>
                        <div className="flex items-center gap-1.5">
                          <DownloadBtn text={configText} name={f?.download_name || `${view.node}.${f?.lang || 'txt'}`} />
                          <CopyBtn text={configText} label="复制配置" title="复制配置片段" />
                        </div>
                      </div>
                      <div className="mt-1">
                        <CodeBlock text={configText} />
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10.5px] text-faint">
                          {f?.credentials_masked
                            ? <span className="text-warn">凭据已脱敏（只显示前缀）；要能直接用请勾选「显示完整凭据」（管理员，会记录审计）</span>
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
                            <div className="mt-1 break-all rounded border border-line bg-ink/[0.03] p-1.5 font-mono text-[10.5px]">
                              {shareUrl}
                            </div>
                            <div className="mt-1 text-[10.5px] text-warn">
                              {shareUrlMasked
                                ? <>脱敏模式：这条 URL 里的授权密码与 obfs 口令也已换成前缀（
                                  <b>复制后需替换真实凭据</b>）；要能直接用的完整链接请勾选
                                  「显示完整凭据」（管理员，会记录审计）。</>
                                : <>这条链接里含完整授权密码与 obfs 口令，发给别人等于把节点给出去了。</>}
                            </div>
                          </div>
                        )}
                        {id === 'xray' && (
                          <div className="mt-1 text-[10.5px] text-faint">
                            xray 核心本身没有订阅/URL 拉取机制（那是 v2rayN / v2rayA 这类客户端的事），
                            所以这张卡只有「节点配置」——配置是<b>整份</b>的，存成 json 直接
                            <code className="mx-0.5 font-mono">xray run -c</code> 就能跑。
                            xray 只吃 ≥26.x（协议名 hysteria）。
                          </div>
                        )}
                        {id === 'hysteria' && (
                          <div className="mt-1 text-[10.5px] text-faint">
                            hysteria 原生客户端没有订阅机制（只认配置文件/链接），所以只有「节点配置」。
                          </div>
                        )}
                      </div>
                    </>
                  )}
                </div>
              )
            })}
          </div>

          <details className="rounded-lg border border-line bg-elevated/30 px-2.5 py-2">
            <summary className="cursor-pointer text-[11.5px] font-medium">
              说明与提醒（默认折叠）：ECH / 警告 / 备注
            </summary>
            <div className="mt-1.5 space-y-1.5">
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
            </div>
          </details>

          <div className="rounded-lg border border-bad/30 bg-bad-soft px-3 py-2">
            <div className="flex items-center gap-1.5 text-[12px] font-medium text-bad">
              <Lock size={13} /> 分享链接与订阅链接含凭据，请勿公开发布
            </div>
            <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
              这串包含凭据，别外发。这些 URL 里带的是节点的完整授权密码（等价于把这个节点给出去）；
              只发给你信任的人，发错了就去分享服务里单独撤销那一条，再重新生成一条新的。
            </div>
          </div>
        </div>
      )}

      {view && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2">
          <div className="min-w-0">
            <div className="text-[10.5px] leading-relaxed text-faint">
              节点：<span className="font-mono">{view.node}</span> · 地址
              <span className="ml-1 font-mono">{nodeAddrText(view)}</span>
              {view.tls.cert_mode ? <> · 证书 <span className="tag">{view.tls.cert_mode}</span></> : null}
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
