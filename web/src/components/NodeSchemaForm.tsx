import React, { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { AlertTriangle, CheckCircle2, Play, XCircle } from 'lucide-react'
import { api, ApiError, type NodeClientConfig as NodeClientConfigData } from '../lib/api'
import { useStore } from '../lib/store'
import { notifyNodesChanged } from '../lib/nodesChanged'
import { Field, Help, Spinner, useToast } from './ui'
import { NodeClientConfig } from './NodeClientConfig'
import { NodeShareDialog } from './NodeShareDialog'
import {
  applyPreset, fieldLabel, isRangePort, isRequired, issuesByField, jsonFieldIssue,
  localValidate, presetsOf, toParams, toText, initialValues, visibleGroups, bootForm,
  applyCertSelection, certFieldRole, certOptionLabel, enumOptionLabel,
  derivedDisplay, fieldsOf, landingFallbackDest, presetBlocksFallback,
  type CertEntry, type FieldIssue, type FormValues, type LandingStatusLite,
  type NodeSchemaDoc, type NodeSchemaField, type NodeSchemaPreset,
} from '../lib/nodeSchema'

/** 自定义建节点：按**内核自报的字段表**画一张动态表单。
 *
 *  只做四件事，一件都不多做：
 *    1. 按 `group` 分卡片、`advanced:true` 折进「高级」、`show_if` 联动显隐；
 *    2. `enum` 画下拉（选项来自内核）、`bool` 画勾选、`port/int` 只收数字；
 *       `json` 画等宽 `<textarea>`（失焦/提交前校验，错误就地显示）；
 *       `port` 且内核标了 `range:true` 的才画**文本**输入（收 `30500-30510` 区间）；
 *    3. `secret` 字段用密码框且**不回显默认值**：留空 = 由内核自动生成；
 *    4. 提交前本地拦一次（必填 / 类型 / 端口范围 / 端口区间 / JSON），提交后把内核
 *       回执照实展示（节点名 / 端口 / `used_defaults` 告诉用户哪些是内核自动决定的）。
 *
 *  ⚠ **hook 顺序红线**：本组件与 `Row` 都有早退（`return <X/>`）。所有 hook 必须在
 *  第一个早退**之前**无条件调用完 —— 早退之后加 hook 曾直接导致生产白屏（React #310）。
 *
 *  预设是"字段集的一个子集"：点一下只预填，不提交（用户能继续改）。
 *
 *  **证书选择器**（R4-B）：`type=path` 且名字是证书/私钥的字段（`cert`/`key`/
 *  `cert_file`/`key_file`）渲染成"选证书 → 自动填路径 + 自动填域名"，
 *  下拉的候选来自 `GET /api/hosts/local/certs`（`certs` 表，PCC 只存路径与域名，
 *  **从不把证书/私钥内容读给前端**）。仍然保留下面那个文本框 → 手输路径永远可用
 *  （机器上可能有没被扫描到的证书）；清单读不到就整块降级成原来的文本框 + 一句原因。
 *
 *  另外有一个**可选**开关：「创建后挂到 Argo 隧道」。默认关，勾了才带
 *  `attach_argo`；Argo 没装时开关是灰的（只说明原因，不报错、不换页面）。
 *  资格由后端硬判（Reality / 裸 TCP / UDP / ENC 挂不上 CDN），前端不复制白名单。
 *
 *  **「用伪装页」按钮**（R6-A）：`fallback_dest`（回落目标）旁边多一个次要按钮，
 *  点一下把它填成**伪装页实际监听的纯端口**（xray 认 `18080` = `127.0.0.1:18080`），
 *  旁边写明 `127.0.0.1:<端口>（伪装页实际端口）`。伪装页没启动 / 读不到状态 →
 *  按钮禁用并**写清原因**（不静默失效）；手输端口永远照旧，按钮只是快捷方式。
 */

/** 后端 `data.argo` 的形状：挂上了 `{ok:true, host}`；没挂上一定带 `reason`。 */
export interface ArgoAttachResult {
  ok: boolean
  host: string
  reason?: string
}

/** 伪装页状态的取数口（PCC 自己的单例静态服务，不是内核）。 */
const LANDING_API = '/api/landing/status'

/** 证书选择器传给孩子控件的那一份（`Row` 不自己取数，取数只在表单这一层）。 */
interface CertPicker {
  certs: CertEntry[]
  certError: string
  picked: string
  onPick: (certPath: string) => void
}

/** 「用伪装页」按钮传给 `Row` 的那一份：伪装页状态 + 这一档到底能不能带回落。
 *  取数只在表单这一层，孩子控件只按它画（与 `CertPicker` 同一套写法）。 */
interface LandingPicker {
  status: LandingStatusLite | null
  error: string
  /** 非空 = 这一档不能用回落（内核声明的互斥），文案直接给用户看 */
  blocked: string
  /** 协议/安全层/tier/ENC 是否满足「回源到本机伪装页」的支持条件 */
  supported: boolean
}

/** 隧道只读全景里我们用到的几项（`GET /api/tunnel/status`）。 */
interface TunnelLite {
  installed: boolean
  running: boolean | null
  domain: string | null
  reason?: string | null
  capabilities?: {
    commands?: Record<string, { supported?: boolean; reason?: string }>
    error?: string
  }
}

export interface NodeCreateResult {
  ok: boolean
  supported?: boolean
  project?: string
  proto?: string
  node?: string | null
  protocol?: string
  port?: number | null
  transport?: string | null
  security?: string | null
  flow?: string | null
  /** 内核回执里的服务动作（如 restarted）；不同内核可能没有这个字段 */
  service?: string | null
  used_defaults?: string[]
  effective?: Record<string, unknown>
  submitted?: string[]
  message?: string
  /** 勾了「创建后挂到 Argo 隧道」才有：挂载结果（失败也带原因） */
  argo?: ArgoAttachResult
  /** 建成功后回执自带的**这个节点**的客户端配置（本内核 + Mihomo） */
  client?: NodeClientConfigData
}

/** 证书清单的取数口（`certs` 表；只回路径与域名，不回证书内容）。 */
const CERTS_API = '/api/hosts/local/certs'

export function NodeSchemaForm({ project, proto, schema, onCreated, autoFirstPreset = false }: {
  project: string
  proto: string
  schema: NodeSchemaDoc
  onCreated?: (res: NodeCreateResult) => void
  /** 打开就把**内核给的第一个预置档**应用上并点亮那个按钮（默认 false = 老行为）。
   *
   *  「一键部署 → 自定义」**不传**（保持原样）；「添加节点 → 自定义」传 true，
   *  用户一眼看到"我现在是哪一档、它为什么值得选"。
   *  底座仍然是 `initialValues(schema)`（内核默认值），PCC 不硬编码任何默认值。 */
  autoFirstPreset?: boolean
}) {
  const { push } = useToast()
  const { hosts } = useStore()
  /** 当前主机上下文：PCC 当前单机双角色，hosts 里只有 local 一行；取真实 id，
   *  取不到才回落 local。证书/清点都跟着它，不再由组件各自写死。 */
  const hostId = useMemo(
    () => hosts.find((h) => h.kind === 'local')?.id ?? hosts[0]?.id ?? 'local',
    [hosts])
  const [values, setValues] = useState<FormValues>(() => bootForm(schema, autoFirstPreset).values)
  const [activePreset, setActivePreset] = useState(() => bootForm(schema, autoFirstPreset).presetId)
  const [issues, setIssues] = useState<FieldIssue[]>([])
  const [serverError, setServerError] = useState('')
  const [result, setResult] = useState<NodeCreateResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [shareOpen, setShareOpen] = useState(false)
  // ---- 可选的「创建后挂到 Argo 隧道」（默认关；一键全协议那条路不带它）
  const [tunnel_, setTunnel] = useState<TunnelLite | null>(null)
  const [attachArgo, setAttachArgo] = useState(false)
  const [argoTunnelName, setArgoTunnelName] = useState('default')
  const [argoHost, setArgoHost] = useState('')
  /** 当前协议/预置/传输/安全层/ENC/回落是否**合格**挂 Argo（后端只读检查）。 */
  const [argoEligibility, setArgoEligibility] = useState<{
    eligible: boolean
    reason: string
    transport?: string
    security?: string
    enc?: boolean
    fallbacks?: boolean
  } | null>(null)
  const [argoEligibilityLoading, setArgoEligibilityLoading] = useState(false)
  // ---- 证书选择器（R4-B）：清单来自 `GET /api/hosts/local/certs`
  const [certList, setCertList] = useState<CertEntry[]>([])
  const [certError, setCertError] = useState('')
  const [pickedCertPath, setPickedCertPath] = useState('')
  const [certNote, setCertNote] = useState('')
  const [certNoteBad, setCertNoteBad] = useState(false)
  // ---- 伪装页状态（R6-A）：`fallback_dest` 的「用伪装页」按钮要读它的实际端口。
  //      读不到/没启动只让按钮禁用并说明原因，**绝不挡建节点**（不弹错、不崩）。
  const [landing, setLanding] = useState<LandingStatusLite | null>(null)
  const [landingError, setLandingError] = useState('')

  // 换内核 / 换协议：整表按新 schema 重铺，**不保留**上一份的值（避免"看起来填了"）
  useEffect(() => {
    const boot = bootForm(schema, autoFirstPreset)
    setValues(boot.values)
    setActivePreset(boot.presetId)
    setIssues([])
    setServerError('')
    setResult(null)
    setShareOpen(false)
    setPickedCertPath('')
    setCertNote('')
    setCertNoteBad(false)
    setAttachArgo(false)
    setArgoEligibility(null)
  }, [schema, autoFirstPreset])

  // 证书清单：读不到就降级成"手输路径 + 一句原因"，**绝不挡建节点**（不弹错、不崩）
  // 取数口跟随当前 host（不再写死 local）。
  const certsApi = hostId === 'local'
    ? CERTS_API
    : `/api/hosts/${encodeURIComponent(hostId)}/certs`
  useEffect(() => {
    let alive = true
    void api.get<{ certs?: CertEntry[] }>(certsApi)
      .then((doc) => {
        if (!alive) return
        const list = Array.isArray(doc?.certs) ? doc.certs : []
        setCertList(list)
        setCertError('')
      })
      .catch((e) => {
        if (!alive) return
        setCertList([])
        setCertError(e instanceof Error ? e.message : String(e))
      })
    return () => { alive = false }
  }, [certsApi])

  // 选中一张证书 → 路径 + 域名一起填。填不上的部分在下面说明，**不瞎填**
  const pickCert = (certPath: string) => {
    setPickedCertPath(certPath)
    setCertNote('')
    setCertNoteBad(false)
    if (!certPath) return
    const entry = certList.find((c) => (c.cert_path || '') === certPath)
    if (!entry) return
    const res = applyCertSelection(schema, values, entry)
    setValues(res.values)
    // 填上的字段如果之前有报错，就地消掉（否则用户改对了还红着）
    setIssues((prev) => prev.filter((i) => !res.filled.includes(i.field)))
    setServerError('')
    const parts = [res.error ? `没法自动填：${res.error}` : '', res.note].filter(Boolean)
    setCertNote(parts.join('；'))
    setCertNoteBad(!!res.error)
  }

  // 隧道装没装只影响这个开关灰不灰；读不到就按"没装"处理（不弹错、不挡建节点）
  useEffect(() => {
    let alive = true
    void api.get<TunnelLite>('/api/tunnel/status')
      .then((doc) => {
        if (!alive) return
        setTunnel(doc)
        const domain = (doc.domain ?? '').trim()
        if (domain) setArgoHost((prev) => prev || domain)
      })
      .catch((e) => {
        if (!alive) return
        setTunnel({
          installed: false, running: null, domain: null,
          reason: `读不到 Argo 的状态（${e instanceof Error ? e.message : String(e)}），先按没装处理`,
        })
      })
    return () => { alive = false }
  }, [])

  const argoAttachCap = tunnel_?.capabilities?.commands?.['tunnel.attach']
  const argoUsable = !!tunnel_?.installed && argoAttachCap?.supported !== false
  const argoWhy = !tunnel_
    ? '正在确认这台机器的 Argo…'
    : !tunnel_.installed
      ? (tunnel_.reason || '这台机器没装 Argo，装好后这里就能勾选')
      : argoAttachCap?.supported === false
        ? (argoAttachCap.reason || '这台机器的 Argo 没有声明挂载能力，装好后这里就能勾选')
        : ''
  const argoEligible = argoEligibility?.eligible === true
  const argoEligibilityReason = (argoEligibility?.reason || '').trim()

  // 当前组合能不能挂 Argo：完全由后端 `argo_attach.expected()/judge()` 判，
  // 前端不复制白名单。参数用 `toParams()`（与创建提交同一份），所以预置/传输/
  // 安全层/ENC/回落变化都会重新判；读不到就按"不合格"处理，不显示可勾的开关。
  useEffect(() => {
    if (!schema.supported) {
      setArgoEligibility(null)
      setArgoEligibilityLoading(false)
      return
    }
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    setArgoEligibilityLoading(true)
    const params = toParams(schema, values)
    timer = setTimeout(() => {
      void api.post<{ eligible: boolean; reason: string }>(
        '/api/node-schema/argo-eligibility',
        { project, proto, params })
        .then((doc) => {
          if (!alive) return
          setArgoEligibility({
            eligible: !!doc?.eligible,
            reason: String(doc?.reason || ''),
            transport: String((doc as { transport?: unknown })?.transport || ''),
            security: String((doc as { security?: unknown })?.security || ''),
            enc: !!(doc as { enc?: unknown })?.enc,
            fallbacks: !!(doc as { fallbacks?: unknown })?.fallbacks,
          })
        })
        .catch((e) => {
          if (!alive) return
          setArgoEligibility({
            eligible: false,
            reason: '读不到 Argo 资格判断（' + (e instanceof Error ? e.message : String(e))
              + '）；先不显示挂载选项，节点照常建。',
          })
        })
        .finally(() => { if (alive) setArgoEligibilityLoading(false) })
    }, 180)
    return () => {
      alive = false
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [project, proto, schema, values])

  // 资格变了就不许继续带着旧的 Argo 勾选提交（否则用户看到的是"不能挂"却还带着）。
  useEffect(() => {
    if (argoEligibility && !argoEligibility.eligible && attachArgo) {
      setAttachArgo(false)
    }
  }, [argoEligibility, attachArgo])

  // 伪装页状态：进页面读一次就够（它由用户在「伪装页」页启停；读不到只禁用按钮）
  useEffect(() => {
    let alive = true
    void api.get<LandingStatusLite>(LANDING_API)
      .then((doc) => {
        if (!alive) return
        setLanding(doc || null)
        setLandingError('')
      })
      .catch((e) => {
        if (!alive) return
        setLanding(null)
        setLandingError(e instanceof Error ? e.message : String(e))
      })
    return () => { alive = false }
  }, [])

  const groups = useMemo(() => visibleGroups(schema, values), [schema, values])
  const presets = presetsOf(schema)
  const advanced = groups.find((g) => g.group === 'advanced') ?? null
  const normal = groups.filter((g) => g.group !== 'advanced')
  const byField = useMemo(() => issuesByField(issues), [issues])

  // 「用伪装页」还要看**这一档**能不能带回落：VLESS 开会话加密 (ML-KEM) 时内核与
  // fallbacks 硬互斥（填了也不写进配置，只回 warnings）。原因写清，按钮禁用。
  // 取 `values.preset`（下拉/按钮都会改它，且内核默认值就在里面）优先，`activePreset`
  // 只是兜底 —— 两者不一致时以用户真正要提交的那一档为准。
  const presetNow = (values.preset || activePreset || '').trim()
  const fallbackBlocked = useMemo(() => (presetBlocksFallback(schema, presetNow)
    ? '当前预置档带 ML-KEM 会话加密：内核不让它和回落同时出现（填了也不会写进配置）。'
      + '换一个不带 ML-KEM 的 TLS 预置档再勾选「回源到本机伪装页」；手填端口仍然可用。'
    : ''), [schema, presetNow])
  // 派生只读字段（传输 / 安全层 / 加密增强 / Flow）的**显示值**要跟着当前预置档走：
  // 它们的 `default` 只属于内核默认预置（xray ①）—— 点了 ④ 还显示 raw/reality 就是撒谎。
  // 只影响显示，提交仍走 `toParams()`（派生字段一个都不提交）。
  const derivedText = useMemo(() => {
    const out: Record<string, string> = {}
    const pid = (values.preset || activePreset || '').trim()
    for (const f of fieldsOf(schema)) {
      if (f.derived) out[f.name] = derivedDisplay(f, schema, pid)
    }
    return out
  }, [schema, values.preset, activePreset])

  // 「回源到本机伪装页」只在 VLESS/Trojan + TLS + tier=cdn + 未开 ML-KEM 时成立。
  // 判定依据仍是内核 schema 的字段/预置值，不另抄白名单：protocol/security/tier。
  const protoNow = String(values.proto || proto || '').trim().toLowerCase()
  const securityNow = String(derivedText.security || values.security || '')
    .trim().toLowerCase()
  const tierNow = String(values.tier || 'cdn').trim().toLowerCase()
  const fallbackSupported = ['vless', 'trojan'].includes(protoNow)
    && securityNow === 'tls' && tierNow === 'cdn' && !fallbackBlocked
  const landingPicker: LandingPicker = {
    status: landing, error: landingError, blocked: fallbackBlocked,
    supported: fallbackSupported,
  }

  // 切到带 ML-KEM 的预置档：回源与内核硬互斥，自动取消并清掉 fallback_dest。
  // 说明文字由 `landingPicker.blocked` 在原字段旁显示（不静默生效）。
  useEffect(() => {
    if (!fallbackBlocked) return
    setValues((prev) => (prev.fallback_dest ? { ...prev, fallback_dest: '' } : prev))
  }, [fallbackBlocked])

  const setValue = (name: string, value: string) => {
    setValues((prev) => ({ ...prev, [name]: value }))
    setIssues((prev) => prev.filter((i) => i.field !== name))
    setServerError('')
  }

  const pickPreset = (p: NodeSchemaPreset) => {
    setValues((prev) => applyPreset(schema, prev, p))
    setActivePreset(p.id)
    setIssues([])
    setServerError('')
  }

  const certPicker: CertPicker = {
    certs: certList, certError, picked: pickedCertPath, onPick: pickCert,
  }

  const submit = async () => {
    if (!schema.supported || busy) return
    const found = localValidate(schema, values)
    if (found.length) {
      setIssues(found)
      push('err', found[0].message)
      return
    }
    const wantArgo = attachArgo && argoUsable && argoEligibility?.eligible === true
    if (wantArgo && !argoHost.trim()) {
      setServerError('勾了「创建后挂到 Argo 隧道」，就要填隧道域名（例如 tunnel.example.com）。'
        + '不想挂就把勾去掉，节点照常建。')
      return
    }
    setBusy(true)
    setServerError('')
    setResult(null)
    setShareOpen(false)
    try {
      const params = toParams(schema, values)
      const body: Record<string, unknown> = { project, proto, params }
      if (wantArgo) {
        body.attach_argo = {
          tunnel: argoTunnelName.trim() || 'default',
          host: argoHost.trim(),
        }
      }
      const res = await api.post<NodeCreateResult>('/api/nodes/create', body)
      setResult(res)
      const argoNote = res.argo
        ? (res.argo.ok ? ` · 已挂到 ${res.argo.host || 'Argo 隧道'}` : ' · 但没挂上 Argo')
        : ''
      push('ok', `已创建 ${res.node || '节点'}${res.port ? ` · 端口 ${res.port}` : ''}${argoNote}`)
      onCreated?.(res)
      // 建完立刻清点一次：否则面板上的「节点 N」还是旧数字，用户会以为没建成
      // （用户视角走查 P1：kctl 已 9 条、页面仍显示 8 条）。
      // 清点**完成后**再广播一次：「① 装内核」卡的「N 节点」读的是 DB 快照，
      // 不广播的话它还是建之前的数字（复验 §6.2，P3）。
      // 放后台做（不 await 在按钮上）：清点要探四个内核，可能几秒；创建结果
      // 已经出来了，不该让「创建」按钮一直灰着。先 await 扫描再广播，顺序仍然对。
      void (async () => {
        try {
          if (hostId === 'local') {
            await api.post('/api/hosts/local/scan')
          } else {
            await api.post(`/api/hosts/${encodeURIComponent(hostId)}/scan`)
          }
        } catch { /* 清点失败不影响创建结果 */ }
        notifyNodesChanged()
      })()
    } catch (e) {
      if (e instanceof ApiError) {
        const detail = (e.detail ?? {}) as { errors?: FieldIssue[] }
        if (Array.isArray(detail.errors)) setIssues(detail.errors)
        setServerError(e.message)
      } else {
        setServerError(e instanceof Error ? e.message : String(e))
      }
    } finally {
      setBusy(false)
    }
  }

  if (!schema.supported) {
    return (
      <div className="flex items-start gap-1.5 rounded-lg border border-line px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
        <span>
          内核 schema 未提供，暂不可建：{schema.reason || '内核没有给出这个协议的字段表。'}
        </span>
      </div>
    )
  }

  // 预设区与自定义表单**并排**（宽屏）；窄屏自动叠成上下，不藏功能
  const presetColumn = presets.length > 0 ? (
    <div className="space-y-1.5">
      <div className="text-[11.5px] font-medium text-muted">
        预置档（点一下只预填，不会直接提交）
      </div>
      <div className="flex flex-wrap gap-1.5 lg:flex-col lg:items-stretch">
        {presets.map((p) => {
          const note = (p.note || '').trim()
          const active = activePreset === p.id
          return (
            <button key={p.id} type="button" title={note}
              data-preset-id={p.id} data-preset-active={active ? '1' : '0'}
              onClick={() => pickPreset(p)}
              className={clsx(
                'btn-sm h-auto flex-col items-start gap-0.5 py-1.5 text-left whitespace-normal',
                'lg:w-full lg:justify-start',
                active ? 'btn-primary' : 'btn-outline')}>
              <span className="text-[11.5px] leading-snug">{p.label || p.id}</span>
              {/* note = 内核写的"什么时候选它"：必须**看得见**，不能只藏在 title 里；
                  note 为空时不留空行（不占位） */}
              {note && (
                <span className={clsx('text-[10.5px] leading-snug',
                  active ? 'text-white/80' : 'text-faint')}>
                  {note}
                </span>
              )}
            </button>
          )
        })}
      </div>
    </div>
  ) : null

  const formColumn = (
    <div className="space-y-3">
      {certNote && (
        <div className={clsx('flex items-start gap-1.5 rounded-lg border border-line px-3 py-2 '
          + 'text-[11.5px] leading-relaxed', certNoteBad ? 'tone-danger' : 'text-muted')}>
          {certNoteBad
            ? <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
            : <CheckCircle2 size={12} className="mt-0.5 shrink-0 text-ok" />}
          <span>{certNote}</span>
        </div>
      )}
      {presets.length === 0 && (
        <div className="rounded-lg border border-line px-3 py-2 text-[11px] leading-relaxed text-muted"
          data-preset-none>
          内核的字段表没有提供预置档（0 个）：这里不伪造预置按钮，
          默认值仍按字段表填写、留空由内核补。协议/预置体验以内核自报为准。
        </div>
      )}
      {normal.map((g) => (
        <div key={g.group} className="rounded-lg border border-line">
          <div className="border-b border-line px-3 py-1.5 text-[11.5px] font-medium text-muted">
            {g.label}
          </div>
          <div className="grid gap-3 p-3 sm:grid-cols-2">
            {g.fields.map((f) => (
              <Row key={f.name} field={f} values={values} error={byField[f.name]}
                onChange={(v) => setValue(f.name, v)} cert={certPicker}
                landing={landingPicker} derived={derivedText} />
            ))}
          </div>
        </div>
      ))}

      {advanced && advanced.fields.length > 0 && (
        <details className="rounded-lg border border-line">
          <summary className="cursor-pointer px-3 py-1.5 text-[11.5px] font-medium text-muted">
            高级（{advanced.fields.length} 项，留空就走内核默认）
          </summary>
          <div className="grid gap-3 border-t border-line p-3 sm:grid-cols-2">
            {advanced.fields.map((f) => (
              <Row key={f.name} field={f} values={values} error={byField[f.name]}
                onChange={(v) => setValue(f.name, v)} cert={certPicker}
                landing={landingPicker} derived={derivedText} />
            ))}
          </div>
        </details>
      )}

      {/* 可选：建完顺手挂 Argo。**只有后端判定当前组合合格才显示勾选**；
          不合格时隐藏勾选并写明原因；Argo 没装/没声明能力时才显示原来的原因。 */}
      <div className="rounded-lg border border-line px-3 py-2" data-argo-option>
        {argoEligibility === null ? (
          <div className="text-[11.5px] leading-relaxed text-muted">
            {argoEligibilityLoading
              ? '正在判断这个组合能不能挂到 Argo…'
              : '正在等待 Argo 资格判断…'}
          </div>
        ) : !argoEligible ? (
          <div className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted"
            data-argo-ineligible>
            <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
            <span>
              当前组合不能挂到 Argo：{argoEligibilityReason || '后端没有给出原因'}
              {!argoUsable && argoWhy && (
                <span className="mt-0.5 block text-[10.5px] text-faint">
                  本机 Argo：{argoWhy}
                </span>
              )}
            </span>
          </div>
        ) : (
          <>
            <label className={clsx('flex items-start gap-2 text-[12px]',
              argoUsable ? 'cursor-pointer' : 'cursor-not-allowed')}>
              <input type="checkbox" className="mt-0.5" checked={attachArgo && argoUsable && argoEligible}
                disabled={!argoUsable}
                onChange={(e) => {
                  setAttachArgo(e.target.checked)
                  setServerError('')
                }} />
              <span className={clsx(argoUsable ? 'text-ink' : 'text-muted')}>
                创建后挂到 Argo 隧道（可选）
                <span className="mt-0.5 block text-[10.5px] leading-relaxed text-faint">
                  勾上就多挂一个公网入口；不勾就只建节点。
                  这里只显示当前内核/协议/档位确实能过 CDN 的情况
                  （Reality、裸 TCP、UDP 这类直连形态不显示这个选项）。
                </span>
              </span>
            </label>
            {!argoUsable && argoWhy && (
              <div className="mt-1 pl-6 text-[10.5px] leading-relaxed text-faint">{argoWhy}</div>
            )}
            {argoUsable && !tunnel_?.running && (
              <div className="mt-1 pl-6 text-[10.5px] leading-relaxed text-faint">
                隧道现在没在运行：挂载时如果 Argo 拿不到域名，回执里会写清原因，节点本身不受影响。
              </div>
            )}
            {attachArgo && argoUsable && argoEligible && (
              <div className="mt-2 grid gap-2 pl-6 sm:grid-cols-2">
                <Field label="隧道名" hint="默认 default；有多条隧道时填对应的名字">
                  <input className="input" value={argoTunnelName} placeholder="default"
                    onChange={(e) => setArgoTunnelName(e.target.value)} />
                </Field>
                <Field label="域名" hint="隧道对外域名，例如 tunnel.example.com">
                  <input className="input" value={argoHost} placeholder="tunnel.example.com"
                    onChange={(e) => setArgoHost(e.target.value)} />
                </Field>
              </div>
            )}
          </>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button className="btn-primary btn-sm" onClick={() => void submit()} disabled={busy}>
          {busy ? <Spinner /> : <Play size={13} />}
          {busy ? ' 创建中…' : ' 创建这个节点'}
        </button>
        <span className="text-[10.5px] leading-relaxed text-faint">
          没填的项由内核用自己的默认值补；建完要不要重载服务，以内核回执为准。
        </span>
      </div>

      {serverError && (
        <div className="flex items-start gap-1.5 rounded-lg border border-line tone-danger px-3 py-2 text-[11.5px] leading-relaxed">
          <XCircle size={12} className="mt-0.5 shrink-0" />
          <span>{serverError}</span>
        </div>
      )}

      {result && (
        <div className="rounded-lg border border-line bg-ok-soft/20 px-3 py-2 text-[11.5px] leading-relaxed">
          <div className="flex flex-wrap items-center gap-2">
            <CheckCircle2 size={13} className="text-ok" />
            <b className="text-ink">{result.node || '已创建'}</b>
            {result.port ? <span className="text-muted">端口 {result.port}</span> : null}
            {result.protocol
              ? <span className="font-mono text-[10.5px] text-muted">{result.protocol}</span>
              : null}
            {result.transport ? <span className="text-muted">传输 {result.transport}</span> : null}
            {result.service
              ? <span className="text-muted">服务 {result.service}</span> : null}
          </div>
          {(result.used_defaults ?? []).length > 0 && (
            <div className="mt-1 text-muted">
              这些是内核替你决定的：{(result.used_defaults ?? []).join('、')}
              {' '}（想固定就填上再建，或直接用预置档）
            </div>
          )}
          {result.argo && (
            result.argo.ok ? (
              <div className="mt-1 flex items-start gap-1.5 text-muted">
                <CheckCircle2 size={12} className="mt-0.5 shrink-0 text-ok" />
                <span>已挂到 Argo 隧道：<b className="text-ink">{result.argo.host || '（当前域名）'}</b></span>
              </div>
            ) : (
              <div className="mt-1 flex items-start gap-1.5 text-muted">
                <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
                <span>节点已创建，但没挂到 Argo：{result.argo.reason || 'Argo 没有给出原因'}</span>
              </div>
            )
          )}
          <div className="mt-2 space-y-2">
            <NodeClientConfig config={result.client} />
            {result.node && (
              <button type="button" className="btn-outline btn-sm"
                data-node-share-cta
                onClick={() => setShareOpen(true)}>
                分享这个节点
              </button>
            )}
          </div>
        </div>
      )}

      {result?.node && (
        <NodeShareDialog open={shareOpen} onClose={() => setShareOpen(false)}
          project={project} node={result.node} label={result.node} />
      )}
    </div>
  )

  return (
    <div className={clsx('grid gap-3',
      presets.length > 0 && 'lg:grid-cols-[minmax(0,210px)_minmax(0,1fr)]')}>
      {presetColumn}
      {formColumn}
    </div>
  )
}

/** 一个字段 → 一个控件（类型决定画什么；`derived` 只读）。
 *
 *  ⚠ hook 顺序红线：本函数下面有多个早退（`return <X/>`）。**所有 hook 一律写在
 *  这里、早退之前、无条件调用**；早退之后再调 hook 会让渲染次数一变就抛 React #310
 *  （曾导致生产白屏）。新增 `useState` / `useEffect` 只能加在这一段。
 */
function Row({ field, values, error, onChange, cert, landing, derived }: {
  field: NodeSchemaField
  values: FormValues
  error?: string
  onChange: (value: string) => void
  /** 证书选择器（只有证书/私钥语义的 path 字段会用到） */
  cert?: CertPicker
  /** 「用伪装页」按钮（只有 `fallback_dest` 会用到） */
  landing?: LandingPicker
  /** 派生只读字段的显示值（按当前预置档算好，见 `derivedDisplay()`） */
  derived?: Record<string, string>
}) {
  // `json` 字段的失焦错误（就地显示）。hook 必须在任何早退之前无条件调用。
  const [jsonError, setJsonError] = useState('')
  useEffect(() => { setJsonError('') }, [field?.name])
  // 防御：字段表形状异常 / 上游传了空项时不要把整页打成 ErrorBoundary。
  // （sing-box 曾因 `field.default` 读空项触发过白屏；缺的是哪一项要让调用方补，
  //  这里先保证不崩，别的字段照常渲染。）
  if (!field) return null

  const value = values[field.name] ?? ''
  const label = fieldLabel(field)
  const required = isRequired(field, values)
  const help = (field.help || '').trim()
  const hint = help || undefined

  // ---- 证书/私钥路径 → 证书选择器（R4-B）；选中后由表单把 cert/key/domain 一起填
  const certRole = certFieldRole(field)
  if (certRole) {
    const list = cert?.certs ?? []
    const why = (cert?.certError || '').trim()
    return (
      <div className="min-w-0 sm:col-span-2" data-cert-field={field.name}>
        <Field label={label} required={required}
          hint={help || '从本机已扫描到的证书里挑一张：路径与域名一起填好；也可以直接在下面手输路径。'}>
          {!why && (
            <select className="input" value={cert?.picked ?? ''}
              data-cert-select={field.name}
              onChange={(e) => cert?.onPick(e.target.value)}>
              <option value="">— 手动输入路径（不选证书）—</option>
              {list.map((c, i) => (
                <option key={`${c.cert_path}-${i}`} value={c.cert_path}>
                  {certOptionLabel(c)}
                </option>
              ))}
            </select>
          )}
          <input className={clsx('input font-mono text-[11.5px]', !why && 'mt-1.5')}
            type={field.secret ? 'password' : 'text'}
            autoComplete={field.secret ? 'new-password' : undefined}
            value={value} placeholder={field.secret ? '已选/手输的路径（按内核要求不回显）'
              : '/path/to/cert.pem'}
            data-cert-path={field.name}
            onChange={(e) => onChange(e.target.value)} />
        </Field>
        {why ? (
          <div className="mt-1 text-[11px] leading-relaxed text-faint"
            data-cert-degraded={field.name}>
            读不到证书清单（{why}）：这里只能手输路径。
          </div>
        ) : list.length === 0 ? (
          <div className="mt-1 text-[11px] leading-relaxed text-faint">
            这台主机还没扫描到证书：可以直接手输路径，或先到「主机」页跑一次清点。
          </div>
        ) : (
          <div className="mt-1 text-[11px] leading-relaxed text-faint">
            下拉里是这台主机上扫到的 {list.length} 张证书（只给路径与域名，PCC 不读证书内容）。
          </div>
        )}
        {field.secret && (
          <div className="mt-1 text-[11px] leading-relaxed text-faint"
            data-cert-secret={field.name}>
            字段表把这一项标成 secret：路径仍会随表单提交，但页面上不回显明文
            （选了哪张证书看上面下拉里的域名与尾段）。
          </div>
        )}
        {error && <ErrLine text={error} />}
      </div>
    )
  }

  if (field.derived) {
    // 按**当前选中的预置档**显示（`derived` 由表单算好）；拿不到才退回字段 default
    const shown = derived?.[field.name] ?? toText(field.default)
    return (
      <div>
        <div className="mb-1.5 flex items-center gap-1 text-[11.5px] font-medium text-muted">
          {label}
          {hint && <Help what={hint} />}
        </div>
        <div className="rounded-lg border border-line bg-elevated/40 px-3 py-2 font-mono text-[12px] text-muted">
          {shown || '由预置决定'}
          <span className="ml-2 text-[10px] text-faint">只读</span>
        </div>
      </div>
    )
  }

  const secret = !!field.secret || field.type === 'secret'
  if (secret) {
    return (
      <div className="min-w-0">
        <Field label={label} required={required}
          hint={help || '留空 = 由内核自动生成；PCC 不回显、也不写进日志。'}>
          <input className="input" type="password" autoComplete="new-password"
            value={value} placeholder="留空自动生成"
            onChange={(e) => onChange(e.target.value)} />
        </Field>
        {error && <ErrLine text={error} />}
      </div>
    )
  }

  if (field.type === 'bool') {
    return (
      <div>
        <div className="mb-1.5 flex items-center gap-1 text-[11.5px] font-medium text-muted">
          {label}
          {hint && <Help what={hint} />}
        </div>
        <label className="flex cursor-pointer items-center gap-2 text-[12.5px]">
          <input type="checkbox" checked={value === 'true'}
            onChange={(e) => onChange(e.target.checked ? 'true' : 'false')} />
          <span>开启</span>
        </label>
        {error && <ErrLine text={error} />}
      </div>
    )
  }

  if (field.type === 'enum') {
    const options = (field.values ?? []).map((v) => String(v))
    // 显示用标签（内核给的 `value_labels`，例如接入方式的 0.0.0.0 / 127.0.0.1）：
    // `<option value>` 仍是原值，标签只影响看得见的文字（见 enumOptionLabel）。
    const extra = value && !options.includes(value) ? [value] : []
    return (
      <div className="min-w-0">
        <Field label={label} required={required} hint={hint}>
          <select className="input" value={value}
            onChange={(e) => onChange(e.target.value)}>
            <option value="">（用内核默认）</option>
            {[...options, ...extra].map((v) => (
              <option key={v} value={v}>{enumOptionLabel(field, v)}</option>
            ))}
          </select>
        </Field>
        {error && <ErrLine text={error} />}
      </div>
    )
  }

  // `json`（xray `fallbacks` 那类）：等宽 textarea，失焦校验 + 提交前校验（localValidate）。
  // 值原样存字符串；真正 JSON.parse 在 `coerce()`（提交时）做，失败回原串让后端再拦。
  if (field.type === 'json') {
    return (
      <div className="min-w-0 sm:col-span-2">
        <Field label={label} required={required}
          hint={help || '填一段 JSON（对象或数组）；不确定就先留空，走内核默认。'}>
          <textarea
            className="input w-full resize-y font-mono text-[11.5px] leading-relaxed"
            rows={5}
            spellCheck={false}
            value={value}
            placeholder={field.default === null || field.default === undefined
              ? '留空 = 内核自动（JSON，例如 [{"dest": 80}]）'
              : `默认 ${toText(field.default)}`}
            onChange={(e) => { setJsonError(''); onChange(e.target.value) }}
            onBlur={(e) => setJsonError(jsonFieldIssue(field, e.target.value))} />
        </Field>
        {error
          ? <ErrLine text={error} />
          : jsonError ? <ErrLine text={jsonError} /> : null}
      </div>
    )
  }

  // ---- 回落目标 + 「用伪装页」按钮（R6-A）
  //   `fallback_dest` 是 xray 的单条回落目标（type=text，只收本机端口）。这里加一个
  //   **快捷按钮**：点一下填成伪装页实际监听的纯端口（内核认 `18080` = `127.0.0.1:18080`）。
  //   手填完全照旧（值就是普通表单值，提交走同一条路）；按钮填的是**覆盖**，
  //   填完值就在输入框里，看得见也改得动 —— 不自动提交、不偷偷合并。
  if (field.name === 'fallback_dest') {
    const fill = landingFallbackDest(landing?.status, landing?.error)
    const why = (landing?.blocked || '').trim() || fill.blocked
    const canFill = !why
    const supported = landing?.supported !== false
    const checked = canFill && !!fill.value && value.trim() === fill.value
    return (
      <div className="min-w-0" data-fallback-dest={field.name}>
        <div className="mb-1.5 flex items-center gap-1 text-[11.5px] font-medium text-muted">
          {label}
          {required && <span className="text-danger">*</span>}
          {hint && <Help what={hint} />}
        </div>
        {supported && (
          <label className="mb-1.5 flex cursor-pointer items-start gap-2 text-[12px] leading-relaxed">
            <input type="checkbox" className="mt-0.5" checked={checked}
              data-landing-checkbox={field.name}
              disabled={!canFill}
              title={why || '回源到本机伪装页（把 fallback_dest 填成伪装页实际端口）'}
              onChange={(e) => { if (canFill) onChange(e.target.checked ? fill.value : '') }} />
            <span>
              回源到本机伪装页
              {canFill && (
                <span className="ml-1 font-mono text-[11px] text-muted">
                  → 127.0.0.1:{fill.value}
                </span>
              )}
            </span>
          </label>
        )}
        <div className="flex items-center gap-1.5">
          <input className="input min-w-0 flex-1" value={value}
            placeholder="留空 = 不回落（也可手填端口或 127.0.0.1:端口）"
            data-landing-input={field.name}
            onChange={(e) => onChange(e.target.value)} />
        </div>
        <div className="mt-1 text-[11px] leading-relaxed text-faint"
          data-landing-note={field.name}>
          {why || fill.note}
        </div>
        {!supported && !(landing?.blocked || '').trim() && (
          <div className="mt-1 text-[11px] leading-relaxed text-faint">
            只有 VLESS / Trojan + TLS + 接入方式 CDN 时才支持回源到本机伪装页；
            需要多路回落仍然在「高级 → 回落数组」里手填 JSON。
          </div>
        )}
        {error && <ErrLine text={error} />}
      </div>
    )
  }

  const rangedPort = isRangePort(field)
  const numeric = (field.type === 'port' && !rangedPort) || field.type === 'int'
  const placeholder = rangedPort
    ? '30500 或 30500-30510'
    : numeric
      ? '留空 = 内核自动挑'
      : (field.default === null || field.default === undefined
        ? '留空 = 内核自动' : `默认 ${toText(field.default)}`)
  return (
    <div className="min-w-0">
      <Field label={label} required={required}
        hint={rangedPort
          ? (help ? `${help}（单个端口，或 30500-30510 这样的区间）`
            : '单个端口，或 30500-30510 这样的区间（跨度不超过 200）')
          : hint}>
        <input className="input" value={value}
          inputMode={numeric ? 'numeric' : undefined}
          placeholder={placeholder}
          onChange={(e) => onChange(
            numeric ? e.target.value.replace(/[^\d]/g, '') : e.target.value)} />
      </Field>
      {error && <ErrLine text={error} />}
    </div>
  )
}

function ErrLine({ text }: { text: string }) {
  return <div className="mt-1 text-[11px] leading-relaxed text-danger">{text}</div>
}

export default NodeSchemaForm
