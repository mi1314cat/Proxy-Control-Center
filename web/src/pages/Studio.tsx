import React, { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { FlaskConical, Play, Search, Sparkles, Terminal } from 'lucide-react'
import { type ActionDef } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, ConfidenceBadge, EmptyState, ProjectMark, RiskBadge, useToast,
} from '../components/ui'
import { ActionRunner, TaskDrawer } from '../components/ActionRunner'

export default function Studio() {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const [sel, setSel] = useState<{ project: string; role: 'server' | 'client'; protocol: string } | null>(null)
  const [q, setQ] = useState('')
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)

  const project = projects.find((p) => p.id === sel?.project)

  const tree = useMemo(() => projects.map((p) => ({
    id: p.id, name: p.name, roles: (['server', 'client'] as const).map((r) => ({
      role: r, supported: p.roles[r]?.supported,
      protocols: p.roles[r]?.protocols ?? [],
    })),
  })), [projects])

  const filteredTree = useMemo(() => {
    if (!q.trim()) return tree
    const n = q.toLowerCase()
    return tree.map((p) => ({
      ...p,
      roles: p.roles.map((r) => ({
        ...r,
        protocols: r.protocols.filter((x) => x.toLowerCase().includes(n)),
      })).filter((r) => r.protocols.length || p.name.toLowerCase().includes(n)),
    })).filter((p) => p.roles.length || p.name.toLowerCase().includes(n))
  }, [tree, q])

  const actionsFor = (role: 'server' | 'client') =>
    (project?.actions ?? []).filter((a) =>
      (a.role === role || a.role === 'any') &&
      (a.group === 'nodes' || a.group === 'sharing'))

  return (
    <div className="grid gap-4 lg:grid-cols-[19rem_1fr]">
      {/* tree */}
      <div className="space-y-3">
        <div className="relative">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
          <input className="input pl-8" placeholder="搜索协议" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <Card className="p-2">
          {filteredTree.length === 0 && <div className="p-3 text-xs text-muted">没有匹配项</div>}
          {filteredTree.map((p) => (
            <div key={p.id} className="mb-2 last:mb-0">
              <div className="flex items-center gap-2 px-2 py-1.5">
                <ProjectMark projectId={p.id} name={p.name} size="sm" />
                <span className="text-[12.5px] font-semibold">{p.name}</span>
              </div>
              {p.roles.map((r) => (
                <div key={r.role} className="ml-3 border-l border-line pl-2">
                  <div className={clsx('px-1.5 py-0.5 text-[10.5px] font-medium uppercase tracking-wider',
                    r.supported ? 'text-muted' : 'text-muted/40')}>
                    {r.role === 'server' ? '服务端' : '客户端'}{r.supported ? '' : ' · 不可用'}
                  </div>
                  <div className="space-y-0.5">
                    {r.protocols.map((proto) => {
                      const active = sel?.project === p.id && sel?.role === r.role && sel?.protocol === proto
                      return (
                        <button key={proto} onClick={() => setSel({ project: p.id, role: r.role, protocol: proto })}
                          disabled={!r.supported}
                          className={clsx('block w-full truncate rounded px-1.5 py-1 text-left text-[12px] transition-colors disabled:opacity-40',
                            active ? 'bg-accent/15 text-accent' : 'text-muted hover:bg-elevated hover:text-ink')}>
                          {proto}
                        </button>
                      )
                    })}
                    {r.protocols.length === 0 && (
                      <div className="px-1.5 py-1 text-[11px] text-muted/50">—</div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          ))}
        </Card>
      </div>

      {/* panel */}
      <div className="min-w-0 space-y-4">
        {!sel ? (
          <Card>
            <EmptyState icon={<FlaskConical size={18} />} title="选择左侧的协议开始"
              hint="协议列表来自四个项目实际的脚本与内核能力；参数表单按原项目入口生成，不会把一个内核的参数套到另一个上。" />
          </Card>
        ) : (
          <>
            <Card>
              <CardHeader title={
                <div className="flex flex-wrap items-center gap-2">
                  <ProjectMark projectId={sel.project} size="sm" />
                  <span>{project?.name}</span>
                  <Badge tone={sel.role === 'server' ? 'accent' : 'info'}>
                    {sel.role === 'server' ? '服务端' : '客户端'}
                  </Badge>
                  <Badge tone="info">{sel.protocol}</Badge>
                </div>
              } subtitle="生成入口指向原项目的脚本，管理中心不重写协议实现" />
              <div className="grid gap-2 p-4 sm:grid-cols-2">
                {actionsFor(sel.role).filter((a) => !a.id.startsWith('share.')).map((a) => (
                  <button key={a.id} onClick={() => setRunner(a)}
                    className="flex items-start gap-2 rounded-lg border border-line bg-bg px-3 py-2.5 text-left hover:border-accent/40 hover:bg-elevated/60">
                    <Play size={13} className="mt-0.5 shrink-0 text-muted" />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-[12.5px] font-medium">{a.title}</span>
                        <RiskBadge risk={a.risk} />
                      </div>
                      <div className="mt-0.5 line-clamp-2 text-[10.5px] leading-relaxed text-muted">
                        {a.description || a.id}
                      </div>
                    </div>
                    <ConfidenceBadge confidence={a.confidence} />
                  </button>
                ))}
                {actionsFor(sel.role).filter((a) => !a.id.startsWith('share.')).length === 0 && (
                  <div className="text-[11.5px] text-muted">该项目没有可机器调用的创建入口。</div>
                )}
              </div>
            </Card>

            <Card>
              <CardHeader title="原项目入口" icon={<Terminal size={13} />}
                subtitle="Adapter 实际调用的是什么" />
              <div className="space-y-2 p-4">
                {actionsFor(sel.role).map((a) => (
                  <div key={a.id} className="rounded-lg border border-line bg-elevated/30 px-3 py-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-[11.5px]">{a.id}</span>
                      <div className="flex gap-1.5">
                        <RiskBadge risk={a.risk} />
                        <ConfidenceBadge confidence={a.confidence} />
                      </div>
                    </div>
                    {a.description && (
                      <div className="mt-1 text-[10.5px] leading-relaxed text-muted">{a.description}</div>
                    )}
                    {Object.keys(a.params ?? {}).length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {Object.entries(a.params).map(([k, v]) => (
                          <span key={k} className="rounded bg-bg px-1.5 py-0.5 font-mono text-[10px] text-muted">
                            {k}{v.required ? '*' : ''}:{v.kind}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </Card>

            <Card>
              <CardHeader title="分享" subtitle="由独立的 Share-Service 承载，按内核命名空间隔离"
                right={<Link className="btn-ghost btn-sm" to="/sharing">打开分享管理</Link>} />
              <div className="flex flex-wrap gap-2 p-4">
                {project?.actions.filter((a) => a.group === 'sharing').map((a) => (
                  <button key={a.id} className="btn-outline btn-sm" onClick={() => setRunner(a)}>
                    <Sparkles size={12} /> {a.title}
                  </button>
                ))}
              </div>
            </Card>
          </>
        )}
      </div>

      <ActionRunner open={!!runner} onClose={() => setRunner(null)} action={runner}
        projectId={sel?.project ?? ''} role={sel?.role} hosts={hosts}
        onDispatched={(id) => setTaskId(id)} />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}
