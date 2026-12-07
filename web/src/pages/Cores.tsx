import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { Boxes, ChevronRight, RefreshCw, TerminalSquare, Lock } from 'lucide-react'
import { api, fmtTime, KERNEL_LABEL, STATE_LABEL, type CoreState, type Host, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, EmptyState, PageHeader, ProjectMark, Spinner, StatusPill, useToast,
} from '../components/ui'

/** 四个内核都开完整工作区（2026-12-05 解除 Hysteria2 只读，见 D-006 修订）。
 *  HY2 仍然单独一张卡：不是因为它只读，而是因为它**单协议 + 没有客户端订阅**，
 *  卡片上必须把这一点说出来，不能让它看起来跟另外三家一模一样。 */
const MANAGED = ['xray', 'mihomo', 'sing-box'] as const
const SINGLE_PROTOCOL = 'hysteria2'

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

      {/* 语义澄清（用户反馈："我无法分别是安装的是我的那个项目的东西，还是安装这个内核"）：
          这一页与这里的卡片**只**是内核。PCC 自己的版本/更新是另一件事，不在这页。 */}
      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        <Boxes size={12} className="mr-1 inline" />
        这里列的是<b className="text-ink">内核</b>（xray / mihomo / sing-box / hysteria2）：
        版本、节点数、配置校验。安装 / 更新 / 卸载内核请进工作区 —— 顶部有常用操作条，
        概览里有「① 这个内核」区块。<b className="text-ink">PCC 自身的版本与更新不在这页</b>，
        它在「设置 → 系统」里（更新 PCC 不影响内核）。
      </div>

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
                  <div className="text-faint">内核版本</div>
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

      {/* HY2：单协议，但同样是完整工作区（未安装则不显示） */}
      {byKernel.get(SINGLE_PROTOCOL)?.installed ? (() => {
        const k = SINGLE_PROTOCOL
        const core = byKernel.get(k)
        const info = kernelInfo(k)
        const status = (core?.service_status ?? '').toLowerCase()
        const running = ['active', 'running', 'enabled'].includes(status)
        return (
          <Link to={`/cores/${k}`} className="card card-hover group flex flex-col p-4">
            <div className="flex items-start gap-3">
              <ProjectMark projectId={k} name="Hysteria2" size="lg" />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="truncate text-[14px] font-semibold">Hysteria2</span>
                  <StatusPill state={core?.installed ? status : 'n/a'} />
                  <Badge tone="accent" title="Hysteria2 只有一种协议，也没有客户端订阅/导入">
                    <Lock size={10} /> 单协议 · 无客户端订阅
                  </Badge>
                </div>
                <div className="mt-0.5 truncate font-mono text-[10px] text-faint">
                  {info?.repository ?? k}
                </div>
              </div>
            </div>

            <div className="mt-3 grid grid-cols-3 gap-2 text-[11px]">
              <div>
                <div className="text-faint">内核版本</div>
                <div className="truncate tabular-nums" title={core?.project_version ?? ''}>
                  {core?.project_version || '—'}
                </div>
              </div>
              <div>
                <div className="text-faint">节点</div>
                <div className="tabular-nums">{core?.node_count ?? 0}</div>
              </div>
              <div>
                <div className="text-faint">协议</div>
                <div className="tabular-nums">1 种</div>
              </div>
            </div>

            <div className="mt-2 text-[11px] leading-relaxed text-muted">
              只有一个协议，节点只能一条条导入；
              {/* 中性状态读数（不是告警）：写成「服务状态：运行中」，别像一条提示/错误 */}
              <span title="这一行只是本机服务状态的读数，不需要处理">
                服务状态：{running ? '运行中（正常）' : '未运行'}
              </span>。
            </div>
            <div className="mt-2 flex items-center justify-between border-t border-line pt-2.5 text-[11px]">
              <span className="flex items-center gap-1.5 text-faint">
                <TerminalSquare size={11} />{core?.service_name || 'hysteria-server.service'}
              </span>
              <span className="flex items-center gap-1 font-medium text-accent-ink">
                进入工作区 <ChevronRight size={12} className="transition-transform group-hover:translate-x-0.5" />
              </span>
            </div>
          </Link>
        )
      })() : null}

      {MANAGED.every((k) => !byKernel.get(k)?.installed) && (
        <Card>
          <EmptyState icon={<Boxes size={18} />} title="还没有扫描到已安装的内核"
            hint="确认本机已安装原项目后，点右上角「扫描本机」。扫描只读取状态，不修改任何配置。" />
        </Card>
      )}
    </div>
  )
}
