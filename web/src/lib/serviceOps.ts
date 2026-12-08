/** 「简单操作」的**唯一**前端判定：启动 / 停止 / 重启按钮点下去之后干什么。
 *
 *  用户原话（PCC 2.1 · 2026-12-07）：
 *    "我点击启动，感觉它直接调用了控制台，这种简单操作就尽量给个提示就好，不要去控制台。
 *     可以有个启动动画，但去控制台是多此一举。"
 *
 *  所以这里的规则只有三条：
 *    1. `service.start|stop|restart`（含 `.client`）**永远**走直连接口
 *       `POST /api/kernels/<id>/service`，按钮内联转圈，结果用 toast 说清；
 *    2. 失败 toast 带「查看日志」→ 工作区日志 Tab（`/cores/<id>?tab=logs`），
 *       不把用户丢进控制台；
 *    3. 「原生菜单」是一个**独立**入口（`consoleUrl(menuTarget(...))` 拼出来的
 *       `intent=menu` 直达链接），与启停无关，不许和启停按钮揉在一起
 *       （那是给需要内核原生菜单的人用的）。
 *
 *  这个文件是**无依赖纯 TS**（不 import React / 不 import api），所以
 *  `tests/test_service_ops.py` 里可以直接用 node import 它做真值断言。
 */

export type ServiceOp = 'start' | 'stop' | 'restart'

/** 三个动词的顺序即按钮顺序（与后端 `serviceops.OPS` 一致）。 */
export const SERVICE_OPS: readonly ServiceOp[] = ['start', 'stop', 'restart'] as const

/** 中文动词：按钮文案、toast、二次确认共用。 */
export const SERVICE_OP_LABEL: Record<ServiceOp, string> = {
  start: '启动',
  stop: '停止',
  restart: '重启',
}

/** 进行中文案（按钮内联执行时的 spinner 旁文案）。 */
export const SERVICE_OP_BUSY: Record<ServiceOp, string> = {
  start: '正在启动…',
  stop: '正在停止…',
  restart: '正在重启…',
}

/** `service.start` / `service.stop.client` → `start` / `stop`；不是服务动词返回 null。 */
export function serviceOpOf(actionId: string | null | undefined): ServiceOp | null {
  if (!actionId) return null
  const m = /^service\.(start|stop|restart)(\.client)?$/.exec(actionId)
  return m ? (m[1] as ServiceOp) : null
}

/** 这个动作是不是「简单操作」（启停），要直连而不是开控制台/任务抽屉。 */
export function isServiceOp(actionId: string | null | undefined): boolean {
  return serviceOpOf(actionId) !== null
}

/** 后端 `POST /api/kernels/<id>/service` 的成功/失败负载（失败时是 ApiError.detail）。 */
export interface ServiceOpResult {
  ok: boolean
  project: string
  role: string
  op: ServiceOp
  /** kctl.node | kctl.service | systemctl | none —— 这一条要能在 toast 里说清"走了哪条路" */
  route: string
  reason?: string
  unit?: string
  node?: string
  command?: string
  exit_code?: number | null
  code?: string
  message?: string
  state?: string
  enabled?: boolean | null
  duration_ms?: number
  journal_tail?: string[]
  log_hint?: { tab?: string; unit?: string; path?: string }
}

/** 失败时 toast 里「查看日志」的落点：工作区日志 Tab（带 `?tab=logs`）。 */
export function serviceLogUrl(projectId: string): string {
  return `/cores/${encodeURIComponent(projectId)}?tab=logs`
}

/** 一行摘要：成功说清单元与状态，失败保留内核/系统的原文首行。 */
export function serviceSummary(res: ServiceOpResult | null, err?: unknown): string {
  if (res && res.ok) {
    const unit = res.unit || '服务单元'
    const state = res.state || 'unknown'
    return `${unit} ${state}`.trim()
  }
  const msg = res?.message || (err instanceof Error ? err.message : (err ? String(err) : ''))
  const first = (msg || '').split('\n').map((s) => s.trim()).filter(Boolean)[0] || '未知错误'
  return first.length > 140 ? first.slice(0, 139) + '…' : first
}

/** toast 模型：`kind` 决定颜色，`logLabel` 非空表示要挂「查看日志」链接。 */
export interface ServiceToast {
  kind: 'ok' | 'err'
  msg: string
  logLabel: string
  logUrl: string
}

/** 生成一条 toast（纯函数，测试直接断言文案口径）。
 *
 *  成功：`启动成功 · Sing-box：sing-box.service active（kctl.service）`
 *  失败：`启动失败 · Sing-box：bind failed（kctl.service）` + 「查看日志」
 *
 *  `projectId` 缺省时退回结果里的 `project`（失败负载里一定有）；两处都没有才不给链接
 *  —— 宁可少一个链接，也不给一个 `/cores/` 的死链。
 */
export function serviceToast(
  op: ServiceOp, kernelLabel: string, res: ServiceOpResult | null, err?: unknown,
  projectId = '',
): ServiceToast {
  const verb = SERVICE_OP_LABEL[op]
  const summary = serviceSummary(res, err)
  if (res && res.ok) {
    return {
      kind: 'ok',
      msg: `${verb}成功 · ${kernelLabel}：${summary}（${res.route || 'service'}）`,
      logLabel: '',
      logUrl: '',
    }
  }
  const route = res?.route ? `（${res.route}）` : ''
  const pid = projectId || res?.project || ''
  return {
    kind: 'err',
    msg: `${verb}失败 · ${kernelLabel}：${summary}${route}`,
    logLabel: pid ? '查看日志' : '',
    logUrl: pid ? serviceLogUrl(pid) : '',
  }
}
