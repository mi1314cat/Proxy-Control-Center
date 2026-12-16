import { useEffect, useState } from 'react'
import { api } from './api'
import type { NodeSchemaDoc } from './nodeSchema'

export interface ProtocolSupport {
  supported: boolean
  reason: string
}

const cache = new Map<string, ProtocolSupport>()

function key(project: string, proto: string): string {
  return `${project}\u0000${proto}`
}

function snapshot(project: string, protos: string[]): Record<string, ProtocolSupport> {
  const out: Record<string, ProtocolSupport> = {}
  for (const p of protos) {
    const hit = cache.get(key(project, p))
    if (hit) out[p] = hit
  }
  return out
}

/** 只读探测：这个协议在本机内核有没有可用的 schema。
 *
 *  `supported === false` 时协议仍会出现在下拉里（项目清单说它存在），但会
 *  标成「内核 schema 未提供，暂不可建」——不是空白，也不是假装能建。
 *  读取失败不缓存、不标不可建（不知道 ≠ 不支持）。
 */
export function useProtocolSupport(project: string, protos: string[], enabled = true):
  Record<string, ProtocolSupport> {
  const protoKey = protos.join('\u0001')
  const [state, setState] = useState<Record<string, ProtocolSupport>>({})

  useEffect(() => {
    if (!enabled || !project) return
    let alive = true
    const list = protos.filter(Boolean)
    setState((prev) => ({ ...prev, ...snapshot(project, list) }))
    for (const proto of list) {
      if (cache.has(key(project, proto))) continue
      void api.get<NodeSchemaDoc>(
        `/api/node-schema?project=${encodeURIComponent(project)}&proto=${encodeURIComponent(proto)}`)
        .then((doc) => {
          const result: ProtocolSupport = {
            supported: doc.supported !== false,
            reason: doc.reason || '',
          }
          cache.set(key(project, proto), result)
          if (alive) setState((prev) => ({ ...prev, [proto]: result }))
        })
        .catch(() => { /* 读不到不标不可建；用户选中后表单会给出真实错误 */ })
    }
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project, protoKey, enabled])

  return state
}
