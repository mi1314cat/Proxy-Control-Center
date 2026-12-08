/** 打开控制台的**唯一** URL 拼装处 + 「这个创建动作该走表单还是控制台」的唯一判定处。
 *
 *  为什么单独一个模块（而不是在页面里各写一份）：
 *   1. 用户反馈的老问题：从内核工作区点「创建 / 安装 / 面板」，控制台打开后还要自己选
 *      主机 / 项目 / 角色 / 菜单 —— 根因是 URL 里少了 `intent=menu`，`NodeConsole`
 *      只能退回普通模式。拼 URL 的地方过去有 3 处（KernelWorkspace.runAction、
 *      工作区页头的「进入原生菜单」、KernelInstall 的安装跳转），三处各写一份必然漂移。
 *   2. HY2 的「建节点」有 Web 表单（走 kctl），不能再落进 PTY 菜单；`NodesTab` 与
 *      `ProtocolsTab` 都必须走同一份判定，否则又是"改了一处、另一处还是跳控制台"。
 *
 *  这个文件**不 import 任何东西**（纯函数、无 React、无 DOM），所以既可以被页面调用，
 *  也可以被 `tests/` 里的 node 驱动直接跑（见 tests/test_console_nav.py）。
 */

export type ConsoleRole = 'server' | 'client'

export interface ConsoleTarget {
  hostId: string
  projectId: string
  role: ConsoleRole
  /** 指定要附着的 pty 菜单动作；不带则让 NodeConsole 自己选该角色的面板 */
  actionId?: string | null
}

/** `intent=menu` 是直达模式的开关：NodeConsole 见到它就不再问"服务端还是客户端"。
 *  拼 URL 的地方一律用 `consoleUrl()`，不要手写字符串（测试会钉住这一点）。 */
export const CONSOLE_INTENT_MENU = 'menu'

/** 拼 `/console?…&intent=menu`。
 *
 *  - `intent=menu` **永远带上**：从内核工作区过去的每一条路都是"我已经知道是哪个内核、
 *    哪个角色"，不该在控制台页再问一次。
 *  - `role` 用入口确定的角色（不是实例角色），否则客户端实例点进去会落到服务端菜单。
 *  - `action` 可选；带上后 NodeConsole 直达并自动附着到该菜单。
 */
export function consoleUrl(t: ConsoleTarget): string {
  const q: string[] = [
    `host=${encodeURIComponent(t.hostId)}`,
    `project=${encodeURIComponent(t.projectId)}`,
    `role=${encodeURIComponent(t.role)}`,
    `intent=${CONSOLE_INTENT_MENU}`,
  ]
  if (t.actionId) q.push(`action=${encodeURIComponent(t.actionId)}`)
  return `/console?${q.join('&')}`
}

/** 节点创建类动作的 id：`node.create`（HY2 面板菜单）及其可能的变体 `node.create.*`。
 *  故意**不**匹配 `node.batch_create`（HY2 里那条是"导出全部节点"，不是建节点）。 */
const NODE_CREATE_RE = /^node\.create(\..*)?$/

export function isNodeCreateAction(actionId: string | null | undefined): boolean {
  return !!actionId && NODE_CREATE_RE.test(actionId)
}

/** 这个「创建」入口要不要改成**切到 Web 表单**（而不是开控制台）。
 *
 *  - 只有 Hysteria2 会命中：它的建节点有一条非交互写入口（`kctl server node create`），
 *    Web 侧已有带默认值与校验的表单（「节点」Tab），比 PTY 菜单更好用。
 *    其它内核的创建动作仍然是原项目自己的交互菜单，必须进控制台。
 *  - `actionId` 为空 = 调用方只知道"用户想加一个节点"，HY2 同样应该给表单。
 */
export function nodeCreateGoesToForm(
  projectId: string,
  actionId: string | null | undefined,
): boolean {
  if (projectId !== 'hysteria2') return false
  if (!actionId) return true
  return isNodeCreateAction(actionId)
}

/** Web 建节点表单所在的 Tab id（HY2 工作区）。
 *
 *  PCC 2.1 起建节点表单跟节点表放在一起（「节点」Tab）：用户原话说
 *  "我发现节点里面没有，而是在『节点与中继』里面有这个东西" —— 建节点属于节点，
 *  不该藏在中继页里。`hy2nodes`（现名「中继与分流」）只剩中继与分流的指路。
 */
export const HY2_NODE_FORM_TAB = 'nodes'

/** 工作区页头「进入原生菜单」的目标：不带 action，让 NodeConsole 选本角色的 `panel.open*`。 */
export function menuTarget(hostId: string, projectId: string, role: ConsoleRole): ConsoleTarget {
  return { hostId, projectId, role }
}

/** pty 动作的直达目标：带上动作 id，NodeConsole 打开即执行该菜单。 */
export function actionTarget(
  hostId: string, projectId: string, role: ConsoleRole, actionId: string,
): ConsoleTarget {
  return { hostId, projectId, role, actionId }
}
