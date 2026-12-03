import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { Boxes, ChevronRight, RefreshCw, TerminalSquare, Lock } from 'lucide-react'
import { api, fmtTime, KERNEL_LABEL, STATE_LABEL, type CoreState, type Host, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, EmptyState, PageHeader, ProjectMark, Spinner, StatusPill, useToast,
} from '../components/ui'

/** 三个完整管理的内核；HY2 只读 */
const MANAGED = ['xray', 'mihomo', 'sing-box'] as const
const READONLY = 'hysteria2'

export default function Cores() {
  const { role, projects } = useStore()
  const { push } = useToast()
  const [cores, setCores] = useState<CoreState[]>([])
  const [hosts, setHosts] = useState<Host[]>([])
  const [loading, setLoading] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [err, setErr] = useState('')

  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  const localHost = useMemo(() => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])

  const load = useCallback(async () => {
    try {
      const [c, h] = await Promise.all([
        api.get<{ cores: CoreState[] }>('/api/cores'),
        api.get<{ hosts: Host[] }>('/api/hosts'),
      ])
      setCores(c.cores ?? [])
      setHosts(h.hosts ?? [])
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const byKernel = useMemo(() => {
    const m = new Map<string, CoreState>()
    for (const c of cores) if (c.role === currentRole) m.set(c.project_id, c)
    return m
  }, [cores, currentRole])

  const scan = async () => {
    setScanning(true)
    try {
      const id = localHost?.id ?? 'local'
      const r = await api.post<{ cores?: number; nodes?: number }>(`/api/hosts/${id}/scan`)
      push('ok', `扫描完成：内核 ${r.cores ?? 0}，节点 ${r.nodes ?? 0}`)
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setScanning(false)
    }
  }

  if (loading) {
    return <div className="flex h-56 items-center justify-center gap-2.5 text-[13px] text-muted"><Spinner /> 读取内核状态…</div>
  }

  const kernelInfo = (id: string) => (projects as ProjectDef[]).find((p) => p.id === id)

  return (
    <div className="space-y-4">
      <PageHeader
        title="内核管理"
        subtitle={`${localHost?.name || '本机'} · ${currentRole === 'server' ? '服务端' : '客户端'} · 最后扫描 ${
          localHost?.last_scan_at ? fmtTime(localHost.last_scan_at) : '从未'}`}
        badge={<Badge tone={currentRole === 'server' ? 'accent' : 'info'}>{currentRole === 'server' ? 'Server' : 'Client'}</Badge>}
        actions={<button className="btn-primary btn-sm" onClick={() => void scan()} disabled={scanning}>
          {scanning ? <Spinner /> : <RefreshCw size={13} />} 扫描本机
        </button>}
      />

      {err && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">{err}</div>
      )}

      <div className="grid gap-3 lg:grid-cols-3">
        {MANAGED.map((k) => {
          const core = byKernel.get(k)
          const info = kernelInfo(k)
          const installed = Boolean(core?.installed)
          const status = (core?.service_status ?? '').toLowerCase()
          const running = ['active', 'running', 'enabled'].includes(status)
          return (
            <Link key={k} to={`/cores/${k}`}
              className="card card-hover group flex flex-col p-4">
              <div className="flex items-start gap-3">
                <ProjectMark projectId={k} name={KERNEL_LABEL[k]} size="lg" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="truncate text-[14px] font-semibold">{KERNEL_LABEL[k] ?? k}</span>
                    <StatusPill state={installed ? status : 'n/a'} />
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10px] text-faint">
                    {info?.repository ?? k}
                  </div>
                </div>
              </div>

              <div className="mt-3 grid grid-cols-3 gap-2 text-[11px]">
                <div>
                  <div className="text-faint">版本</div>
                  <div className="truncate tabular-nums" title={core?.project_version ?? ''}>
                    {core?.project_version || '—'}
                  </div>
                </div>
                <div>
                  <div className="text-faint">节点</div>
                  <div className="tabular-nums">{core?.node_count ?? 0}</div>
                </div>
                <div>
                  <div className="text-faint">配置</div>
                  <div className={clsx(core?.config_valid == null ? 'text-faint'
                    : core.config_valid ? 'text-ok' : 'text-danger')}>
                    {core?.config_valid == null ? '—' : core.config_valid ? '通过' : '失败'}
                  </div>
                </div>
              </div>

              <div className="mt-3 flex items-center justify-between border-t border-line pt-2.5 text-[11px]">
                <span className="text-faint">
                  {(info?.roles?.[currentRole]?.protocols ?? []).length} 种协议
                </span>
                <span className="flex items-center gap-1 font-medium text-accent-ink">
                  进入工作区 <ChevronRight size={12} className="transition-transform group-hover:translate-x-0.5" />
                </span>
              </div>
            </Link>
          )
        })}
      </div>

      {/* HY2 只读：未安装则不显示 */}
      {byKernel.get(READONLY)?.installed ? <Card className="p-4">
        <div className="flex flex-wrap items-start gap-3">
          <ProjectMark projectId={READONLY} name="Hysteria2" size="lg" />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[14px] font-semibold">Hysteria2</span>
              <Badge tone="neutral"><Lock size={10} /> 只读</Badge>
              {(() => {
                const c = byKernel.get(READONLY)
                const s = (c?.service_status ?? '').toLowerCase()
                const known = Boolean(c?.installed) && Boolean(s) && s !== 'n/a'
                if (!known) return <Badge tone="neutral" dot>状态未知</Badge>
                return <Badge tone={['active', 'running'].includes(s) ? 'ok' : 'warn'} dot>
                  {['active', 'running'].includes(s) ? '运行中' : (STATE_LABEL[s] ?? s)}
                </Badge>
              })()}
            </div>
            <div className="mt-1 text-[11.5px] leading-relaxed text-muted">
              Hysteria2 只有单一协议，PCC 不把它纳入 Web 管理：只展示服务是否运行。
              节点、配置、端口跳跃请通过 SSH 使用 <span className="kbd">hy2-panel</span> 管理。
            </div>
            <div className="mt-2 flex items-center gap-1.5 text-[10.5px] text-faint">
              <TerminalSquare size={11} />
              {byKernel.get(READONLY)?.service_name || 'hysteria-server.service'}
            </div>
          </div>
        </div>
      </Card> : null}

      {MANAGED.every((k) => !byKernel.get(k)?.installed) && (
        <Card>
          <EmptyState icon={<Boxes size={18} />} title="还没有扫描到已安装的内核"
            hint="确认本机已安装原项目后，点右上角「扫描本机」。扫描只读取状态，不修改任何配置。" />
        </Card>
      )}
    </div>
  )
}
