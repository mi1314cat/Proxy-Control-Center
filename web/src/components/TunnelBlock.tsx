/** 隧道（Argo）：`category=tunnel` 的组件 —— **单独一块，按需启用**。
 *
 *  用户原话（2026-12-11）：「Argo 也是单独的功能，我想要用的时候我才会用。」
 *  所以这里三条硬规则：
 *    1. 只列 `category=tunnel` 的行，**绝不占内核区空间**、不进内核计数；
 *    2. 未安装时只显示一行「未安装（需要时再装）」+ 一个安装按钮，
 *       不画空卡片、不显示内核式字段；
 *    3. **不自动安装**：安装动作只挂在按钮的 onClick 上（ActionRunner 派发），
 *       本文件里没有 useEffect 派发、也没有任何 `api.post` —— 用户不点就不装。
 *
 *  文案：「隧道」；Argo 一律叫隧道，不叫内核。
 */
import React, { useMemo, useState } from 'react'
import {
  ArrowUpCircle, ChevronRight, Cloud, Play, RefreshCw, RotateCw, Square,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { fmtTime, type ActionDef, type CoreState, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import { rowsOfCategory } from '../lib/coreCards'
import { Badge, Card, CardHeader, SectionTitle } from '../components/ui'
import { ActionRunner, TaskDrawer } from './ActionRunner'

/** Argo 自己的动作面（id 都来自 `manifests/projects/argo.json`）。 */
export const TUNNEL_ACTIONS = {
  install: 'argo.install',
  uninstall: 'argo.uninstall',
  start: 'tunnel.start',
  stop: 'tunnel.stop',
  restart: 'tunnel.restart',
  sync: 'tunnel.sync',
  status: 'tunnel.status',
  domain: 'tunnel.domain',
} as const

function runningOf(status: string | null | undefined): boolean {
  return ['active', 'running', 'enabled'].includes(String(status ?? '').toLowerCase())
}

export function TunnelBlock({ cores, hostId, onChanged, readOnly = false }: {
  cores: CoreState[]
  hostId?: string | null
  onChanged?: () => void
  /** 只读摘要：用于 /cores（控制面唯一在 /cores/argo）。 */
  readOnly?: boolean
}) {
  const { projects, hosts } = useStore()
  const proj = useMemo(
    () => (projects as ProjectDef[]).find((p) => p.id === 'argo') ?? null,
    [projects])
  /** 只取**本机、服务端**的 category=tunnel 行（隧道只有服务端角色）。 */
  const rows = useMemo(
    () => rowsOfCategory(cores, 'tunnel', 'server', hostId), [cores, hostId])
  const row = rows[0]
  const installed = Boolean(row?.installed)
  const running = runningOf(row?.service_status)
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)

  const action = (id: string): ActionDef | null =>
    (proj?.actions ?? []).find((a) => a.id === id) ?? null

  /** 安装**只**在用户点按钮时发生（没有任何自动 dispatch）。 */
  const onInstall = () => {
    const a = action(TUNNEL_ACTIONS.install)
    if (a) setRunner(a)
  }
  /** 其它动作同理：点一下 → 打开动作弹窗 → 用户确认后才创建任务。 */
  const onAction = (id: string) => {
    const a = action(id)
    if (a) setRunner(a)
  }

  return (
    <section id="tunnel" className="space-y-3">
      <SectionTitle
        /* 这里也给**工作区**入口：Argo 有专属页面，终端只是逃生门。 */
        right={<Link to="/cores/argo" className="btn-ghost btn-sm">进入工作区 <ChevronRight size={13} /></Link>}
        help={{ what: 'Argo 隧道给本机加一条公网入口。它不是代理内核：装它不会生成任何节点，也不参与内核计数。默认不装，需要时再装。' }}>
        隧道（Argo）——按需启用
      </SectionTitle>

      {!installed ? (
        /* 未安装：**只有一行**（+ 安装按钮），不占内核区空间、不自动安装。 */
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-dashed border-line bg-elevated px-3 py-2 text-[11.5px]">
          <Cloud size={12} className="shrink-0 text-faint" />
          <span className="text-muted">未安装（需要时再装）</span>
          <span className="text-faint">隧道不是代理内核：装它不会生成任何节点</span>
          {readOnly ? (
            <Link to="/cores/argo" className="btn-outline btn-sm ml-auto">
              去隧道工作区 <ChevronRight size={12} />
            </Link>
          ) : (
            <button className="btn-outline btn-sm ml-auto" onClick={onInstall}
              disabled={!action(TUNNEL_ACTIONS.install)}
              title="按需安装 Argo 隧道（不会自动安装；装完默认不启动）">
              安装（按需）
            </button>
          )}
        </div>
      ) : (
        <Card>
          <CardHeader
            title="隧道（Argo）"
            icon={<Cloud size={13} />}
            dense
            subtitle="一条公网入口；不是代理内核，不产生节点"
            right={
              <Badge tone={running ? 'ok' : 'neutral'} dot>
                {running ? '运行中' : '已停止'}
              </Badge>
            }
          />
          <div className="grid gap-x-3 gap-y-1 px-4 py-3 text-[11px] sm:grid-cols-4">
            <div>
              <div className="text-faint">域名</div>
              <div className="truncate font-mono text-[10.5px]" title={row?.domain || '—'}>
                {row?.domain || '域名未出'}
              </div>
            </div>
            <div>
              <div className="text-faint">服务单元</div>
              <div className="truncate font-mono text-[10.5px]">{row?.unit || row?.service_name || '—'}</div>
            </div>
            <div>
              <div className="text-faint">服务状态</div>
              <div>{row?.service_status || '—'}</div>
            </div>
            <div>
              <div className="text-faint">上次清点</div>
              <div>{row?.last_check ? fmtTime(row.last_check) : '未清点'}</div>
            </div>
          </div>
          {row?.last_error && (
            <div className="mx-4 mb-2 rounded-md border border-danger/25 bg-danger-soft px-2 py-1 text-[10.5px] leading-relaxed text-danger">
              {row.last_error}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-1.5 px-4 pb-3">
            {readOnly ? (
              <Link to="/cores/argo" className="btn-outline btn-sm">
                在隧道工作区管理（启停 / 域名 / 挂载） <ChevronRight size={12} />
              </Link>
            ) : (
              <>
                <button className="btn-outline btn-sm" disabled={!action(TUNNEL_ACTIONS.start)}
                  onClick={() => onAction(TUNNEL_ACTIONS.start)} title="启动隧道（会短暂断流）">
                  <Play size={11} /> 启动隧道
                </button>
                <button className="btn-outline btn-sm" disabled={!action(TUNNEL_ACTIONS.stop)}
                  onClick={() => onAction(TUNNEL_ACTIONS.stop)} title="停止隧道（幂等）">
                  <Square size={11} /> 停止
                </button>
                <button className="btn-ghost btn-sm" disabled={!action(TUNNEL_ACTIONS.restart)}
                  onClick={() => onAction(TUNNEL_ACTIONS.restart)} title="重启隧道（quick 隧道会换域名）">
                  <RotateCw size={11} /> 重启
                </button>
                <button className="btn-ghost btn-sm" disabled={!action(TUNNEL_ACTIONS.sync)}
                  onClick={() => onAction(TUNNEL_ACTIONS.sync)} title="把当前域名同步进订阅">
                  <RefreshCw size={11} /> 同步域名
                </button>
                <button className="btn-ghost btn-sm" disabled={!action(TUNNEL_ACTIONS.status)}
                  onClick={() => onAction(TUNNEL_ACTIONS.status)} title="读取隧道状态">
                  <RefreshCw size={11} /> 查看状态
                </button>
                <button className="btn-ghost btn-sm" disabled={!action(TUNNEL_ACTIONS.uninstall)}
                  onClick={() => onAction(TUNNEL_ACTIONS.uninstall)} title="卸载隧道（不删配置与状态，可勾选 purge）">
                  <ArrowUpCircle size={11} /> 卸载
                </button>
              </>
            )}
          </div>
        </Card>
      )}

      {/* 动作弹窗：只有用户点了按钮才会创建任务（不存在隐式派发） */}
      <ActionRunner
        open={Boolean(runner)}
        action={runner}
        projectId="argo"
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
