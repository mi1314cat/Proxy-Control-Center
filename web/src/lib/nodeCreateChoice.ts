/** 「添加 / 创建节点」该点哪一条：**纯逻辑**，没有 React、没有网络。
 *
 *  用户视角走查 P1-4（RN 2026-12-10）：
 *    xray 工作区点「添加节点」，弹出来的却是「批量创建 Xray 节点」参数弹窗
 *    （协议枚举是显示名，连 reality 都没有），真正的单节点入口
 *    `node.create.machine` 反而永远点不到。
 *
 *  口径与后端 `_dispatch_node_delete` 的"优先非交互"是**同一条**：
 *    1. 非交互优先（交互式的动作点下去只会进控制台，不是"在网页里建一个"）；
 *    2. 单节点优先（`node.create.machine` > 同族 `.machine` > 精确 `node.create`）；
 *    3. 批量（`*batch*`）只在没有单节点入口时才用；
 *    4. 能力不满足（`supported === false`）的排在最后：它是"明确不可用"的备份。
 *
 *  「交互式」由 `/api/pty/actions` 与后端 `exec_kind` 两处任一命中判定 ——
 *  不按 id 猜（清单里 pty 与 builtin 可以同名不同族）。
 */

/** 参与排序的最小形状（`ActionDef` 的结构子集，方便测试直接喂 manifest 数据）。 */
export interface NodeCreateCandidate {
  id: string
  /** 后端 `to_public()` 的 exec_kind：`pty` = 必须在网页终端里点 */
  exec_kind?: string
  /** 内核能力判定：`false` = 明确不可用（缺入口），只当兜底 */
  supported?: boolean
  params?: Record<string, unknown>
}

export function isInteractiveCandidate(
  a: NodeCreateCandidate, isPty?: (a: NodeCreateCandidate) => boolean): boolean {
  if (a.exec_kind === 'pty') return true
  return Boolean(isPty?.(a))
}

/** 排序键：越小越优先。 */
export function rankNodeCreate(
  a: NodeCreateCandidate, isPty?: (a: NodeCreateCandidate) => boolean,
): [number, number, number, string] {
  const unsupported = a.supported === false ? 1 : 0
  const interactive = isInteractiveCandidate(a, isPty) ? 1 : 0
  let kind = 3
  if (a.id === 'node.create.machine') kind = 0
  else if (/\.machine$/.test(a.id)) kind = 1
  else if (a.id === 'node.create') kind = 2
  else if (/batch/i.test(a.id)) kind = 4
  return [unsupported, interactive, kind, a.id]
}

/** 从候选里挑一条；没有候选返回 `null`（调用方负责说"清单未登记"）。 */
export function pickNodeCreate<T extends NodeCreateCandidate>(
  candidates: readonly T[] | null | undefined,
  isPty?: (a: T) => boolean,
): T | null {
  const list = (candidates ?? []).filter((a) => a && typeof a.id === 'string' && a.id)
  if (!list.length) return null
  return [...list].sort((a, b) => {
    const ka = rankNodeCreate(a, isPty as ((x: NodeCreateCandidate) => boolean) | undefined)
    const kb = rankNodeCreate(b, isPty as ((x: NodeCreateCandidate) => boolean) | undefined)
    return ka[0] - kb[0] || ka[1] - kb[1] || ka[2] - kb[2]
      || ka[3].localeCompare(kb[3])
  })[0]
}
