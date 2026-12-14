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
  /** enum 的可读标签（内核给的 `{值: 标签}`，例如预置档的 ①…、接入方式的
   *  `0.0.0.0（直连 / CDN 回源）`）。**只是显示**：提交的仍是原值，取标签走
   *  `enumOptionLabel()`；内核没给 / 与 values 对不上时显示原值，不报错。 */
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

/** 枚举下拉里一行怎么显示：内核给了 `value_labels` 就用标签，否则原值。
 *
 *  ★ **标签只影响显示，值不变**：`<option value>` 永远是 values 里的原值
 *  （接入方式提交的还是 `cdn` / `nginx`，不是 `0.0.0.0（…）` 这段文本）。
 *  ★ 标签缺失 / 是空串 / 与 values 对不上 → 原样显示值：**不报错、不白屏**
 *  （老内核没有这个键，行为与以前完全一致）。
 */
export function enumOptionLabel(f: NodeSchemaField | null | undefined,
  value: string): string {
  const v = String(value ?? '')
  const labels = f?.value_labels
  if (!labels || typeof labels !== 'object') return v
  const label = labels[v]
  return typeof label === 'string' && label.trim() ? label : v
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

/** 打开表单时的初始值 + 该亮起哪一个预置档。
 *
 *  * 默认（`autoFirstPreset` 不传 / false）= **与以前完全一致**：只放内核默认值
 *    （`initialValues`），一个预置按钮都不亮 —— 「一键部署 → 自定义」靠它保持原样；
 *  * `true`：先用**内核默认值**打底，再把**内核给的第一个预置档** `applyPreset`
 *    上去，并把 `presetId` 返回来点亮那个按钮（PCC 不硬编码任何默认值）。
 */
export function bootForm(doc: NodeSchemaDoc | null | undefined,
  autoFirstPreset?: boolean): { values: FormValues; presetId: string } {
  const base = initialValues(doc)
  if (!autoFirstPreset) return { values: base, presetId: '' }
  const first = presetsOf(doc)[0]
  if (!first) return { values: base, presetId: '' }
  return { values: applyPreset(doc, base, first), presetId: first.id }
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

/* ==================================================================== 证书选择器
 *
 *  用户原话：「选择证书也是，像我的那个创建，它会自动去识别我那个里面的证书，
 *  然后就不需要我手输域名。」（R4 §1.3 / §6 ③ 证书）
 *
 *  这一段的全部职责：把 `GET /api/hosts/{host_id}/certs` 的**一行**变成
 *  表单里的几个值 —— `cert_file`/`key_file`（按扩展名配对，配不上就说清）
 *  与 `domain`/`sni`/`server_name`（哪一项在字段表里就填哪一项）。
 *
 *  三条红线：
 *    1. **只碰路径与域名**。证书/私钥的**内容**永远不进前端：这个文件里没有
 *       任何读文件/读内容的入口，`CertEntry` 也只有路径 + 域名 + 到期时间。
 *    2. **配不上不许瞎填**：私钥路径缺失就留空并说明原因，绝不按文件名猜一个
 *       看起来像的路径塞进去（内核拿错私钥会 exit 2，用户还以为是证书坏了）。
 *    3. **只接管证书/私钥语义的 `type=path` 字段**：`tr_path`（传输路径）、
 *       `fallback_path`（回落路径）不是证书，照旧画文本框。
 */

/** 四个代理内核的用户可见名字（文案里要写具体名字，不许写"这个内核"）。 */
const KERNEL_NAMES: Record<string, string> = {
  xray: 'Xray', mihomo: 'Mihomo', 'sing-box': 'Sing-box', hysteria2: 'Hysteria2',
}

/** 证书清单里的一行（`GET /api/hosts/{host_id}/certs` 的 `certs[]`）。
 *
 *  ⚠ 只有路径/域名/到期时间：PCC 不读、不传、不回显证书与私钥的**内容**。 */
export interface CertEntry {
  domain: string
  cert_path: string
  key_path?: string | null
  expires_at?: string | number | null
  source_dir?: string | null
}

/** 这个字段是证书链的哪一半。 */
export type CertFieldRole = 'cert' | 'key'

/** 证书字段名（小写、精确匹配）。用精确集合而不是 `includes('cert')`：
 *  `reality_key`（REALITY 私钥，secret）、`tr_path`/`fallback_path`（不是证书）
 *  一个都不许被接管。 */
const CERT_FIELD_NAMES = new Set(['cert', 'cert_file', 'cert_path'])
const KEY_FIELD_NAMES = new Set(['key', 'key_file', 'key_path', 'private_key'])

/** 真正的域名/SNI 槽位：在字段表里就填（xray `domain`；有的内核叫 `sni`）。 */
const DOMAIN_FIELD_NAMES = ['domain', 'sni']

/** 兜底的域名槽位：**只有** `domain`/`sni` 都不存在时才用。
 *
 *  为什么不一律填 `server_name`：sing-box 的 `server_name` 是**节点名前缀**
 *  （label = "节点名前缀"），不是 SNI —— 把证书域名写进去等于偷偷改用户的节点名。
 *  而有的内核没有 `domain` 字段、只有 `server_name` 当 SNI，那时它就是域名槽位。 */
const DOMAIN_FALLBACK_NAMES = ['server_name']

/** 这个字段要不要渲染成**证书选择器**（空串 = 不接管，照旧画文本框）。
 *
 *  只认 `type === 'path'` 且名字是证书/私钥；`derived`（由预置派生）不接管。
 *
 *  ⚠ `secret: true` 的证书/私钥**路径**字段仍然接管（xray 的 `key` 就是
 *  `type=path, secret=true`）：secret 的意思是"不要把值回显出来/不要写日志"，
 *  而这里填的是一条**路径**、不是私钥内容，用户自己刚在机器上选的那一条。
 *  所以 UI 对这类字段用密码框显示（见 `Row`），列表只给域名+尾段 —— 既不回显
 *  明文路径，也不回显任何证书/私钥内容。`reality_key`（`type=secret`）不在
 *  这个集合里，永远不会被接管。
 */
export function certFieldRole(f: NodeSchemaField | null | undefined): CertFieldRole | '' {
  if (!f || typeof f.name !== 'string') return ''
  if (f.type !== 'path') return ''
  if (f.derived) return ''
  const name = f.name.trim().toLowerCase()
  if (CERT_FIELD_NAMES.has(name)) return 'cert'
  if (KEY_FIELD_NAMES.has(name)) return 'key'
  return ''
}

/** 证书文件扩展名（`.pem` 两边都认：PEM 可以是证书也可以是私钥）。 */
const CERT_EXTS = ['.crt', '.cer', '.cert', '.pem']
const KEY_EXTS = ['.key', '.pem']

function baseName(path: string): string {
  const p = (path || '').trim().replace(/\\/g, '/')
  const i = p.lastIndexOf('/')
  return i === -1 ? p : p.slice(i + 1)
}

function extOf(path: string): string {
  const b = baseName(path).toLowerCase()
  const i = b.lastIndexOf('.')
  return i <= 0 ? '' : b.slice(i)
}

/** 证书 + 私钥的配对结果。`ok:false` 时 `reason` 是给人看的原因，**不许**拿去填。 */
export interface CertKeyPair {
  ok: boolean
  certPath: string
  keyPath: string
  reason: string
  /** 配对成功但要提醒一句（例如证书与私钥是同一个 PEM 文件） */
  note: string
}

/** 把证书记录里的 cert/key 路径按**扩展名**配成一对。
 *
 *  * `cert_path` 必须是 `.crt/.cer/.cert/.pem`（否则不敢当证书填）；
 *  * `key_path` 为空 → **不猜**，`ok:false` + 写清"清单里没有私钥"；
 *  * `key_path` 的扩展名不是 `.key/.pem` → 同样拒绝并说明；
 *  * `needKey:false`（字段表里根本没有私钥字段）时，缺私钥不算失败。
 */
export function pairCertKey(entry: CertEntry | null | undefined,
  opts?: { needKey?: boolean }): CertKeyPair {
  const needKey = opts?.needKey !== false
  const fail = (reason: string, note = ''): CertKeyPair =>
    ({ ok: false, certPath: '', keyPath: '', reason, note })
  if (!entry) return fail('还没有选证书')
  const certPath = (entry.cert_path || '').trim()
  if (!certPath) {
    return fail('这条证书记录里没有证书文件路径，PCC 填不了（换一张，或手动输入）')
  }
  if (!CERT_EXTS.includes(extOf(certPath))) {
    return fail(`${baseName(certPath)} 的扩展名不像证书文件（只认 .crt / .cer / .pem），`
      + 'PCC 不替你填这个路径')
  }
  const keyPath = (entry.key_path || '').trim()
  if (!keyPath) {
    if (!needKey) return { ok: true, certPath, keyPath: '', reason: '', note: '' }
    return fail(`清单里这张证书没有私钥路径（扫描时没找到配对私钥）：`
      + `证书是 ${baseName(certPath)}。请用「手动输入路径」自己补私钥，或换一张带私钥的证书 —— `
      + 'PCC 不按文件名猜私钥')
  }
  if (!KEY_EXTS.includes(extOf(keyPath))) {
    return fail(`配对的私钥路径 ${baseName(keyPath)} 扩展名不像私钥（只认 .key / .pem），`
      + 'PCC 不替你填这个路径')
  }
  const note = keyPath === certPath ? '证书与私钥是同一个 PEM 文件' : ''
  return { ok: true, certPath, keyPath, reason: '', note }
}

const MONTHS: Record<string, string> = {
  jan: '01', feb: '02', mar: '03', apr: '04', may: '05', jun: '06',
  jul: '07', aug: '08', sep: '09', oct: '10', nov: '11', dec: '12',
}

/** 到期时间 → `YYYY-MM-DD`（'' = 认不出来）。
 *
 *  `certs` 表里存的是 openssl 的原文（`Mar  7 11:42:14 2027 GMT`），也可能是
 *  时间戳；认不出来就原样给前端看，**不猜**一个日期。
 */
export function formatCertExpiry(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return ''
  if (typeof value === 'number' && Number.isFinite(value)) {
    const ms = value > 1e12 ? value : value * 1000
    const d = new Date(ms)
    return Number.isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10)
  }
  const text = String(value).trim()
  if (/^\d{10}(\.\d+)?$/.test(text)) return formatCertExpiry(Number(text))
  const iso = /^(\d{4})-(\d{2})-(\d{2})/.exec(text)
  if (iso) return `${iso[1]}-${iso[2]}-${iso[3]}`
  const m = /^([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(\d{4})/.exec(text)
  if (m) {
    const mon = MONTHS[m[1].toLowerCase()]
    if (mon) return `${m[6]}-${mon}-${String(Number(m[2])).padStart(2, '0')}`
  }
  return ''
}

/** 下拉里一行怎么显示：域名 + 到期 + 路径尾段（**只给路径，不给内容**）。 */
export function certOptionLabel(entry: CertEntry): string {
  const domain = (entry.domain || '').trim() || '（域名未知）'
  const exp = formatCertExpiry(entry.expires_at)
  const tail = baseName(entry.cert_path || '') || (entry.cert_path || '').trim() || '（无路径）'
  const parts = [`到期 ${exp || '未知'}`]
  if (!(entry.key_path || '').trim()) parts.push('无配对的私钥')
  return `${domain} · ${parts.join(' · ')} · ${tail}`
}

/** 像不像一个可以当 SNI 用的主机名（必须带点、不能是通配符）。 */
export function looksLikeHostname(text: string): boolean {
  const t = (text || '').trim()
  return !!t && !t.startsWith('*.') && t.includes('.') && /^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$/.test(t)
}

/** 选一张证书之后，表单要变成什么样。 */
export interface CertApplyResult {
  values: FormValues
  /** 真正被改掉的字段名（按填写顺序），用来清旧错误、也给回执用 */
  filled: string[]
  /** 非空 = 有没填上的部分，文案直接给用户看（配对失败就在这里） */
  error: string
  /** 填上了但要说明的话（域名来源、通配符、组合 PEM…） */
  note: string
}

/** 选一张证书 → 自动填 `cert_file`/`key_file` + `domain`/`sni`/`server_name`。
 *
 *  * 路径：字段表里有几个"证书语义"的 path 字段就填几个（xray `cert`+`key`、
 *    sing-box `cert_file`+`key_file`）；
 *  * 域名：填 `domain` / `sni`（都是真域名槽位，哪个在字段表里就填哪个）；字段表
 *    只有 `server_name` 时才填它 —— sing-box 的 `server_name` 是**节点名前缀**，
 *    拿证书域名去覆盖等于偷偷改节点名，所以它只是兜底（见 `DOMAIN_FALLBACK_NAMES`）。
 *    通配符证书（`*.example.com`）与不像域名的 CN（例如 RN 上真有的 `Common`）
 *    **不填**，只说明原因 —— 猜一个子域等于让用户背一个错的 SNI；
 *  * 配对失败时：证书路径已经核对过的就填，私钥留空并把原因写进 `error`。
 */
export function applyCertSelection(doc: NodeSchemaDoc | null | undefined,
  values: FormValues, entry: CertEntry | null | undefined): CertApplyResult {
  const out: FormValues = { ...values }
  const filled: string[] = []
  const notes: string[] = []
  if (!entry) return { values: out, filled, error: '还没有选证书', note: '' }

  const fields = fieldsOf(doc)
  const certFields = fields.filter((f) => certFieldRole(f) === 'cert')
  const keyFields = fields.filter((f) => certFieldRole(f) === 'key')
  if (!certFields.length && !keyFields.length) {
    // 文案红线：「内核」只指四个代理内核，**不许写"这个内核"**这种含糊指代
    // （用户 2026-12-11 口径：要写具体名字 Xray / Mihomo / Sing-box / Hysteria2）。
    const kernelName = KERNEL_NAMES[String(doc?.kernel || '').trim().toLowerCase()] || ''
    return { values: out, filled, note: '',
      error: kernelName
        ? `${kernelName} 的字段表里没有证书/私钥路径字段，选了证书也没地方填`
        : '当前协议的字段表里没有证书/私钥路径字段，选了证书也没地方填' }
  }

  const needKey = keyFields.length > 0
  const pair = pairCertKey(entry, { needKey })
  // 配不上就**一个字段都不填**：半填（只有证书没有私钥）提交到内核只会 exit 2，
  // 让用户对着一条内核报错猜"到底哪一项错了"。原因写进 error，前端原样显示。
  if (!pair.ok) {
    return { values: out, filled, error: pair.reason, note: '' }
  }

  if (pair.certPath) {
    for (const f of certFields) {
      out[f.name] = pair.certPath
      filled.push(f.name)
    }
  }
  if (pair.keyPath) {
    for (const f of keyFields) {
      out[f.name] = pair.keyPath
      filled.push(f.name)
    }
  }
  if (pair.note) notes.push(pair.note)

  // ---- 域名：这就是用户说的"不用手输域名"
  if (pair.certPath) {
    const domain = (entry.domain || '').trim()
    const isDom = (f: NodeSchemaField) => DOMAIN_FIELD_NAMES.includes(
      f.name.trim().toLowerCase())
    const isFallback = (f: NodeSchemaField) => DOMAIN_FALLBACK_NAMES.includes(
      f.name.trim().toLowerCase())
    const domFields = fields.some(isDom)
      ? fields.filter(isDom)
      : fields.filter(isFallback)
    if (domFields.length) {
      if (!domain) {
        notes.push('这张证书没解析出域名，域名要自己填')
      } else if (domain.startsWith('*.')) {
        notes.push(`${domain} 是通配符证书：域名/SNI 得是具体子域，PCC 不替你猜`)
      } else if (!looksLikeHostname(domain)) {
        notes.push(`这张证书的域名是「${domain}」，不像对外域名（没有点），域名没替你填`)
      } else {
        for (const f of domFields) {
          out[f.name] = domain
          filled.push(f.name)
        }
        notes.push(`域名已按证书填成 ${domain}`)
      }
    }
  }

  return { values: out, filled, error: '', note: notes.join('；') }
}

/** `GET /api/landing/status` 里「用伪装页」按钮真正用到的几项。
 *
 *  伪装页是 **PCC 自己的单例静态服务**（不是内核）：`running` 是它跑没跑，
 *  `port` 在跑时= 实际监听端口、没跑时= 配置里的端口，`bound` 才是真听到的那个。
 *  所以取端口先看 `bound`、再看 `port`，并**校验 1-65535** —— 读不到就不填。
 */
export interface LandingStatusLite {
  running?: boolean
  port?: number
  bound?: number
  bind?: string
  /** 没启动时后端给的原因（自动拉起失败也会写在这里） */
  reason?: string
}

/** 「用伪装页」按钮的判定结果（`blocked` 非空 = 按钮禁用，并把这段当原因显示）。 */
export interface FallbackDestFill {
  /** 要填进 `fallback_dest` 的值：**纯端口**（内核等价 127.0.0.1:<端口>） */
  value: string
  /** 填上后旁边那行小字（最后一行显示的是它） */
  note: string
  /** 不能填时的原因，直接给用户看（禁止静默禁用） */
  blocked: string
}

function landingPortOf(st: LandingStatusLite): number {
  for (const raw of [st.bound, st.port]) {
    const n = Number(raw)
    if (Number.isInteger(n) && n >= 1 && n <= 65535) return n
  }
  return 0
}

/** 伪装页状态 → `fallback_dest` 该填什么（纯逻辑，网络在 `NodeSchemaForm` 里）。
 *
 *  口径（R6-A，用户原话："至少要有一个按钮，让我点一下我们这个伪装服务"）：
 *    1. 伪装页在跑 → 填**纯端口**（xray 接受 `18080` = `127.0.0.1:18080`，
 *       这正是 kctl 的本机硬闸认的写法），旁边写清实际地址；
 *    2. 没在跑 / 读不到 / 端口不可用 → `blocked` 写明原因，**不填任何值**；
 *    3. 这里只算"点了会填成什么"，**绝不自动提交**（按钮只是手填的快捷方式）。
 */
export function landingFallbackDest(st: LandingStatusLite | null | undefined,
  error?: string): FallbackDestFill {
  const why = (error || '').trim()
  if (why) {
    return { value: '', note: '',
      blocked: `读不到伪装页的状态（${why}）：这个按钮先用不了，端口照样能手填。` }
  }
  if (!st) {
    return { value: '', note: '',
      blocked: '正在确认伪装页的状态…（确认完按钮就能用；端口一直能手填）' }
  }
  if (st.running !== true) {
    const reason = (st.reason || '').trim()
    return { value: '', note: '',
      blocked: '伪装页没启动：先到「伪装页」页点「启动伪装页」，回来再点这个按钮'
        + (reason ? `（后端说明：${reason}）` : '')
        + '；手填端口照旧。' }
  }
  const port = landingPortOf(st)
  if (!port) {
    return { value: '', note: '',
      blocked: '伪装页在跑，但状态里没有可用的端口（1-65535）：这个按钮用不了，端口可以手填。' }
  }
  return { value: String(port), note: `127.0.0.1:${port}（伪装页实际端口）`, blocked: '' }
}

/** 内核预置表里"这一列没有标记"的哨兵值（`conf/mknode.sh:733 enh="${enh:-none}"`）。
 *
 *  `none` **不是**一个真实取值，只是"不带任何增强"的占位。展示层把它读成"没有"，
 *  别让用户在「加密增强」里看到一个英文 `none` 还以为是某种加密方式。
 */
const NO_VALUE_MARKERS = new Set(['none'])

/** 派生只读字段（`transport`/`security`/`flow`/`enh` …）在表单里该显示什么。
 *
 *  ⚠ 为什么必须跟着**当前选中的预置档**走：derived 字段的 `default` 是内核用
 *  **默认预置档**（xray 是 ① raw + reality + mlkem,mldsa65）派生出来的值。用户点了
 *  「④ CDN 友好 · XHTTP + TLS」之后，预置档已经变成 4，但旧实现仍照 `default`
 *  显示 `raw` / `reality` / `mlkem,mldsa65` —— 看起来像在建 REALITY 节点，而内核
 *  会按 ④ 建。**表单读数与真正要建的东西不一致**，比不显示更糟（RN 真机实测）。
 *
 *  取数顺序（只影响**显示**；提交永远走 `toParams()`，派生字段一个都不提交）：
 *    1. 选中预置档的 `presets[].params[字段名]`（内核自己给的派生值）；
 *    2. 该预置没带这个键 → 退回字段的 `default`（没有预置表的内核走这条）；
 *    3. 都没有 → `（用内核默认）`。
 *  空值 / 哨兵 `none` 一律显示 `（无）`，绝不退回 `default`（那正是这次要修的谎）。
 */
export function derivedDisplay(f: NodeSchemaField | null | undefined,
  doc: NodeSchemaDoc | null | undefined, presetId: string): string {
  const label = '（无）'
  const empty = (text: string) => !text || NO_VALUE_MARKERS.has(text.toLowerCase())
  if (!f || typeof f.name !== 'string') return ''
  const id = (presetId || '').trim()
  const preset = id ? presetsOf(doc).find((p) => p.id === id) : undefined
  const params = preset?.params
  if (params && typeof params === 'object' && f.name in params) {
    const raw = params[f.name]
    // null / undefined = 这一档"没有这一项"（xray 的 flow 就是这样）→ （无）
    if (raw === null || raw === undefined) return label
    // 只认标量：预置表里塞对象/数组时宁可退回内核默认，也不显示 [object Object]
    if (typeof raw !== 'string' && typeof raw !== 'number'
      && typeof raw !== 'boolean') return '（用内核默认）'
    const text = toText(raw).trim()
    return empty(text) ? label : text
  }
  const def = toText(f.default).trim()
  return empty(def) ? '（用内核默认）' : def
}

/** 当前选中的预置档是不是**不能带回落**的那种（xray：VLESS 会话加密 ML-KEM）。
 *
 *  内核原文：`VLESS settings: "fallbacks" can not be used together with "decryption"`，
 *  xray 的 create 遇到这组合是"**不写** fallbacks + 回执 data.warnings"（不是 exit 2）。
 *  也就是说填了也不进配置 —— 所以按钮要禁用并说清，而不是让用户以为生效了。
 *  判据只读内核自己给的预置表（`presets[].params.enh` 第 6 列的标记），PCC 不另抄白名单。
 */
export function presetBlocksFallback(doc: NodeSchemaDoc | null | undefined,
  presetId: string): boolean {
  const id = (presetId || '').trim()
  const preset = presetsOf(doc).find((p) => p.id === id)
  const enh = String(preset?.params?.enh ?? '')
  return enh.split(',').map((s) => s.trim().toLowerCase()).includes('mlkem')
}
