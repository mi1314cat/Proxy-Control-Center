/** HY2「出站与分流」写表单的**纯逻辑**：tag 校验、字段校验、规则文本预览。
 *
 *  为什么要单独一个文件：写内核 ACL 的字段校验必须**和内核逐字一致**，而且要在
 *  **发请求之前**就拦下来（用户要的是"边打边提示"，不是"点了才发现被拒"）。
 *  这里不 import 任何东西 → 既能被页面用，也能被 `tests/test_hy2_shunt_ops.py`
 *  的 node 驱动直接跑真值断言。
 *
 *  真源（三处必须同时成立，任何一处改了其它两处都要跟）：
 *    1. 内核面板 `hy2-panel-b.sh` 的 `shunt_tag_check()`
 *    2. 内核 kctl `kctl.sh` 的 `_kctl_shunt_tag_msg()`（`[^A-Za-z0-9_]` + 长度 + 内建名）
 *    3. 后端 `server/pcc/hy2.py` 的 `OUTBOUND_TAG_RE` / `tag_error()`
 *
 *  ⚠️ 真机事故：出站名写成 `socks-01`（带连字符）时，面板/Web 都以为没事，内核
 *  ACL 解析器却只认 Go 的 `\w` = `[0-9A-Za-z_]`，启动直接 FATAL
 *  `invalid config: ... invalid syntax`，节点起不来。所以这条校验不是"友好提示"，
 *  是**必须拦住**的硬闸。
 */

/** 出站名（tag）唯一合法形态：字母数字下划线，1-32 位。与后端 `OUTBOUND_TAG_RE` 同源。 */
export const OUTBOUND_TAG_RE = /^[0-9A-Za-z_]{1,32}$/
export const OUTBOUND_TAG_MAX = 32
export const OUTBOUND_TAG_DESC = '字母 A-Z a-z、数字 0-9、下划线 _'
export const OUTBOUND_TAG_WHY =
  'hysteria 的 ACL 解析器只认字母数字下划线（Go 的 \\w）：连字符 -、点 .、@、冒号 :、'
  + '空格、斜杠 /、加号 +、中文都会被内核拒成 invalid syntax，节点会直接起不来'

/** 内核内建出口名：**不能**当新出站名；但规则里可以直接引用（direct / reject）。 */
export const BUILTIN_TAKEN = ['direct', 'reject', 'default']
export const RULE_BUILTIN = ['direct', 'reject']

export interface TagCheck {
  ok: boolean
  /** 不合法时给用户看的一句话（含"为什么"和"怎么改"）；合法时为空串 */
  reason: string
}

/** 出站名校验（前端实时版，规则与内核 `_kctl_shunt_tag_msg` 逐条对应）。
 *
 *  `allowBuiltin` 用于"规则里的出站"这一格：那里允许写 direct / reject。
 */
export function checkTag(tag: string, opts?: { allowBuiltin?: boolean; what?: string }): TagCheck {
  const what = opts?.what ?? '出站名'
  const t = (tag ?? '').trim()
  if (!t) {
    return { ok: false, reason: `${what}不能为空（只允许 ${OUTBOUND_TAG_DESC}，1-${OUTBOUND_TAG_MAX} 位）` }
  }
  // 先把非法字符点出来（比"不合法"有用得多：用户能立刻看到是哪个字符闯的祸）
  const bad = Array.from(new Set(Array.from(t).filter((ch) => !/[0-9A-Za-z_]/.test(ch))))
  if (bad.length > 0) {
    return {
      ok: false,
      reason: `${what}含非法字符 ${bad.map((c) => `'${c}'`).join(' ')}：${t}。`
        + `内核 ACL 只认字母数字下划线，连字符会被拒——${OUTBOUND_TAG_WHY}。`
        + `只允许 ${OUTBOUND_TAG_DESC}（1-${OUTBOUND_TAG_MAX} 位），例如 pccs5 / pcc_s5_01`,
    }
  }
  if (t.length > OUTBOUND_TAG_MAX) {
    return { ok: false, reason: `${what}过长：${t.length} 位（最多 ${OUTBOUND_TAG_MAX} 位）` }
  }
  if (!opts?.allowBuiltin && BUILTIN_TAKEN.includes(t.toLowerCase())) {
    return {
      ok: false,
      reason: `${what} ${t} 是内核内建名（${BUILTIN_TAKEN.join(' / ')}），不能作为新的出站名；请换一个`,
    }
  }
  return { ok: true, reason: '' }
}

/* ------------------------------------------------------------------ 加出站表单 */
export type OutboundType = 'socks5' | 'http'

export interface OutboundForm {
  tag: string
  type: OutboundType
  addr: string
  port: string
  user: string
  pass: string
}

/** 加出站表单的整体校验：与后端 `hy2.validate_outbound()` 同一套规则，
 *  返回给用户看的错误清单（空数组＝可以发请求）。 */
export function checkOutboundForm(form: OutboundForm): string[] {
  const out: string[] = []
  const tag = checkTag(form.tag, { what: '出站名' })
  if (!tag.ok) out.push(tag.reason)
  if (form.type !== 'socks5' && form.type !== 'http') {
    out.push('出站类型只能选 socks5 或 http（Hysteria2 没有别的出站协议）')
  }
  const addr = (form.addr ?? '').trim()
  if (!addr) out.push('代理地址（addr）必须填：socks5/http 的主机名或 IP')
  else if (addr.includes('://')) {
    out.push(`addr 只写主机名/IP，不要带协议前缀（内核会直接拒）：${addr}——http 的完整 URL 由内核自己拼`)
  } else if (/\s/.test(addr)) out.push(`addr 不能含空格：${addr}`)
  const portText = (form.port ?? '').trim()
  if (!portText) out.push('端口必须填（1-65535）')
  else if (!/^\d{1,5}$/.test(portText) || Number(portText) < 1 || Number(portText) > 65535) {
    out.push(`端口必须是 1-65535 的整数：${portText}`)
  }
  // 「只填密码没填账号」不算硬错误（内核也允许），只在 outboundWarnings 里提醒
  return out
}

/** 非阻断式提醒（能提交，但最好看一眼）：协议语义差异、只填密码没填账号等。 */
export function outboundWarnings(form: OutboundForm): string[] {
  const out: string[] = []
  if (form.type === 'http') {
    out.push('HTTP 代理**不支持 UDP**：走 UDP 的流量（QUIC / DNS over UDP / 游戏）会失败；'
      + '要全流量就选 socks5')
  } else if (form.type === 'socks5') {
    out.push('SOCKS5 支持 TCP 和 UDP；账号密码可选，留空就是无认证的 socks5')
  }
  if ((form.pass ?? '') && !(form.user ?? '').trim()) {
    out.push('只填了密码、没填用户名：如果代理要求认证，通常两个都要填')
  }
  if (/[A-Z]/.test(form.tag ?? '')) {
    out.push('出站名建议全小写：内核会把 outbounds 里的名字转成小写，'
      + '规则里写成大写可能对不上')
  }
  return out
}

/* ------------------------------------------------------------------ 加规则表单 */
export interface MatchHelp {
  value: string
  label: string
  what: string
  example: string
}

/** 四种匹配器的中文说明（与后端 `hy2.RULE_MATCH_LABEL` 同一份文案）。 */
export const RULE_MATCH_HELP: MatchHelp[] = [
  { value: 'domain', label: 'domain（域名后缀）', what: '按域名后缀匹配，子域也算命中', example: 'gpt.com → 命中 gpt.com 与 api.gpt.com' },
  { value: 'keyword', label: 'keyword（关键词包含）', what: '域名/地址里包含这段字面文本就命中', example: 'openai → 命中 api.openai.com、openai.org' },
  { value: 'ip', label: 'ip（IP / 网段）', what: '按目标 IP 或 CIDR 网段匹配（不做域名解析）', example: '10.0.0.0/8 或 1.2.3.4' },
  { value: 'regexp', label: 'regexp（正则）', what: '写 Go 正则，最灵活也最容易写错（内核加载时才报错）', example: '^ads\\.(x|y)$' },
]

export function matchHelp(match: string): MatchHelp {
  return RULE_MATCH_HELP.find((m) => m.value === match)
    ?? { value: match, label: match, what: '未知匹配方式', example: '' }
}

export interface RuleForm {
  match: string
  value: string
  outbound: string
}

/** 加规则表单的整体校验：与后端 `hy2.validate_rule()` 同一套规则。 */
export function checkRuleForm(form: RuleForm): string[] {
  const out: string[] = []
  if (!RULE_MATCH_HELP.some((m) => m.value === form.match)) {
    out.push(`匹配方式只支持 ${RULE_MATCH_HELP.map((m) => m.value).join(' / ')}`)
  }
  const value = (form.value ?? '').trim()
  if (!value) out.push('匹配值（value）必须填，例如 gpt.com')
  else if (/[\r\n]/.test(value)) out.push('匹配值不能含换行')
  const ob = checkTag(form.outbound, { allowBuiltin: true, what: '出口' })
  if (!ob.ok) out.push(ob.reason)
  return out
}

/** 这条规则写进 yaml 以后长什么样（内核写的是 `出口(匹配器:值)`）。
 *  只用于界面预览——真正写文件的是内核，PCC 不拼配置。 */
export function buildRuleText(form: RuleForm): string {
  const ob = (form.outbound ?? '').trim()
  const v = (form.value ?? '').trim()
  const m = (form.match ?? '').trim()
  if (!ob || !m || !v) return ''
  return `${ob}(${m}:${v})`
}

/** 出口选项：内建 direct / reject + 当前节点的出站清单（顺序与内核一致，第一项是默认出口）。 */
export function outboundOptions(current: string[], extraBuiltin: string[] = RULE_BUILTIN): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const name of [...extraBuiltin, ...(current ?? [])]) {
    const t = (name ?? '').trim()
    if (!t || seen.has(t)) continue
    seen.add(t)
    out.push(t)
  }
  return out
}

/** 删除规则时的字段校验：`index`（从 1 开始）与整条规则文本二选一。 */
export function checkRuleDelete(fields: { index?: string; value?: string }): string[] {
  const out: string[] = []
  const index = (fields.index ?? '').trim()
  const value = (fields.value ?? '').trim()
  if (!!index === !!value) out.push('规则编号（index）与规则文本（value）必须且只能给一个')
  if (index && (!/^\d{1,6}$/.test(index) || Number(index) < 1)) {
    out.push(`规则编号必须是 ≥1 的整数（从 1 开始）：${index}`)
  }
  return out
}
