/** 协议下拉的唯一构造器：项目清单协议 + 当前 schema + 创建动作枚举。
 *
 *  为什么要有这一份：协议页（项目清单）与创建弹窗（动作枚举/schema）各自
 *  拼一份，结果 Xray 少 reality/socks5、Sing-box 少 5 个协议 —— 「能建」的
 *  协议被藏起来。这里只合并、去重、分组，不发明协议、不改默认值。
 *
 *  分组：`protocol` = 项目清单 / schema 真协议；`alias` = 创建动作里的内核
 *  档位名或旧别名（例如 Mihomo 的 vless-ws / tuicv5）。别名单列成组，既能
 *  保留内核接受的写法，也不会和正式协议混在一起让人以为有两个协议。
 */
export type ProtocolChoiceGroup = 'protocol' | 'alias'

export interface ProtocolChoice {
  value: string
  label: string
  group: ProtocolChoiceGroup
}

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
}): ProtocolChoice[] {
  const projectProtocols = (opts.projectProtocols ?? []).map((v) => String(v).trim()).filter(Boolean)
  const schemaProtocols = (opts.schemaProtocols ?? []).map((v) => String(v).trim()).filter(Boolean)
  const actionValues = (opts.actionValues ?? []).map((v) => String(v).trim()).filter(Boolean)
  const explicit = String(opts.explicit ?? '').trim()
  const seen = new Set<string>()
  const choices: ProtocolChoice[] = []
  const push = (value: string, group: ProtocolChoiceGroup) => {
    if (!value || seen.has(value)) return
    seen.add(value)
    choices.push({ value, label: protocolName(value), group })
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
