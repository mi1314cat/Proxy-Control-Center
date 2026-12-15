import type { NodeClientFormat } from './api'

/** 客户端产物在「本内核格式 / Mihomo 格式」里的角色。
 *
 *  后端 `node_client.py` 现在会带稳定的 `role`；这里对老后端/缺字段的响应做同样的
 *  推断（只看 project/format id/内核标签，不解析内容），保证新旧都能过滤。
 *  不相关的格式（例如 sing-box 的 URI）标记为 extra，主分享界面不展示。 */
export type ShareFormatRole = 'native' | 'mihomo' | 'extra'

export function formatRole(project: string | undefined | null,
  f: NodeClientFormat): ShareFormatRole {
  if (f.role === 'native' || f.role === 'mihomo' || f.role === 'extra') return f.role
  const id = String(f.id || '')
  const label = String(f.label || '').toLowerCase()
  switch (String(project || '')) {
    case 'xray':
      return id === 'uri' ? 'native' : id === 'yaml' ? 'mihomo' : 'extra'
    case 'sing-box':
      return id === 'json' ? 'native' : id === 'yaml' ? 'mihomo' : 'extra'
    case 'mihomo':
      return id === 'yaml' ? 'native' : 'extra'
    case 'hysteria2':
      return label.includes('mihomo') ? 'mihomo' : 'native'
    default:
      return 'extra'
  }
}

/** 主分享界面只展示这两种（顺序按内核产物原来的顺序）。 */
export function visibleFormats(project: string | undefined | null,
  formats: NodeClientFormat[] | undefined | null): NodeClientFormat[] {
  return (formats ?? []).filter((f) => {
    const role = formatRole(project, f)
    return role === 'native' || role === 'mihomo'
  })
}

/** 面向用户的名字：xray 的 URI 叫「本内核（Xray URI）」，不是含糊的「URI」。 */
export function formatDisplayLabel(project: string | undefined | null,
  f: NodeClientFormat): string {
  const role = formatRole(project, f)
  if (role === 'mihomo' || String(project || '') === 'mihomo') return 'Mihomo YAML'
  if (String(project || '') === 'xray') {
    return f.id === 'uri' ? '本内核（Xray URI）' : (f.label || '本内核格式')
  }
  if (String(project || '') === 'sing-box') {
    return f.id === 'json' ? '本内核（Sing-box JSON）' : (f.label || '本内核格式')
  }
  if (String(project || '') === 'hysteria2') return '本内核（Hysteria2 YAML）'
  return f.label || (role === 'native' ? '本内核格式' : 'Mihomo YAML')
}
