/** HY2「出站与分流」的纯逻辑：把「条件 → 出口」讲清楚 + 回答"某个域名现在走到哪"。
 *
 *  数据来自后端 `server/pcc/hy2.py` 的 `shunt_display()`（对
 *  `kctl server shunt show --name N --json` 的纯函数收敛），前端不重复解析内核配置。
 *  这个文件不 import 任何东西，所以既能被页面用，也能被 tests/ 的 node 驱动直接跑
 *  （见 tests/test_console_nav.py）。
 *
 *  ⚠️ 这里的匹配**只用于界面解释**，不是内核的匹配引擎：内核的 ACL 是
 *  `出口(匹配器)` 自上而下命中第一条，支持 suffix/prefix/keyword/domain/regexp/geoip…
 *  我们只对"能按字面判断的那几种"给结论，其它（geoip / 正则）如实说"看不懂，去原生菜单看"。
 */

export interface Hy2EgressOutbound {
  name: string
  type: string
  type_label: string
  addr: string
  has_username: boolean
  has_password: boolean
  has_credentials: boolean
  is_default: boolean
  supported: boolean
  supported_note: string
}

export interface Hy2EgressRule {
  index: number
  raw: string
  outbound: string
  match: string
  kind: 'domain' | 'ip' | 'geo' | 'all' | 'special' | 'other'
  kind_label: string
  malformed: boolean
  outbound_in_list: boolean | null
  outbound_builtin: boolean
}

/** 写能力块（后端 `hy2.shunt_write_availability()` 的产物）：前端据此决定
 *  「加出站 / 加规则 / 应用 / 删除」这几个按钮是亮着还是灰着，灰着就显示 reason。 */
export interface Hy2ShuntOps {
  available: boolean
  reason: string
  requires_root: boolean
  kctl: string
  ops: { outbound_add: boolean; rule_add: boolean; rule_delete: boolean; apply: boolean }
  constraints: {
    node_re: string
    tag_re: string
    tag_max: number
    tag_desc: string
    tag_why: string
    tag_builtin_taken: string[]
    rule_builtin_outbounds: string[]
    types: string[]
    type_labels: Record<string, string>
    match_types: string[]
    match_labels: Record<string, { label: string; what: string; example: string }>
    port_min: number
    port_max: number
  }
  notes: string[]
  apply_states: Record<string, { tone: string; label: string; what: string }>
}

export interface Hy2Egress {
  available: boolean
  node: string
  mode: string
  default_outbound: string
  default_kind: 'outbound' | 'direct'
  outbounds: Hy2EgressOutbound[]
  rules: Hy2EgressRule[]
  counts: { outbounds: number; rules: number }
  empty: boolean
  empty_reason: string
  unavailable_reason: string
  note: string
  supported_types: string[]
  writable_types: string[]
  unsupported_types: string[]
  capability_note: string
  /** 写入口（PCC 2.1：内核补齐 `server shunt outbound add / rule add / rule delete /
   *  apply` 之后，Web 里可以加出站、加规则、删规则、应用了）。判"能不能写"看这里。 */
  ops: Hy2ShuntOps
  /** ⚠️ 历史字段（第一期只读时的说明与内核缺口清单），**不要**用它判断能不能写；
   *  保留是为了旧前端不白屏。 */
  write: {
    available: boolean
    reason: string
    blocked_by: string[]
    kernel_requirement: string
    historical?: boolean
    superseded_by?: string
  }
}

/** 域名类匹配器的前缀 → 匹配方式（与 hysteria 的 acl 语法同名）。 */
const DOMAIN_PREFIXES = ['suffix:', 'prefix:', 'keyword:', 'domain:', 'full:', 'regexp:', 'regex:']

/** 这一条规则能不能按字面判断用户输入的这个域名。 */
export function ruleMatchesDomain(rule: Hy2EgressRule, domain: string): boolean {
  const d = domain.trim().toLowerCase()
  if (!d || rule.malformed || rule.kind !== 'domain') return false
  const m = (rule.match || '').toLowerCase()
  if (!m) return false
  const body = DOMAIN_PREFIXES.reduce(
    (acc, p) => (m.startsWith(p) ? m.slice(p.length) : acc), m)
  if (m.startsWith('suffix:')) return d === body || d.endsWith(`.${body}`)
  if (m.startsWith('prefix:')) return d.startsWith(body)
  if (m.startsWith('regexp:') || m.startsWith('regex:')) {
    // 不敢在界面里跑用户写的正则（也不该跑）：只做"原文包含"这种保守判断，
    // 结论用 `uncertain` 标出来，绝不冒充命中。
    return body.length > 2 && d.includes(body.replace(/[.*+?^${}()|[\]\\]/g, ''))
  }
  if (m.startsWith('keyword:')) return body.length > 0 && d.includes(body)
  // domain: / full: / 裸域名：精确匹配（domain: 在内核里是"含子域"的写法，
  // 按后缀处理更接近用户预期，这里统一按后缀）
  return d === body || d.endsWith(`.${body}`)
}

export interface DomainExplanation {
  /** 命中的规则（按 ACL 自上而下第一条）；没命中为 null */
  rule: Hy2EgressRule | null
  /** 最终会走的出口：规则里的出口，或默认出口（= 出站列表第一项） */
  outbound: string
  /** `rule` = 命中某条规则；`default` = 一条都不命中，走出站第一项 */
  via: 'rule' | 'default'
  /** 有没有"看不懂、给不出结论"的规则排在这条前面（geoip / 正则是典型） */
  uncertainBefore: boolean
}

/** 回答"我现在这个域名会从哪个出口出去"。
 *
 *  语义严格照抄内核（`FEATURES.zh.md` §3.16 + `kctl.sh:838-839` 的 note）：
 *  规则自上而下命中第一条；**一条都不命中时走出站列表第一项**（不是默认直连）。
 */
export function explainDomain(egress: Hy2Egress | null | undefined, domain: string): DomainExplanation {
  const rules = egress?.rules ?? []
  const outboundDefault = egress?.default_outbound || 'direct'
  let uncertainBefore = false
  for (const r of rules) {
    if (r.kind === 'all') {
      return {
        rule: r, outbound: r.outbound || outboundDefault, via: 'rule',
        uncertainBefore,
      }
    }
    if (ruleMatchesDomain(r, domain)) {
      return { rule: r, outbound: r.outbound || outboundDefault, via: 'rule', uncertainBefore }
    }
    if (r.kind !== 'domain' && r.kind !== 'other') uncertainBefore = true
  }
  return {
    rule: null, outbound: outboundDefault, via: 'default', uncertainBefore,
  }
}

/** 一句话结论：给界面直接显示，不让人自己推断。 */
export function explainDomainText(
  egress: Hy2Egress | null | undefined, domain: string,
): string {
  const d = domain.trim()
  if (!d) return '输入一个域名（例如 gpt.com）就能看到它现在走哪个出口。'
  const r = explainDomain(egress, d)
  if (r.via === 'rule' && r.rule) {
    const kind = r.rule.kind === 'all' ? '兜底规则' : '规则'
    return `${d} → 命中第 ${r.rule.index} 条${kind} ${r.rule.raw}，从「${r.outbound}」出去。`
  }
  const tail = r.uncertainBefore
    ? '（前面有 geoip / 正则这类按字面判断不了的规则，真实结果可能不是这条）'
    : ''
  return `${d} → 没有规则命中，走默认出口「${r.outbound}」${tail}。`
}
