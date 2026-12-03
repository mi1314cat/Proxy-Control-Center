import React, { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { CheckCircle2, CircleSlash, Download, RefreshCw, ServerCog, TerminalSquare } from 'lucide-react'
import { api, fmtTime, KERNEL_LABEL, type ActionDef, type CoreState, type Host, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, ProjectMark, Spinner, StatusPill, useToast } from '../components/ui'
import { ActionRunner, TaskDrawer } from './ActionRunner'

/** 三个完整管理内核；HY2 不在安装面板内（用户自行 SSH 管理，未安装则不显示） */
const MANAGED = ['xray', 'mihomo', 'sing-box'] as const

interface Row {
  kernel: string
  installed: boolean
  version: string
  status: string
  nodeCount: number
  lastCheck: number | null
  action: ActionDef | null
  actionId: string
}

function terminalState(s: string): boolean {
  return ['succeeded', 'failed', 'cancelled', 'timeout'].includes((s || '').toLowerCase())
}

/** 轮询任务直到终态。安装脚本可能要几分钟，所以超时放宽到 20 分钟。 */
async function waitTask(taskId: string, onState?: (s: string, progress?: number) => void): Promise<string> {
  const deadline = Date.now() + 20 * 60 * 1000
  for (;;) {
    try {
      const t = await api.get<{ state: string; progress?: number }>(`/api/tasks/${taskId}`)
      onState?.(t.state, t.progress)
      if (terminalState(t.state)) return t.state
    } catch { /* 忽略瞬时错误继续等 */ }
    if (Date.now() > deadline) return 'timeout'
    await new Promise((r) => setTimeout(r, 1500))
  }
}

export function KernelInstallPanel({ compact }: { compact?: boolean }) {
  const { role, projects, hosts, refreshProjects } = useStore()
  const { push } = useToast()
  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  const localHost = useMemo(() => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])

  const [rows, setRows] = useState<Row[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [runner, setRunner] = useState<ActionDef | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const cs = await api.get<{ cores: CoreState[] }>(
        `/api/hosts/${localHost?.id ?? 'local'}/cores`).catch(() => ({ cores: [] as CoreState[] }))
      const byKernel = new Map<string, CoreState>()
      for (const c of cs.cores ?? []) if (c.role === currentRole) byKernel.set(c.project_id, c)

      const list: Row[] = MANAGED.map((k) => {
        const proj = (projects as ProjectDef[]).find((p) => p.id === k)
        const core = byKernel.get(k)
        const wantId = `core.install.${currentRole}`
        const want = (proj?.actions ?? []).find((a) => a.id === wantId)
          ?? (proj?.actions ?? []).find((a) => a.id.includes('install') && a.role === currentRole)
          ?? null
        return {
          kernel: k,
          installed: Boolean(core?.installed),
          version: core?.project_version || '',
          status: core?.service_status || '',
          nodeCount: core?.node_count ?? 0,
          lastCheck: core?.last_check ?? null,
          action: want,
          actionId: want?.id ?? '',
        }
      })
      setRows(list)
    } finally {
      setLoading(false)
    }
  }, [currentRole, localHost, projects])

  useEffect(() => { void load() }, [load])

  const missing = rows.filter((r) => !r.installed && r.action)

  const installOne = async (r: Row): Promise<boolean> => {
    if (!r.action || !localHost) { push('err', '该项目没有登记安装动作'); return false }
    // 有参数 -> 用表单；无参数（原生交互脚本）-> 直接派发，进度看任务抽屉
    if (r.action.params && Object.keys(r.action.params).length > 0) {
      setRunner(r.action)
      return false
    }
    setBusy(r.kernel)
    try {
      const res = await api.post<{ task_id: string }>('/api/actions', {
        host_id: localHost.id,
        project_id: r.kernel,
        action_id: r.actionId,
        role: currentRole,
        params: {},
        title: r.action.title,
      })
      setTaskId(res.task_id)
      const st = await waitTask(res.task_id)
      const ok = st === 'succeeded'
      push(ok ? 'ok' : 'err', `${KERNEL_LABEL[r.kernel]} 安装${ok ? '完成' : `结束（${st}）`}`)
      return ok
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
      return false
    } finally {
      setBusy(null)
    }
  }

  const installAll = async () => {
    if (!missing.length) { push('info', '没有缺失的内核'); return }
    push('info', `开始依次安装 ${missing.length} 个内核…`)
    for (const r of missing) {
      const ok = await installOne(r)
      if (!ok && r.action && Object.keys(r.action.params ?? {}).length > 0) break // 需要人工填表
      await load()
    }
    await Promise.all([load(), refreshProjects()])
  }

  if (loading) {
    return <div className="flex h-24 items-center justify-center gap-2 text-[12.5px] text-muted"><Spinner /> 读取安装状态…</div>
  }

  const allInstalled = rows.every((r) => r.installed)

  return (
    <>
      <Card>
        <CardHeader
          title="内核与服务安装"
          icon={<ServerCog size={13} />}
          dense={compact}
          subtitle={allInstalled
            ? '三个内核都已安装'
            : `缺少 ${rows.filter((r) => !r.installed).length} 个内核；安装调用的是各项目自己的安装脚本`}
          right={
            <div className="flex items-center gap-1.5">
              <button className="btn-ghost btn-sm" onClick={() => void load()}>
                <RefreshCw size={12} /> 刷新
              </button>
              <button className="btn-primary btn-sm" onClick={() => void installAll()}
                disabled={!!busy || missing.length === 0}>
                {busy ? <Spinner /> : <Download size={13} />} 一键安装缺失（{missing.length}）
              </button>
            </div>
          }
        />
        <div className="divide-y divide-line">
          {rows.map((r) => (
            <div key={r.kernel} className="flex flex-wrap items-center gap-3 px-4 py-2.5">
              <ProjectMark projectId={r.kernel} name={KERNEL_LABEL[r.kernel]} size="sm" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[r.kernel]}</span>
                  {r.installed
                    ? <StatusPill state={r.status} />
                    : <Badge tone="warn">未安装</Badge>}
                </div>
                <div className="mt-0.5 truncate text-[10.5px] text-faint">
                  {r.installed
                    ? `${r.version || '版本未知'} · ${r.nodeCount} 节点${r.lastCheck ? ' · ' + fmtTime(r.lastCheck) : ''}`
                    : (r.action ? `安装入口：${r.action.title}` : '该项目未登记安装动作')}
                </div>
              </div>
              {r.installed ? (
                <CheckCircle2 size={15} className="text-ok" />
              ) : r.action ? (
                <button className="btn-outline btn-sm" disabled={!!busy}
                  onClick={() => void installOne(r)}>
                  {busy === r.kernel ? <Spinner /> : <Download size={12} />} 安装
                </button>
              ) : (
                <span className="flex items-center gap-1 text-[11px] text-faint">
                  <CircleSlash size={12} /> 无入口
                </span>
              )}
            </div>
          ))}
        </div>
        <div className="flex items-start gap-1.5 border-t border-line px-4 py-2 text-[10.5px] leading-relaxed text-faint">
          <TerminalSquare size={11} className="mt-0.5 shrink-0" />
          安装调用各项目自己的安装脚本（部分为交互菜单，会打开原生终端）；PCC 不在本地重新实现安装逻辑。
        </div>
      </Card>

      <ActionRunner
        open={!!runner}
        action={runner}
        projectId={runner ? rows.find((r) => r.actionId === runner.id)?.kernel ?? '' : ''}
        role={currentRole}
        hosts={hosts as Host[]}
        defaultHostId={localHost?.id ?? 'local'}
        onClose={() => setRunner(null)}
        onDispatched={(id) => { setTaskId(id); void load() }}
      />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </>
  )
}

export default KernelInstallPanel
