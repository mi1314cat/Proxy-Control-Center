import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Boxes, ChevronRight, CircleAlert, RefreshCw } from 'lucide-react'
import { api, fmtTime, STATE_LABEL, type CoreState, type Host, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, EmptyState, ProjectMark, Spinner, useToast } from '../components/ui'

interface CoreRow extends CoreState { host_name?: string; online?: boolean }

/**
 * 内核管理（按角色）。
 *
 * 双角色架构下，一台机器只运行一个角色：Server 机只有服务端内核，Client 机只有客户端内核。
 * 因此这里**不再同时显示"服务端 / 客户端"两套**，也不再显示主机名 ——
 * 用户只需要看到本机这个内核「装没装、跑没跑」。
 */
export default function Cores() {
  const { role, projects, refreshProjects } = useStore()
  const { push } = useToast()
  const [rows, setRows] = useState<CoreRow[]>([])
  const [hosts, setHosts] = useState<Host[]>([])
  const [loading, setLoading] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [err, setErr] = useState('')

  const currentRole = role ?? 'server'

  const load = useCallback(async () => {
    try {
      const [c, h] = await Promise.all([
        api.get<{ cores: CoreRow[] }>('/api/cores'),
        api.get<{ hosts: Host[] }>('/api/hosts'),
      ])
      setRows(c.cores ?? [])
      setHosts(h.hosts ?? [])
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const localHost = useMemo(
    () => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null,
    [hosts],
  )

  const scan = async () => {
    setScanning(true)
    try {
      const id = localHost?.id ?? 'local'
      const r = await api.post<{ cores?: number; nodes?: number }>(`/api/hosts/${id}/scan`)
      push('ok', `扫描完成：内核 ${r.cores ?? 0} 个，节点 ${r.nodes ?? 0} 个`)
      await Promise.all([load(), refreshProjects()])
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setScanning(false)
    }
  }

  const byProject = useMemo(() => {
    const map: Record<string, CoreRow> = {}
    for (const c of rows) {
      if (c.role !== currentRole) continue
      map[c.project_id] = c
    }
    return map
  }, [rows, currentRole])

  const kernels = projects.filter((p) => p.kind !== 'service')
  const anyInstalled = Object.values(byProject).some((c) => c.installed)

  if (loading) {
    return <div className="flex h-40 items-center justify-center gap-3 text-sm text-muted"><Spinner /> 加载内核状态…</div>
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold">
            <Boxes size={15} /> 内核管理
            <Badge tone={currentRole === 'server' ? 'accent' : 'neutral'}>
              {currentRole === 'server' ? '本机服务端' : '本机客户端'}
            </Badge>
          </div>
          <div className="mt-0.5 text-[11px] text-muted">
            {localHost?.name || '本机'} · 最后扫描{' '}
            {localHost?.last_scan_at ? fmtTime(localHost.last_scan_at) : '从未'}
          </div>
        </div>
        <button className="btn-primary btn-sm" onClick={() => void scan()} disabled={scanning}>
          {scanning ? <Spinner /> : <RefreshCw size={14} />} 扫描本机
        </button>
      </div>

      {err && (
        <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12px] text-red-300">{err}</div>
      )}

      {!anyInstalled && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[12px] leading-relaxed text-amber-300">
          还没有扫描到已安装的内核。确认本机已安装原项目后，点右上角「扫描本机」。
          扫描只读取状态与配置，不会修改任何代理配置。
        </div>
      )}

      <div className="grid gap-3 lg:grid-cols-2">
        {kernels.map((p) => (
          <KernelCard key={p.id} project={p} core={byProject[p.id]} role={currentRole} />
        ))}
      </div>

      {kernels.length === 0 && (
        <Card>
          <EmptyState icon={<Boxes size={18} />} title="项目清单未加载"
            hint="manifests/projects/*.json 没有加载成功，请检查服务端日志" />
        </Card>
      )}
    </div>
  )
}

function KernelCard({ project, core, role }: {
  project: ProjectDef
  core?: CoreRow
  role: 'server' | 'client'
}) {
  const installed = Boolean(core?.installed)
  const status = core?.service_status ?? ''
  const running = status === 'active' || status === 'running' || status === 'enabled'
  const protocols = project.roles[role]?.protocols ?? []

  return (
    <Card className="flex flex-col">
      <Link to={`/cores/${project.id}`} className="flex items-start gap-3 p-4 hover:bg-elevated/40">
        <ProjectMark projectId={project.id} name={project.name} size="lg" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate text-[13.5px] font-semibold">{project.name}</span>
            {installed
              ? <Badge tone={running ? 'ok' : 'warn'}>
                  {running ? '运行中' : (STATE_LABEL[status] ?? status ?? '未知')}
                </Badge>
              : <Badge>未安装</Badge>}
          </div>
          <div className="mt-0.5 truncate font-mono text-[10px] text-muted">{project.repository}</div>

          <div className="mt-2 grid grid-cols-3 gap-2 text-[11px]">
            <div>
              <div className="text-muted">版本</div>
              <div className="truncate tabular-nums" title={core?.project_version ?? ''}>
                {core?.project_version || '—'}
              </div>
            </div>
            <div>
              <div className="text-muted">节点</div>
              <div className="tabular-nums">{core?.node_count ?? 0}</div>
            </div>
            <div>
              <div className="text-muted">配置</div>
              <div>
                {core?.config_valid == null
                  ? <span className="text-muted">—</span>
                  : core.config_valid
                    ? <span className="text-emerald-400">校验通过</span>
                    : <span className="text-red-400">校验失败</span>}
              </div>
            </div>
          </div>

          <div className="mt-2 flex flex-wrap items-center gap-1">
            {protocols.slice(0, 6).map((x) => (
              <span key={x} className="rounded border border-line px-1 py-0.5 text-[9.5px] text-muted">{x}</span>
            ))}
            {protocols.length > 6 && (
              <span className="text-[10px] text-muted">+{protocols.length - 6}</span>
            )}
          </div>
        </div>
        <ChevronRight size={14} className="mt-1 shrink-0 text-muted" />
      </Link>

      {(core?.last_error || (installed && !running && status)) && (
        <div className="flex items-start gap-1.5 border-t border-line/60 px-4 py-2 text-[11px] text-amber-300">
          <CircleAlert size={12} className="mt-0.5 shrink-0" />
          <span className="truncate">{core?.last_error || `服务状态：${STATE_LABEL[status] ?? status}`}</span>
        </div>
      )}
    </Card>
  )
}
