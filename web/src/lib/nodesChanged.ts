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
