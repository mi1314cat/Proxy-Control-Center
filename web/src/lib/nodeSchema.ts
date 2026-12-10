/** 自定义建节点：内核字段表的**纯逻辑**（没有 React、没有网络）。
 *
 *  真源约定（`handoff/design-2026-12-09/NODE-SCHEMA-CONTRACT.md`）：
 *    * 字段 / 枚举 / 默认值 / 联动条件全部来自内核的 `server node schema`，
 *      PCC **不编字段、不给默认值、不抄枚举**；本文件只做"按内核说的画"。
 *    * `default: null` 表示"内核自动"（端口/UUID/密钥那类）：UI 显示占位符，
 *      **不提交**；`secret` 字段连默认值都不预填（只允许留空自动生成）。
 *    * `show_if` / `required_if` 是内核写的 `{字段: [取值…]}`，全部 AND，
 *      只引用同表字段；PCC 只求值，不推断。
 *    * 这里算出来的请求体是"用户真的填了的"，不是"PCC 的默认值"：没填的
 *      一律留给内核补，回执里的 `used_defaults` 会告诉用户哪些是自动的。
 *
 *  口径与后端 `server/pcc/node_schema.py` 的 `validate()` 一一对应；后端仍会
 *  再拦一次（API 可以被直接调用，不能只靠前端）。
 */

/** 内核契约里的 `type` 封闭集（出现别的值按 text 画）。 */
export type NodeFieldType =
  | 'text' | 'int' | 'enum' | 'bool' | 'port' | 'domain' | 'path' | 'secret' | 'duration'

/** 一个字段（形状 = 内核 `fields[]` 的一项，原样保留未知键）。 */
export interface NodeSchemaField {
  name: string
  label?: string
  type?: NodeFieldType
  /** 内核的默认值；`null` = 内核自动（不提交） */
  default?: unknown
  required?: boolean
  required_if?: Record<string, string[]>
  /** 选了什么才显示：`{transport: ['ws','http']}`，全部 AND */
  show_if?: Record<string, string[]>
  /** 可读不可写：由预置/安全档派生（提交时忽略） */
  derived?: boolean
  /** 默认折叠进「高级」 */
  advanced?: boolean
  /** 不得回显、不得写日志 */
  secret?: boolean
  /** 仅 enum：白名单，必须由内核给 */
  values?: string[]
  group?: string
  help?: string
  /** enum 的可读标签（内核给的 `{值: 标签}`，例如预置档的 ①…） */
  value_labels?: Record<string, string>
}

/** 预置档：点一下 = 把 params 预填进表单，**不直接提交**。 */
export interface NodeSchemaPreset {
  id: string
  label?: string
  params?: Record<string, unknown>
  tier?: string
  note?: string
  /** 选中这一档后内核还要求一并给出的字段（内核声明，PCC 只展示） */
  requires?: string[]
  recommended?: boolean
}

/** `GET /api/node-schema` 的返回（= 后端 node_schema.get()）。 */
export interface NodeSchemaDoc {
  supported: boolean
  project: string
  proto: string
  kernel?: string
  protocol_label?: string
  fields?: NodeSchemaField[]
  presets?: NodeSchemaPreset[]
  /** 内核对这个内核支持的全部协议 id（`fields[]` 里也可能有一份） */
  protocols?: string[]
  reason?: string
  code?: string
  meta?: Record<string, unknown>
}

/** 表单值：一律存字符串（bool 存 'true' / 'false'，空串 = 没填）。 */
export type FormValues = Record<string, string>

/** 字段级错误：`field` 用来把错误标回具体控件。 */
export interface FieldIssue {
  field: string
  message: string
}

/** 分组渲染顺序（固定枚举；内核没给 group 的按 basic）。 */
export const GROUP_ORDER = [
  'preset', 'basic', 'transport', 'security', 'auth', 'cert', 'share', 'advanced',
] as const

/** 分组标题（用户看的名字，不是内核键）。 */
export const GROUP_LABEL: Record<string, string> = {
  preset: '预置档',
  basic: '基础',
  transport: '传输',
  security: '安全 / 证书',
  auth: '认证',
  cert: '证书文件',
  share: '分享',
  advanced: '高级',
}

/** 协议是**命令级参数**（`--proto`），不是表单字段：有的内核（xray）会把它也
 *  列进 `fields[]`（`required:true`），照画就会出现"外面选一次、里面再填一次"。
 *  这里统一把它从表单字段里摘掉。 */
export const COMMAND_FIELD = 'proto'

export function fieldsOf(doc: NodeSchemaDoc | null | undefined): NodeSchemaField[] {
  const list = doc?.fields
  if (!Array.isArray(list)) return []
  return list.filter((f) => f && typeof f.name === 'string' && f.name
    && f.name !== COMMAND_FIELD)
}

/** 内核对这个内核支持的协议 id（优先取 `proto` 字段的 values，再看顶层 protocols）。 */
export function protocolsOf(doc: NodeSchemaDoc | null | undefined): string[] {
  const list = doc?.fields
  const protoField = Array.isArray(list)
    ? list.find((f) => f && f.name === COMMAND_FIELD) : undefined
  const fromField = (protoField?.values ?? []).map((v) => String(v))
  if (fromField.length) return fromField
  return (doc?.protocols ?? []).map((v) => String(v))
}

export function presetsOf(doc: NodeSchemaDoc | null | undefined): NodeSchemaPreset[] {
  const list = doc?.presets
  return Array.isArray(list) ? list.filter((p) => p && typeof p.id === 'string') : []
}

export function fieldLabel(f: NodeSchemaField): string {
  const label = (f.label || '').trim()
  return label && label !== f.name ? label : f.name
}

/** 值 → 表单里的文本（bool → 'true' / 'false'；其余 String()）。 */
export function toText(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  return String(value)
}

export function isEmptyValue(value: string | undefined | null): boolean {
  return value === undefined || value === null || String(value).trim() === ''
}

/** 条件求值：`{字段: [取值…]}` 全部 AND；空条件 = 满足。
 *
 *  ⚠ 这一条"空条件 = 满足"是给 `show_if` 用的（没写 show_if 就永远显示），
 *  **不能**拿它直接判必填：`isRequired` 以前复用它，导致 `matches(values, undefined)`
 *  返回 true，于是所有没写 `required_if` 的字段都被当成必填（用户视角走查 P0：
 *  「一键部署 → 自定义」只填端口就红「缺少必填项：节点名（tag）」，
 *  而内核 schema 里那两项 `required:false`、页面也写着"留空=内核默认"）。
 */
function matches(values: FormValues, cond?: Record<string, string[]>): boolean {
  if (!cond || typeof cond !== 'object') return true
  const keys = Object.keys(cond)
  if (!keys.length) return true
  return keys.every((key) => {
    const allowed = Array.isArray(cond[key]) ? cond[key].map((v) => String(v)) : []
    if (!allowed.length) return false
    const raw = (values[key] ?? '').trim()
    if (!raw) return false
    if (allowed.includes(raw)) return true
    // 内核可能把布尔写成 true/false、on/off；两种写法都认（PCC 不猜第三种）
    if (raw === 'true' && allowed.includes('on')) return true
    if (raw === 'false' && allowed.includes('off')) return true
    return false
  })
}

/** `required_if` 是否**真的给了条件**（给 null / {} / 全是空数组都不算）。 */
function hasRequiredIf(f: NodeSchemaField): boolean {
  const cond = f.required_if
  if (!cond || typeof cond !== 'object') return false
  const keys = Object.keys(cond)
  if (!keys.length) return false
  // `{x: []}` 是"永远不会命中"的条件，等于没写
  return keys.some((k) => Array.isArray(cond[k]) && cond[k].length > 0)
}

/** 这一项现在显不显示。派生字段也照样隐藏（它只是说明，不是输入）。 */
export function isVisible(f: NodeSchemaField, values: FormValues): boolean {
  return matches(values, f.show_if)
}

/** 这一项现在是不是必填：**只有**两种来源，别的一律不必填。
 *
 *    1. 内核显式写了 `required: true`；
 *    2. 内核写了 `required_if` 且当前值命中这个条件。
 *
 *  没有 `required_if` 的字段**永远**不必填 —— 空着就是"交给内核默认值"
 *  （契约：`default: null` = 内核自动）。这里以前复用 `matches()`，
 *  把"没有条件"当成"条件满足"，于是整张表全变必填。
 */
export function isRequired(f: NodeSchemaField, values: FormValues): boolean {
  if (!!f.required) return true
  if (!hasRequiredIf(f)) return false
  return matches(values, f.required_if)
}

/** 初始值：只填内核给的默认值；`null`（自动）与 secret 一律留空。 */
export function initialValues(doc: NodeSchemaDoc | null | undefined): FormValues {
  const out: FormValues = {}
  for (const f of fieldsOf(doc)) {
    if (f.derived || f.secret || f.type === 'secret') continue
    const d = f.default
    if (d === null || d === undefined || d === '') continue
    out[f.name] = toText(d)
  }
  return out
}

/** 预置档 → 表单值：只预填**内核字段表里存在**的键（不改默认、不提交）。 */
export function applyPreset(doc: NodeSchemaDoc | null | undefined,
  values: FormValues, preset: NodeSchemaPreset | null | undefined): FormValues {
  const out: FormValues = { ...values }
  if (!preset) return out
  // 内核的预置档自己就是一个 enum 字段：点一下就把它选上（真正决定组合的是它）
  if (fieldsOf(doc).some((f) => f.name === 'preset')) out.preset = preset.id
  if (!preset.params) return out
  const byName = new Map(fieldsOf(doc).map((f) => [f.name, f]))
  for (const [key, value] of Object.entries(preset.params)) {
    const f = byName.get(key)
    if (!f || f.derived) continue
    if (f.secret || f.type === 'secret') continue
    if (value === null || value === undefined) continue
    out[key] = toText(value)
  }
  return out
}

/** 某个字段归到哪一组（`advanced:true` 一律进「高级」折叠）。 */
export function groupOf(f: NodeSchemaField): string {
  if (f.advanced) return 'advanced'
  const g = (f.group || '').trim()
  return g || 'basic'
}

/** 可见字段按分组切好（顺序 = 内核 fields 数组顺序）。 */
export function visibleGroups(doc: NodeSchemaDoc | null | undefined,
  values: FormValues): { group: string; label: string; fields: NodeSchemaField[] }[] {
  const buckets = new Map<string, NodeSchemaField[]>()
  for (const f of fieldsOf(doc)) {
    if (!isVisible(f, values)) continue
    const g = groupOf(f)
    const list = buckets.get(g) ?? []
    list.push(f)
    buckets.set(g, list)
  }
  const rank = (g: string) => {
    const i = GROUP_ORDER.indexOf(g as typeof GROUP_ORDER[number])
    return i === -1 ? GROUP_ORDER.length : i
  }
  return Array.from(buckets.entries())
    .sort((a, b) => rank(a[0]) - rank(b[0]))
    .map(([group, fields]) => ({
      group, label: GROUP_LABEL[group] || group, fields,
    }))
}

/** 表单值 → 提交给后端的 params（只含显式填了值的、非派生、当前可见的字段）。 */
export function toParams(doc: NodeSchemaDoc | null | undefined,
  values: FormValues): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const f of fieldsOf(doc)) {
    if (f.derived) continue
    if (!isVisible(f, values)) continue
    const raw = values[f.name]
    // 空串 = 没填：交给内核默认值（secret 留空就是"由内核自动生成"）
    if (isEmptyValue(raw)) continue
    out[f.name] = coerce(f, String(raw))
  }
  return out
}

function coerce(f: NodeSchemaField, raw: string): unknown {
  const text = raw.trim()
  const t = f.type || 'text'
  if (t === 'bool') return text === 'true'
  if (t === 'int' || t === 'port') {
    const n = Number(text)
    return Number.isFinite(n) && text !== '' ? n : text
  }
  return text
}

/** 轻量域名校验（与后端同一套口径：只挡明显非法，合法性由内核判）。 */
const DOMAIN_RE = /^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/

/** 提交前的本地校验（必填 / 类型 / 枚举 / 端口范围）。
 *
 *  目的只有一个：不发那个**必然被内核 exit 2 拒绝**的请求，并把错误标回控件。
 *  内核仍然是唯一权威 —— 它拒了以后后端会把 `errors[].field` 原样带回。
 */
export function localValidate(doc: NodeSchemaDoc | null | undefined,
  values: FormValues): FieldIssue[] {
  const issues: FieldIssue[] = []
  for (const f of fieldsOf(doc)) {
    if (f.derived || !isVisible(f, values)) continue
    const raw = values[f.name]
    const text = (raw ?? '').trim()
    if (!text) {
      if (isRequired(f, values)) {
        const help = (f.help || '').trim()
        issues.push({ field: f.name, message:
          `缺少必填项：${fieldLabel(f)}（${f.name}）${help ? ` —— ${help}` : ''}` })
      }
      continue
    }
    const t = f.type || 'text'
    if (t === 'port') {
      if (!/^\d+$/.test(text) || Number(text) < 1 || Number(text) > 65535) {
        issues.push({ field: f.name,
          message: `${fieldLabel(f)} 必须在 1-65535 之间：${text}` })
      }
    } else if (t === 'int' || t === 'duration') {
      if (!/^[+-]?\d+$/.test(text)) {
        issues.push({ field: f.name, message: `${fieldLabel(f)} 必须是整数：${text}` })
      }
    } else if (t === 'enum') {
      const allowed = (f.values ?? []).map((v) => String(v))
      if (allowed.length && !allowed.includes(text)) {
        issues.push({ field: f.name,
          message: `${fieldLabel(f)} 只能是 ${allowed.join(' / ')}（当前 ${text}）` })
      }
    } else if (t === 'domain') {
      if (text.length > 253 || !DOMAIN_RE.test(text)) {
        issues.push({ field: f.name,
          message: `${fieldLabel(f)} 不合法：${text}（只允许字母/数字/点/短横线）` })
      }
    } else if (t === 'path') {
      if (!text.startsWith('/')) {
        issues.push({ field: f.name, message: `${fieldLabel(f)} 必须以 / 开头：${text}` })
      }
    }
  }
  return issues
}

/** 错误列表 → `{字段: 文案}`（后端回执的 errors 也是这个形状，直接复用）。 */
export function issuesByField(issues: FieldIssue[]): Record<string, string> {
  const out: Record<string, string> = {}
  for (const it of issues ?? []) {
    if (!it || !it.field) continue
    if (!out[it.field]) out[it.field] = it.message
  }
  return out
}
