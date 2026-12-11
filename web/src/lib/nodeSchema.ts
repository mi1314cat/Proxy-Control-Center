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

/** 内核契约里的 `type` 封闭集（出现别的值按 text 画）。
 *
 *  `json` 是 R2 契约 §3.3/§4.1 新增的类型（xray `fallbacks` 数组）：
 *  允许对象 / 数组 / 合法 JSON 字符串，**合法后原样提交**（PCC 不改写结构）。
 */
export type NodeFieldType =
  | 'text' | 'int' | 'enum' | 'bool' | 'port' | 'domain' | 'path' | 'secret' | 'duration'
  | 'json'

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
  /** 仅 port：内核说这个字段吃 `a-b` 区间（R2 契约 §2.2：mihomo `port: "a-b"`）。
   *  没有 `range:true` 的 port 字段行为**完全不变**（仍是 1-65535 的单个整数）。 */
  range?: boolean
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

/** 值 → 表单里的文本（bool → 'true' / 'false'；其余 String()）。
 *
 *  注意：`json` 字段的对象/数组默认值要先 `JSON.stringify` 才画得出来（见
 *  `fieldDefaultText`）——`String({})` 只会得到 `[object Object]`。
 */
export function toText(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  return String(value)
}

/** 某个字段的内核默认值 → 输入框里的文本（json 的对象/数组按 2 空格缩进展开）。 */
function fieldDefaultText(f: NodeSchemaField, value: unknown): string {
  if (f.type === 'json' && value !== null && typeof value === 'object') {
    try {
      return JSON.stringify(value, null, 2)
    } catch {
      return toText(value)
    }
  }
  return toText(value)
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
    out[f.name] = fieldDefaultText(f, d)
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
    out[key] = fieldDefaultText(f, value)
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
    // 解析失败时 coerce 会把原串交出去（后端仍会拦并回 400），**不静默丢字段**
    out[f.name] = coerce(f, String(raw)).value
  }
  return out
}

/** `coerce()` 的结果：解析成功 → 值；失败 → 原串 + 错误（错误由 localValidate 标回控件）。 */
export interface CoerceResult {
  value: unknown
  error: string
}

/** 这个字段是不是"允许 `a-b` 区间"的 `port`（= 内核写了 `range: true`）。
 *
 *  只有它才画文本输入、才接受 `30500-30510`；**没有 `range` 的 port 行为完全不变**
 *  （数字输入 + 1-65535 的单端口校验）。对齐后端 `node_schema.is_range_port()`。
 */
export function isRangePort(f: NodeSchemaField | null | undefined): boolean {
  return !!f && f.type === 'port' && !!f.range
}

/** 端口区间写法：`a-b`（两端允许空白）。口径与后端 `_PORT_RANGE_RE` 一致。 */
const PORT_RANGE_RE = /^(\d+)\s*-\s*(\d+)$/

const PORT_RANGE_MIN = 1024
const PORT_RANGE_MAX = 65535
const PORT_RANGE_MAX_SPAN = 200

/** `range:true` 的 port：单个端口（1-65535）或区间 `a-b`；返回 '' = 通过。
 *
 *  口径固定（R2 契约 §2.2/§4.1）：`1024 <= a <= b <= 65535` 且 `b-a <= 200`；
 *  文案必须含"区间"与两端数值，用户才知道是哪一头错了。
 */
export function rangePortIssue(f: NodeSchemaField, text: string): string {
  const label = fieldLabel(f)
  const hit = PORT_RANGE_RE.exec(text)
  if (!hit) {
    if (/^\d+$/.test(text) && Number(text) >= 1 && Number(text) <= PORT_RANGE_MAX) return ''
    return `${label} 必须是整数端口或端口区间 a-b（例如 30500-30510）：${text}`
  }
  const a = Number(hit[1])
  const b = Number(hit[2])
  if (a > b) {
    return `${label} 的端口区间 ${a}-${b} 倒置：起始端口不能大于结束端口（当前 ${a}-${b}）`
  }
  if (a < PORT_RANGE_MIN || b > PORT_RANGE_MAX) {
    return `${label} 的端口区间 ${a}-${b} 越界：两端必须在 `
      + `${PORT_RANGE_MIN}-${PORT_RANGE_MAX} 之间（当前 ${a}-${b}）`
  }
  if (b - a > PORT_RANGE_MAX_SPAN) {
    return `${label} 的端口区间 ${a}-${b} 跨度超限：跨度 ${b - a} 不能超过 `
      + `${PORT_RANGE_MAX_SPAN}（当前 ${a}-${b}）`
  }
  return ''
}

/** `json` 字段的文本 → 错误文案（'' = 合法）。
 *
 *  失焦校验与提交前校验共用这一条，所以文案只有一处（不会各说各话）。
 */
export function jsonFieldIssue(f: NodeSchemaField, text: string): string {
  const raw = (text ?? '').trim()
  if (!raw) return ''
  try {
    JSON.parse(raw)
    return ''
  } catch (e) {
    const why = e instanceof Error ? e.message : String(e)
    return `${fieldLabel(f)} 必须是合法 JSON：${why}`
  }
}

/** 表单文本 → 提交值。返回值 + 错误（**失败返回原串**，绝不悄悄换成别的东西）。
 *
 *  * `json`：`JSON.parse` 成功 → 结构（对象/数组/标量）；失败 → 原串 + 错误；
 *  * `port + range:true`：`a-b` 原样当字符串交给内核（它就是字符串区间），
 *    单个端口仍规范成数字；没有 `range` 的 port 与以前完全一致；
 *  * 其余类型沿用原口径（bool → true/false；int/port → 数字；其它 → 文本）。
 */
export function coerce(f: NodeSchemaField, raw: string): CoerceResult {
  const text = raw.trim()
  const t = f.type || 'text'
  if (t === 'bool') return { value: text === 'true', error: '' }
  if (t === 'json') {
    if (!text) return { value: text, error: '' }
    try {
      return { value: JSON.parse(text), error: '' }
    } catch (e) {
      return { value: raw, error: jsonFieldIssue(f, text) }
    }
  }
  if (t === 'port' && isRangePort(f)) {
    const bad = rangePortIssue(f, text)
    if (bad) return { value: raw, error: bad }
    // 区间原样（字符串）交给内核：它就是 `port: "a-b"`；只把两端数字写成规范形式
    // （`1024 - 1224` → `1024-1224`），不换成列表/两个整数。单个端口仍规范成数字。
    const hit = PORT_RANGE_RE.exec(text)
    return { value: hit ? `${Number(hit[1])}-${Number(hit[2])}` : Number(text), error: '' }
  }
  if (t === 'int' || t === 'port') {
    const n = Number(text)
    return { value: Number.isFinite(n) && text !== '' ? n : text, error: '' }
  }
  return { value: text, error: '' }
}

/** 轻量域名校验（与后端同一套口径：只挡明显非法，合法性由内核判）。 */
const DOMAIN_RE = /^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/

/** 提交前的本地校验（必填 / 类型 / 枚举 / 端口范围 / 端口区间 / JSON）。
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
    if (t === 'json') {
      const bad = jsonFieldIssue(f, text)
      if (bad) issues.push({ field: f.name, message: bad })
    } else if (t === 'port') {
      if (isRangePort(f)) {
        // `30500` 与 `30500-30510` 都合法；越界/倒置/跨度过大/非数字都在这里拦
        const bad = rangePortIssue(f, text)
        if (bad) issues.push({ field: f.name, message: bad })
      } else if (!/^\d+$/.test(text) || Number(text) < 1 || Number(text) > 65535) {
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
