/** 协议下拉的唯一构造器：项目清单协议 + 当前 schema + 创建动作枚举。
 *
 *  为什么要有这一份：协议页（项目清单）与创建弹窗（动作枚举/schema）各自
 *  拼一份，结果 Xray 少 reality/socks5、Sing-box 少 5 个协议 —— 「能建」的
 *  协议被藏起来。这里只合并、去重、分组，不发明协议、不改默认值。
 *
 *  分组：`protocol` = 项目清单 / schema / 内核真正接受的正式协议 id（例如
 *  Xray 的 `socks`）；`alias` = 创建动作里的内核档位名或旧别名（例如 Mihomo
 *  的 `vless-ws` / `tuicv5`）。别名单列成组，既能保留内核接受的写法，也不会
 *  和正式协议混在一起让人以为有两个协议。
 *
 *  可用性：`supported` 来自内核 schema 探测。`false` 的项由下拉显式禁用，
 *  而不是假装能建；`undefined` = 还没探测（不误判成不可用）。
 *
 *  归一：`socks5` 与 `socks` 是同一能力的两种写法。同一份清单里内核给出了
 *  `socks` 时把 `socks5` 归一成 `socks`（保留实际能建的 id），不再让用户在两
 *  个选项之间猜。
 */
export type ProtocolChoiceGroup = 'protocol' | 'alias'

export interface ProtocolChoice {
  value: string
  label: string
  group: ProtocolChoiceGroup
  /** 内核 schema 是否提供这个协议；`undefined` = 尚未探测/无法判断。 */
  supported?: boolean
}

/** `useProtocolSupport` 的返回形状（结构兼容，避免两处各定义一份）。 */
export interface ProtocolSupport {
  supported: boolean
  reason?: string
}

export type ProtocolSupportMap = Record<string, ProtocolSupport | undefined>

const PROTOCOL_LABELS: Record<string, string> = {
  vless: 'VLESS',
  vmess: 'VMess',
  trojan: 'Trojan',
  shadowsocks: 'Shadowsocks',
  hysteria2: 'Hysteria2',
  reality: 'Reality',
  socks: 'SOCKS',
  socks5: 'SOCKS5',
  http: 'HTTP',
  anytls: 'AnyTLS',
  snell: 'Snell',
  tuic: 'TUIC',
  mieru: 'Mieru',
  sudoku: 'Sudoku',
  shadowtls: 'ShadowTLS',
  naive: 'Naive',
}

const PROTOCOL_HINTS: Record<string, string> = {
  reality: 'Reality 安全层',
  'vless-ws': 'VLESS · WebSocket 档位',
  tuicv5: 'TUIC v5 档位',
}

/** 同一能力的两种 id：同一份清单里出现内核真正接受的写法时归一。 */
const PROTOCOL_SYNONYMS: Record<string, string> = {
  socks5: 'socks',
}

/** 内核档位名 → 它对应的正式协议 id（用于默认值与探测去重）。 */
const PROTOCOL_ALIAS_BASE: Record<string, string> = {
  'vless-ws': 'vless',
  tuicv5: 'tuic',
}

const FORMAL_PROTOCOL_IDS = new Set(Object.keys(PROTOCOL_LABELS))

function asList(values: string[] | null | undefined): string[] {
  return (values ?? []).map((v) => String(v ?? '').trim()).filter(Boolean)
}

/** 把 `socks5` 这类同义写法归一到同一份清单里内核实际接受的 id。
 *
 *  只有 `known` 里确实有目标 id 时才归一；否则保留内核自己声明的写法（避免把
 *  只支持 `socks5` 的内核改成不存在的 `socks`）。不传 `known` 时按同义表归一。
 */
export function canonicalProtocolId(value: string, known?: Iterable<string>): string {
  const v = String(value ?? '').trim()
  if (!v) return ''
  const target = PROTOCOL_SYNONYMS[v]
  if (!target) return v
  if (!known) return target
  const names = known instanceof Set ? known : new Set(known)
  return names.has(target) ? target : v
}

/** 内核档位名对应的正式协议 id（`vless-ws` → `vless`、`tuicv5` → `tuic`）。 */
export function protocolBaseId(value: string): string {
  const v = String(value ?? '').trim()
  if (!v) return ''
  return PROTOCOL_ALIAS_BASE[v] ?? v
}

export function protocolName(id: string): string {
  const v = String(id || '').trim()
  return PROTOCOL_LABELS[v] ?? v
}

/** 用户可见的协议名：标准名 + 原 id，避免只看到缩写不知道填什么。 */
export function protocolDisplay(id: string): string {
  const v = String(id || '').trim()
  const name = protocolName(v)
  return name && name !== v ? `${name}（${v}）` : v
}

export function protocolOptionLabel(choice: ProtocolChoice, hint?: string): string {
  const alias = choice.group === 'alias'
  const base = alias
    ? `${protocolName(choice.value)}（${choice.value}）`
    : protocolDisplay(choice.value)
  const extra = hint || (alias ? '内核档位 / 别名' : PROTOCOL_HINTS[choice.value] || '')
  return extra ? `${base} · ${extra}` : base
}

export function buildProtocolChoices(opts: {
  projectProtocols?: string[]
  actionValues?: string[]
  schemaProtocols?: string[]
  explicit?: string
  support?: ProtocolSupportMap
}): ProtocolChoice[] {
  const rawProject = asList(opts.projectProtocols)
  const rawSchema = asList(opts.schemaProtocols)
  const rawAction = asList(opts.actionValues)
  const allRaw = new Set([...rawProject, ...rawSchema, ...rawAction])
  const canon = (v: string) => canonicalProtocolId(v, allRaw)
  const projectProtocols = rawProject.map(canon).filter(Boolean)
  const schemaProtocols = rawSchema.map(canon).filter(Boolean)
  const actionValues = rawAction.map(canon).filter(Boolean)
  const explicit = canon(String(opts.explicit ?? '').trim())

  const formal = new Set([...projectProtocols, ...schemaProtocols])
  /** 内核在动作枚举 / 字段表里明确列出的 id 视为可用；别名也说明其正式协议可用。 */
  const implicitSupported = new Set<string>()
  for (const p of [...schemaProtocols, ...actionValues]) {
    if (!p) continue
    implicitSupported.add(p)
    const base = protocolBaseId(p)
    if (base) implicitSupported.add(base)
  }
  const supportOf = (value: string): boolean | undefined => {
    const doc = opts.support?.[value]
    if (doc) return doc.supported !== false
    if (implicitSupported.has(value)) return true
    return undefined
  }

  const seen = new Set<string>()
  const choices: ProtocolChoice[] = []
  const push = (value: string, group: ProtocolChoiceGroup) => {
    if (!value || seen.has(value)) return
    seen.add(value)
    // 动作枚举里的正式协议 id（例如 Xray 的 socks）归入正式协议组。
    const g: ProtocolChoiceGroup =
      group === 'alias' && (formal.has(value) || FORMAL_PROTOCOL_IDS.has(value))
        ? 'protocol'
        : group
    choices.push({ value, label: protocolName(value), group: g, supported: supportOf(value) })
  }
  // 正式协议在前：项目清单是「这个内核支持什么」的真源，schema 只补缺。
  for (const p of projectProtocols) push(p, 'protocol')
  for (const p of schemaProtocols) push(p, 'protocol')
  // 当前显式协议必须显示为当前值（例如从协议页点 reality）。
  if (explicit) push(explicit, projectProtocols.includes(explicit) || schemaProtocols.includes(explicit)
    ? 'protocol' : 'alias')
  for (const p of actionValues) push(p, 'alias')
  return choices
}

/** 需要探测内核 schema 的协议：项目清单里出现、但动作/schema 还没证明可用的。
 *
 *  同义写法先归一（Xray 的 `socks5` 不单独探测：动作枚举已给出可建的 `socks`），
 *  别名也先把对应正式协议算作已覆盖（Mihomo 的 `vless-ws` 覆盖 `vless`）。
 */
export function protocolsToProbe(projectProtocols: string[],
                                 knownProtocols: string[]): string[] {
  const rawProject = asList(projectProtocols)
  const rawKnown = asList(knownProtocols)
  if (!rawProject.length) return []
  const allRaw = new Set([...rawProject, ...rawKnown])
  const known = new Set<string>()
  for (const p of rawKnown) {
    const c = canonicalProtocolId(p, allRaw)
    if (!c) continue
    known.add(c)
    const base = protocolBaseId(c)
    if (base) known.add(base)
  }
  const out: string[] = []
  const seen = new Set<string>()
  for (const p of rawProject) {
    const c = canonicalProtocolId(p, allRaw)
    if (!c || known.has(c) || seen.has(c)) continue
    seen.add(c)
    out.push(c)
  }
  return out
}

/** 选一个真正可选中的默认协议。`preferred` 是内核动作的默认值或显式请求。
 *
 *  * 显式/默认值若是一个内核档位别名，而对应正式协议也可选，优先正式协议
 *    （Mihomo 默认 `vless-ws` → `vless`）；
 *  * `supported === false` 的项绝不作为默认值；
 *  * 都没有时回落到第一个可选的正式协议。
 */
export function pickDefaultProtocol(choices: ProtocolChoice[],
                                    preferred?: string | null): string {
  const list = Array.isArray(choices) ? choices : []
  const selectable = (c: ProtocolChoice | undefined): c is ProtocolChoice =>
    Boolean(c) && c!.supported !== false
  const byValue = new Map(list.map((c) => [c.value, c]))
  const pref = canonicalProtocolId(String(preferred ?? '').trim())
  if (pref) {
    const base = protocolBaseId(pref)
    const order = base && base !== pref ? [base, pref] : [pref]
    for (const cand of order) {
      const hit = byValue.get(cand)
      if (selectable(hit)) return hit.value
    }
  }
  const formal = list.find((c) => c.group === 'protocol' && selectable(c))
  if (formal) return formal.value
  const any = list.find((c) => selectable(c))
  return any?.value ?? ''
}

export function groupProtocolChoices(choices: ProtocolChoice[]): {
  group: ProtocolChoiceGroup
  label: string
  items: ProtocolChoice[]
}[] {
  const out: { group: ProtocolChoiceGroup; label: string; items: ProtocolChoice[] }[] = []
  const protocols = choices.filter((c) => c.group === 'protocol')
  const aliases = choices.filter((c) => c.group === 'alias')
  if (protocols.length) out.push({ group: 'protocol', label: '协议', items: protocols })
  if (aliases.length) out.push({ group: 'alias', label: '内核档位 / 别名', items: aliases })
  return out
}
