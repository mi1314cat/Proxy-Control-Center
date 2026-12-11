/** 「节点表变了」的进程内广播（创建 / 删除 / 清点之后）。
 *
 *  为什么需要它（RN 2026-12-10 复验 §6.2，P3）：
 *  部署页「① 装内核」卡片上的 `Xray … 8 节点` 读的是
 *  `/api/hosts/{id}/cores` 里的 `node_count` **快照**；而「② 建节点」成功之后
 *  只 `POST /api/hosts/local/scan`（把 DB 更新了），**没人告诉①那张卡重拉**。
 *  于是刚建完节点，同一页上工作区 Tab 已经 `节点 9`、①却还写 `8 节点`，
 *  用户会以为没建成。
 *
 *  约定（两端各自的责任，避免"都以为对方做了"）：
 *    * 改动方（创建 / 删除 / 清点完成）：先 `POST /api/hosts/local/scan`，
 *      **等它完成**再 `notifyNodesChanged()` —— 订阅方读的是 DB 快照；
 *    * 订阅方（① 那张卡）：收到信号只 `load()`（重拉 cores），不重复扫描。
 *
 *  不依赖 React / DOM 的运行时（只用 window 事件，SSR/测试里没有 window 时静默返回），
 *  所以 node 可以直接 import 它做真值断言。
 */

/** 事件名（唯一真源，订阅与发布都用它）。 */
export const NODES_CHANGED_EVENT = 'pcc:nodes-changed'

/** 广播"节点表变了"。 */
export function notifyNodesChanged(): void {
  if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return
  try {
    window.dispatchEvent(new CustomEvent(NODES_CHANGED_EVENT))
  } catch {
    /* 老浏览器没有 CustomEvent：静默跳过，页面仍可手动刷新 */
  }
}

/** 订阅"节点表变了"，返回取消订阅函数。 */
export function onNodesChanged(handler: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => {}
  }
  const wrapped = () => handler()
  window.addEventListener(NODES_CHANGED_EVENT, wrapped)
  return () => window.removeEventListener(NODES_CHANGED_EVENT, wrapped)
}

/* ------------------------------------------------------------------ cores */
/** 「内核状态（cores）变了」的进程内广播（安装 / 卸载 / 节点增删 / 清点之后）。
 *
 *  审计 ❌-6 (b)（2026-12-11）：卸载 sing-box 成功后 `/api/cores` 仍报
 *  `installed=true / service_status=active`，要手动 scan 才变 —— 因为**没人**
 *  告诉内核页/仪表盘"该重拉了"。与节点表是同一个病，所以用同一套约定：
 *
 *  约定（两端各自的责任，别再"都以为对方做了"）：
 *    * 改动方（安装 / 卸载 / 删节点 / 清点完成）：先让后端把 DB 快照刷新
 *      （后端 `post_action` 已自动 scan），再 `notifyCoresChanged()`；
 *    * 订阅方（内核卡 / 仪表盘 / 部署页）：收到信号只重拉，不重复触发扫描。
 *
 *  事件名与节点事件分开：节点页只关心节点，cores 卡只在"组件状态"可能变时重拉。
 */
export const CORES_CHANGED_EVENT = 'pcc:cores-changed'

/** 广播"内核状态变了"。 */
export function notifyCoresChanged(): void {
  if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return
  try {
    window.dispatchEvent(new CustomEvent(CORES_CHANGED_EVENT))
  } catch {
    /* 老浏览器没有 CustomEvent：静默跳过，页面仍可手动刷新 */
  }
}

/** 订阅"内核状态变了"，返回取消订阅函数。 */
export function onCoresChanged(handler: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => {}
  }
  const wrapped = () => handler()
  window.addEventListener(CORES_CHANGED_EVENT, wrapped)
  return () => window.removeEventListener(CORES_CHANGED_EVENT, wrapped)
}

/** 破坏性动作（装/卸内核、删节点）之后：两张表一起失效。
 *  **一个入口**，避免调用方漏掉其中一个（P1 的要求：统一失效与重拉）。 */
export function notifyInventoryChanged(): void {
  notifyCoresChanged()
  notifyNodesChanged()
}
