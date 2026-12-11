import React, { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { AlertTriangle, CheckCircle2, Play, XCircle } from 'lucide-react'
import { api, ApiError } from '../lib/api'
import { notifyNodesChanged } from '../lib/nodesChanged'
import { Field, Help, Spinner, useToast } from './ui'
import {
  applyPreset, fieldLabel, isRangePort, isRequired, issuesByField, jsonFieldIssue,
  localValidate, presetsOf, toParams, toText, initialValues, visibleGroups,
  type FieldIssue, type FormValues, type NodeSchemaDoc, type NodeSchemaField,
  type NodeSchemaPreset,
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
 *  另外有一个**可选**开关：「创建后挂到 Argo 隧道」。默认关，勾了才带
 *  `attach_argo`；Argo 没装时开关是灰的（只说明原因，不报错、不换页面）。
 *  资格由后端硬判（Reality / 裸 TCP / UDP / ENC 挂不上 CDN），前端不复制白名单。
 */

/** 后端 `data.argo` 的形状：挂上了 `{ok:true, host}`；没挂上一定带 `reason`。 */
export interface ArgoAttachResult {
  ok: boolean
  host: string
  reason?: string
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
}

export function NodeSchemaForm({ project, proto, schema, onCreated }: {
  project: string
  proto: string
  schema: NodeSchemaDoc
  onCreated?: (res: NodeCreateResult) => void
}) {
  const { push } = useToast()
  const [values, setValues] = useState<FormValues>(() => initialValues(schema))
  const [activePreset, setActivePreset] = useState('')
  const [issues, setIssues] = useState<FieldIssue[]>([])
  const [serverError, setServerError] = useState('')
  const [result, setResult] = useState<NodeCreateResult | null>(null)
  const [busy, setBusy] = useState(false)
  // ---- 可选的「创建后挂到 Argo 隧道」（默认关；一键全协议那条路不带它）
  const [tunnel_, setTunnel] = useState<TunnelLite | null>(null)
  const [attachArgo, setAttachArgo] = useState(false)
  const [argoTunnelName, setArgoTunnelName] = useState('default')
  const [argoHost, setArgoHost] = useState('')

  // 换内核 / 换协议：整表按新 schema 重铺，**不保留**上一份的值（避免"看起来填了"）
  useEffect(() => {
    setValues(initialValues(schema))
    setActivePreset('')
    setIssues([])
    setServerError('')
    setResult(null)
  }, [schema])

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

  const groups = useMemo(() => visibleGroups(schema, values), [schema, values])
  const presets = presetsOf(schema)
  const advanced = groups.find((g) => g.group === 'advanced') ?? null
  const normal = groups.filter((g) => g.group !== 'advanced')
  const byField = useMemo(() => issuesByField(issues), [issues])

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

  const submit = async () => {
    if (!schema.supported || busy) return
    const found = localValidate(schema, values)
    if (found.length) {
      setIssues(found)
      push('err', found[0].message)
      return
    }
    const wantArgo = attachArgo && argoUsable
    if (wantArgo && !argoHost.trim()) {
      setServerError('勾了「创建后挂到 Argo 隧道」，就要填隧道域名（例如 tunnel.example.com）。'
        + '不想挂就把勾去掉，节点照常建。')
      return
    }
    setBusy(true)
    setServerError('')
    setResult(null)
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
          await api.post('/api/hosts/local/scan')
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
        <span>{schema.reason || '内核没有给出这个协议的字段表，所以这里不能自定义。'}</span>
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
        {presets.map((p) => (
          <button key={p.id} type="button" title={p.note || ''}
            onClick={() => pickPreset(p)}
            className={clsx('btn-sm lg:w-full lg:justify-start',
              activePreset === p.id ? 'btn-primary' : 'btn-outline')}>
            {p.label || p.id}
          </button>
        ))}
      </div>
    </div>
  ) : null

  const formColumn = (
    <div className="space-y-3">
      {normal.map((g) => (
        <div key={g.group} className="rounded-lg border border-line">
          <div className="border-b border-line px-3 py-1.5 text-[11.5px] font-medium text-muted">
            {g.label}
          </div>
          <div className="grid gap-3 p-3 sm:grid-cols-2">
            {g.fields.map((f) => (
              <Row key={f.name} field={f} values={values} error={byField[f.name]}
                onChange={(v) => setValue(f.name, v)} />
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
                onChange={(v) => setValue(f.name, v)} />
            ))}
          </div>
        </details>
      )}

      {/* 可选：建完顺手挂 Argo。默认关；Argo 没装时灰掉并写清原因（不报错） */}
      <div className="rounded-lg border border-line px-3 py-2">
        <label className={clsx('flex items-start gap-2 text-[12px]',
          argoUsable ? 'cursor-pointer' : 'cursor-not-allowed')}>
          <input type="checkbox" className="mt-0.5" checked={attachArgo && argoUsable}
            disabled={!argoUsable}
            onChange={(e) => {
              setAttachArgo(e.target.checked)
              setServerError('')
            }} />
          <span className={clsx(argoUsable ? 'text-ink' : 'text-muted')}>
            创建后挂到 Argo 隧道（可选）
            <span className="mt-0.5 block text-[10.5px] leading-relaxed text-faint">
              勾上就多挂一个公网入口；不勾就只建节点。
              能挂的是 Xray 的 ws / xhttp / httpupgrade、Mihomo 与 Sing-box 的 ws
              （Reality、裸 TCP、Hysteria2 这类直连形态走不了 CDN）。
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
        {attachArgo && argoUsable && (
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
        </div>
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
function Row({ field, values, error, onChange }: {
  field: NodeSchemaField
  values: FormValues
  error?: string
  onChange: (value: string) => void
}) {
  // `json` 字段的失焦错误（就地显示）。hook 必须在任何早退之前无条件调用。
  const [jsonError, setJsonError] = useState('')
  useEffect(() => { setJsonError('') }, [field.name])

  const value = values[field.name] ?? ''
  const label = fieldLabel(field)
  const required = isRequired(field, values)
  const help = (field.help || '').trim()
  const hint = help || undefined

  if (field.derived) {
    const shown = toText(field.default)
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
    const labels = field.value_labels ?? {}
    const extra = value && !options.includes(value) ? [value] : []
    return (
      <div className="min-w-0">
        <Field label={label} required={required} hint={hint}>
          <select className="input" value={value}
            onChange={(e) => onChange(e.target.value)}>
            <option value="">（用内核默认）</option>
            {[...options, ...extra].map((v) => (
              <option key={v} value={v}>{labels[v] ?? v}</option>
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
