/** manifest 参数的「高级折叠 / 联动显隐 / 默认值」—— **纯函数**，不依赖 React。
 *
 *  背景（R3-A）：`manifests/projects/argo.json` 的 `tunnel.start` 有 7 个参数，但用户
 *  真正要填的只有 **名字 + 端口**（P2："创建隧道让我填的东西太多"）。清单因此多了两个
 *  声明位：
 *
 *    `advanced: true`         —— 非专家不用看见（mode/token/domain/proto/timeout），
 *                                收进「高级参数」；**默认值照常提交**。
 *    `show_if: {mode:[...]}`  —— 联动显隐（mode=named 才出现 token/domain）。
 *
 *  与 `node_schema` 的 `show_if` **语义一致、代码不复用**（契约 §1.4 明确要求）：那边是
 *  内核节点 schema（分组/联动/必填条件），这边是动作参数；共用一份实现会让两边互相
 *  牵制，改一边就偷偷改了另一个内核对外的行为。
 *
 *  这个文件只管"算出该显示什么、该提交什么"，长什么样、怎么折叠由 `ActionRunner` 决定。
 */

/** 清单里一个参数的最小声明（只取本模块用得到的字段）。 */
export interface ParamSpec {
  kind: string
  required?: boolean
  values?: string[]
  default?: unknown
  min?: number
  max?: number
  maxlen?: number
  multiple?: boolean
  presets?: Record<string, string>
  hint?: string
  /** 收进「高级参数」（默认不展示；默认值仍然提交） */
  advanced?: boolean
  /** 联动显隐：`{ 其它参数名: [允许的取值…] }`，**全部 AND**；空/缺省 = 一直显示 */
  show_if?: Record<string, string[]>
}

export type Params = Record<string, ParamSpec>
export type Values = Record<string, unknown>

/** 归一成可比较的字符串（bool 也按 1/0 比 —— 与 exec 的 `when` 同一口径）。 */
export function normValue(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'boolean') return v ? '1' : '0'
  if (typeof v === 'number') return String(v)
  return String(v)
}

/** 某个参数**此刻**的取值：用户填了就用用户的，否则用清单默认值。 */
export function paramValue(def: ParamSpec | undefined, values: Values, name?: string): unknown {
  if (!def) return undefined
  const own = name !== undefined ? values[name] : undefined
  if (own !== undefined && own !== null && own !== '') return own
  return def.default
}

/** `show_if` 是否满足。缺省/空条件 = 满足（"没写 show_if 就永远显示"）。 */
export function showIfMet(def: ParamSpec | undefined, params: Params, values: Values): boolean {
  const cond = def?.show_if
  if (!cond || typeof cond !== 'object') return true
  const keys = Object.keys(cond)
  if (keys.length === 0) return true
  for (const key of keys) {
    const allowed = cond[key]
    if (!Array.isArray(allowed) || allowed.length === 0) continue
    const current = normValue(paramValue(params[key], values, key))
    if (!allowed.map(normValue).includes(current)) return false
  }
  return true
}

export interface SplitParams {
  /** 默认视图里的参数（不含 advanced、不含条件不满足的） */
  main: [string, ParamSpec][]
  /** 「高级参数」里展开后可见的（already 过滤掉条件不满足的） */
  advanced: [string, ParamSpec][]
  /** 条件不满足而隐藏的（**默认值仍会提交**，别丢） */
  hidden: [string, ParamSpec][]
  /** 清单里是否有 advanced 参数（没有就不渲染折叠按钮） */
  hasAdvanced: boolean
  /** 有任何一个参数此刻被 show_if 藏着（用于给一句"还有参数被隐藏"的提示） */
  hasHidden: boolean
}

/** 把一份 params 声明拆成「默认视图 / 高级 / 被隐藏」三份。 */
export function splitParams(params: Params | undefined | null, values: Values): SplitParams {
  const main: [string, ParamSpec][] = []
  const advanced: [string, ParamSpec][] = []
  const hidden: [string, ParamSpec][] = []
  let hasAdvanced = false
  let hasHidden = false
  for (const [name, def] of Object.entries(params ?? {})) {
    if (def?.advanced) hasAdvanced = true
    if (!showIfMet(def, params ?? {}, values)) {
      hidden.push([name, def])
      hasHidden = true
      continue
    }
    if (def?.advanced) advanced.push([name, def])
    else main.push([name, def])
  }
  return { main, advanced, hidden, hasAdvanced, hasHidden }
}

/** 真正提交给 `/api/actions` 的 params。
 *
 *  **默认值必须真的传下去**（契约 §1.4）：用户折叠了「高级」、或某参数被 show_if 藏起来，
 *  它的默认值仍然要出现在 payload 里 —— 否则后端只能靠自己的默认值兜底，两边一旦
 *  不一致就会出现"界面写着 http2、实际按内核默认跑"的假象。用户显式填的值优先。
 */
export function collectParams(params: Params | undefined | null, values: Values): Values {
  const out: Values = {}
  for (const [name, def] of Object.entries(params ?? {})) {
    const own = values[name]
    if (own !== undefined && own !== null && own !== '') out[name] = own
    else if (def?.default !== undefined) out[name] = def.default
  }
  return out
}

/** 自适应编号的隧道名（呼应旧面板「留空自动编号 01/02/…」的习惯）。
 *
 *  argo 的规则（`kctl.sh` 的 `tunnel start`）：**非 default 的隧道必须是 named** ——
 *  quick 只有一个随机域名，挂不了 hostname。所以：
 *    · quick   → 只可能是 `default`（不给用户一个注定被拒的名字）
 *    · named   → `tunnel-01`、`tunnel-02`…（取最小的未占用号，0 补齐，与旧面板一致）
 *  名字最终仍然由用户能改：这里只是"留空时的那一个默认答案"。
 */
export function autoTunnelName(existing: string[] | undefined, mode: string): string {
  const taken = new Set((existing ?? []).map((s) => String(s).trim()).filter(Boolean))
  if (normValue(mode || 'quick') !== 'named') return 'default'
  for (let i = 1; i <= 99; i += 1) {
    const name = `tunnel-${String(i).padStart(2, '0')}`
    if (!taken.has(name)) return name
  }
  return 'tunnel-99'
}

/** 参数中文名（未登记的保留原始 key，不让用户猜）。 */
export const PARAM_LABELS: Record<string, string> = {
  name: '名字',
  port: '端口',
  mode: '模式',
  token: 'Token',
  domain: '域名',
  proto: '传输',
  timeout: '超时（秒）',
  limit: '条数',
  host: '域名',
  path: '路径',
  node: '节点',
  project: '内核',
  service: '本机服务',
  start: '装完即启动',
  purge: '连状态一起删',
}
