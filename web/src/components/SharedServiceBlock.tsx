/** 共享服务：`category=service` 的组件（目前是分享服务 share-service）。
 *
 *  用户原话（2026-12-11）：「这个内核指的是我们的主要的代理内核。那些服务应该叫
 *  **共享服务**。」所以这一块：
 *    * 标题就叫「共享服务」，不叫内核；
 *    * 只列 `category=service` 的行（不占内核区、不进内核计数）；
 *    * 动作是它**自己的**（启动 / 停止 / 重启 / 查看状态 / 更新代码 / 日志），
 *      绝不出现「安装内核」「更新内核」这类文案 —— 那些只属于四个代理内核。
 *
 *  动作一律走 `POST /api/actions`（ActionRunner）—— 用户点哪个才跑哪个，
 *  没有隐式派发，也没有"进页面自动装/自动启"。
 */
import React, { useMemo, useState } from 'react'
import {
  ArrowUpCircle, ChevronRight, Play, RefreshCw, RotateCw, ScrollText, Server, Square,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { fmtTime, type ActionDef, type CoreState, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import { rowsOfCategory } from '../lib/coreCards'
import { Badge, Card, CardHeader, SectionTitle, useToast } from '../components/ui'
import { ActionRunner, TaskDrawer } from './ActionRunner'

/** 共享服务自己的动作面（id 都来自 `manifests/projects/share-service.json`）。 */
export const SERVICE_ACTIONS = {
  start: 'service.start',
  stop: 'service.stop',
  restart: 'service.restart',
  status: 'service.status',
  update: 'core.update_project',
  logs: 'logs.view',
} as const

function runningOf(status: string | null | undefined): boolean {
  return ['active', 'running', 'enabled'].includes(String(status ?? '').toLowerCase())
}

export function SharedServiceBlock({ cores, hostId, onChanged, readOnly = false, onRefresh }: {
  cores: CoreState[]
  hostId?: string | null
  /** 动作跑完后通知父页面重新读快照（不自动做任何事，只是刷新显示）。 */
  onChanged?: () => void
  /** 只读摘要：用于 /cores（控制面唯一在 /sharing）。 */
  readOnly?: boolean
  /** 只刷新状态读数，不执行动作。 */
  onRefresh?: () => void
}) {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const proj = useMemo(
    () => (projects as ProjectDef[]).find((p) => p.id === 'share-service') ?? null,
    [projects])
  /** 只取**本机、服务端**的 category=service 行：共享服务没有客户端角色。 */
  const rows = useMemo(
    () => rowsOfCategory(cores, 'service', 'server', hostId), [cores, hostId])
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)

  const action = (id: string): ActionDef | null =>
    (proj?.actions ?? []).find((a) => a.id === id) ?? null

  /** 有该动作才给按钮：清单没声明就如实不给（而不是点了才 404）。 */
  const open = (id: string) => {
    const a = action(id)
    if (!a) {
      push('err', `清单里没有登记这个动作：${id}`)
      return
    }
    setRunner(a)
  }

  const count = rows.length || (proj ? 1 : 0)

  return (
    <section id="shared-service" className="space-y-3">
      <SectionTitle
        help={{ what: '共享服务是 PCC 自己的独立服务（当前是分享服务）：没有节点、没有协议，不属于代理内核。' }}>
        共享服务
      </SectionTitle>
      <Card>
        <CardHeader
          title={`共享服务（${count}）`}
          icon={<Server size={13} />}
          dense
          subtitle={readOnly
            ? '只读摘要：启停/更新/日志在「分享服务」页'
            : '独立服务，不是代理内核：不产生节点、不改代理配置'}
          right={onRefresh ? (
            <button className="btn-ghost btn-sm" onClick={() => onRefresh()}
              title="重新读取共享服务状态（只读）">
              <RefreshCw size={12} /> 刷新
            </button>
          ) : null}
        />
        {rows.length === 0 ? (
          <div className="px-4 py-3 text-[11.5px] leading-relaxed text-muted">
            {proj
              ? <>本机还没检测到共享服务。清单没有登记安装动作，所以这里<b>不提供</b>安装按钮（不伪造）；请按 Share-Service 项目自己的安装说明安装（服务单元 proxy-share-service.service），装完点刷新。
                {readOnly && (
                  <Link to="/sharing" className="ml-1 inline-flex items-center gap-1 font-medium text-accent-ink">
                    查看分享服务 <ChevronRight size={12} />
                  </Link>
                )}
              </>
              : '清单里没有共享服务项目（manifests/projects/share-service.json）。'}
          </div>
        ) : (
          <div className="divide-y divide-line">
            {rows.map((row) => {
              const running = runningOf(row.service_status)
              return (
                <div key={`${row.host_id}-${row.role}`} className="px-4 py-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13px] font-semibold">共享服务</span>
                    <span className="font-mono text-[10px] text-faint">share-service</span>
                    <Badge tone="info">{row.category_label || '共享服务'}</Badge>
                    <Badge tone={row.installed ? (running ? 'ok' : 'neutral') : 'warn'} dot>
                      {row.installed ? (running ? '运行中' : '已停止') : '未安装'}
                    </Badge>
                    {row.project_version && (
                      <span className="text-[10.5px] text-faint">版本 {row.project_version}</span>
                    )}
                  </div>
                  <div className="mt-1 grid gap-x-3 gap-y-0.5 text-[11px] text-muted sm:grid-cols-3">
                    <div>服务单元：<span className="font-mono text-[10.5px]">{row.unit || row.service_name || '—'}</span></div>
                    <div>服务状态：{row.service_status || '—'}</div>
                    <div>上次清点：{row.last_check ? fmtTime(row.last_check) : '未清点'}</div>
                  </div>
                  {row.last_error && (
                    <div className="mt-1 rounded-md border border-danger/25 bg-danger-soft px-2 py-1 text-[10.5px] leading-relaxed text-danger">
                      {row.last_error}
                    </div>
                  )}
                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    {readOnly ? (
                      <Link to="/sharing" className="btn-outline btn-sm">
                        打开分享服务（启停 / 更新 / 日志） <ChevronRight size={11} />
                      </Link>
                    ) : (
                      <>
                        <button className="btn-outline btn-sm" disabled={!action(SERVICE_ACTIONS.start)}
                          onClick={() => open(SERVICE_ACTIONS.start)} title="启动共享服务（它自己的服务单元）">
                          <Play size={11} /> 启动
                        </button>
                        <button className="btn-outline btn-sm" disabled={!action(SERVICE_ACTIONS.stop)}
                          onClick={() => open(SERVICE_ACTIONS.stop)} title="停止共享服务">
                          <Square size={11} /> 停止
                        </button>
                        <button className="btn-ghost btn-sm" disabled={!action(SERVICE_ACTIONS.restart)}
                          onClick={() => open(SERVICE_ACTIONS.restart)} title="重启共享服务">
                          <RotateCw size={11} /> 重启
                        </button>
                        <button className="btn-ghost btn-sm" disabled={!action(SERVICE_ACTIONS.status)}
                          onClick={() => open(SERVICE_ACTIONS.status)} title="读取共享服务自己的健康检查">
                          <RefreshCw size={11} /> 查看状态
                        </button>
                        <button className="btn-ghost btn-sm" disabled={!action(SERVICE_ACTIONS.update)}
                          onClick={() => open(SERVICE_ACTIONS.update)}
                          title="更新共享服务代码（install.sh upgrade；记录与 token 不动）">
                          <ArrowUpCircle size={11} /> 更新
                        </button>
                        <button className="btn-ghost btn-sm" disabled={!action(SERVICE_ACTIONS.logs)}
                          onClick={() => open(SERVICE_ACTIONS.logs)} title="查看共享服务日志">
                          <ScrollText size={11} /> 日志
                        </button>
                      </>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </Card>

      {/* 动作弹窗：只有用户点了上面的按钮才会创建任务 */}
      <ActionRunner
        open={Boolean(runner)}
        action={runner}
        projectId="share-service"
        role="server"
        hosts={hosts}
        defaultHostId={hostId ?? undefined}
        onClose={() => setRunner(null)}
        onDispatched={(id) => { setTaskId(id); setRunner(null) }}
      />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)}
        onSettled={() => onChanged?.()} />
    </section>
  )
}
