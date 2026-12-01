import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { KeyRound, Plus, RefreshCw, Server, Trash2, Wifi, WifiOff } from 'lucide-react'
import { api, fmtBytes, fmtDuration, timeAgo, type Host } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, Field, Modal, ProjectMark,
  Spinner, StatusPill, useToast,
} from '../components/ui'

export default function Hosts() {
  const { hosts, refreshHosts } = useStore()
  const { push } = useToast()
  const [addOpen, setAddOpen] = useState(false)
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const [enroll, setEnroll] = useState<{ host: Host; data: EnrollData } | null>(null)
  const [loading, setLoading] = useState(false)

  const reload = async () => {
    setLoading(true)
    await refreshHosts()
    setLoading(false)
  }
  useEffect(() => { void reload() }, [])

  const create = async () => {
    setBusy(true)
    try {
      const h = await api.post<Host>('/api/hosts', { name, address, notes })
      push('ok', `主机 ${h.name} 已创建`)
      setAddOpen(false); setName(''); setAddress(''); setNotes('')
      await reload()
      void issueToken(h)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const issueToken = async (h: Host) => {
    try {
      const data = await api.post<EnrollData>(`/api/hosts/${h.id}/enroll-token`, {})
      setEnroll({ host: h, data })
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-[12px] text-muted">
          {hosts.length} 台主机 · {hosts.filter((h) => h.online).length} 在线。
          Agent 主动出站连接，被管理机器不需要开放管理端口。
        </div>
        <div className="flex gap-2">
          <button className="btn-outline btn-sm" onClick={() => void reload()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
          </button>
          <button className="btn-primary btn-sm" onClick={() => setAddOpen(true)}>
            <Plus size={14} /> 添加主机
          </button>
        </div>
      </div>

      <Card>
        {hosts.length === 0 ? (
          <EmptyState icon={<Server size={18} />} title="还没有主机"
            hint="添加一台主机，然后把它生成的注册令牌交给 Agent 安装脚本。"
            action={<button className="btn-primary btn-sm" onClick={() => setAddOpen(true)}>添加主机</button>} />
        ) : (
          <div className="table-wrap">
            <table className="w-full min-w-[900px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th">主机</th>
                  <th className="th">状态</th>
                  <th className="th">系统</th>
                  <th className="th">已安装内核</th>
                  <th className="th">资源</th>
                  <th className="th">Agent</th>
                  <th className="th text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {hosts.map((h) => (
                  <tr key={h.id} className="row">
                    <td className="td">
                      <div className="flex items-center gap-2">
                        <span className={clsx('h-2 w-2 rounded-full',
                          h.online ? 'bg-emerald-500' : 'bg-red-500')} />
                        <div>
                          <Link to={`/hosts/${h.id}`} className="text-[13px] font-medium hover:text-accent">
                            {h.name}
                          </Link>
                          <div className="font-mono text-[10.5px] text-muted">
                            {h.ipv4 ?? h.address ?? '—'}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className="td">
                      {h.online ? <Badge tone="ok" dot>在线</Badge>
                        : <Badge tone="bad" dot>离线</Badge>}
                      {h.pending_tasks ? <Badge tone="info" className="ml-1">{h.pending_tasks} 任务</Badge> : null}
                    </td>
                    <td className="td">
                      <div className="text-[12px]">{h.os ?? '—'}</div>
                      <div className="text-[10.5px] text-muted">{h.arch ?? '—'}</div>
                    </td>
                    <td className="td">
                      <div className="flex flex-wrap gap-1">
                        {h.cores.filter((c) => c.installed).length === 0 && (
                          <span className="text-[11px] text-muted">无</span>)}
                        {h.cores.filter((c) => c.installed).map((c) => (
                          <span key={c.project_id + c.role} className="flex items-center gap-1 rounded border border-line px-1 py-0.5"
                            title={`${c.project_id} ${c.role} · ${c.service_status}`}>
                            <ProjectMark projectId={c.project_id} size="sm" />
                            <span className="text-[10px] text-muted">{c.role === 'server' ? 'S' : 'C'}</span>
                          </span>
                        ))}
                      </div>
                    </td>
                    <td className="td">
                      {h.metrics ? (
                        <div className="flex gap-2 font-mono text-[10.5px] text-muted">
                          <span className={clsx((h.metrics.cpu ?? 0) > 85 && 'text-amber-400')}>
                            CPU {(h.metrics.cpu ?? 0).toFixed(0)}%
                          </span>
                          <span className={clsx((h.metrics.mem ?? 0) > 85 && 'text-amber-400')}>
                            MEM {(h.metrics.mem ?? 0).toFixed(0)}%
                          </span>
                          <span className={clsx((h.metrics.disk ?? 0) > 85 && 'text-red-400')}>
                            DISK {(h.metrics.disk ?? 0).toFixed(0)}%
                          </span>
                        </div>
                      ) : <span className="text-[11px] text-muted">—</span>}
                    </td>
                    <td className="td">
                      <div className="text-[11px]">
                        {h.agent?.version ? `v${h.agent.version}` : '未注册'}
                      </div>
                      <div className="text-[10.5px] text-muted">
                        {h.agent?.last_seen ? timeAgo(h.agent.last_seen) : '—'}
                      </div>
                    </td>
                    <td className="td">
                      <div className="flex justify-end gap-1.5">
                        <button className="btn-outline btn-sm" onClick={() => void issueToken(h)}>
                          <KeyRound size={12} /> 令牌
                        </button>
                        <Link className="btn-ghost btn-sm" to={`/hosts/${h.id}`}>详情</Link>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Modal open={addOpen} onClose={() => setAddOpen(false)} title="添加主机"
        footer={<>
          <button className="btn-outline" onClick={() => setAddOpen(false)}>取消</button>
          <button className="btn-primary" onClick={() => void create()} disabled={busy || !name}>
            {busy ? <Spinner /> : <Plus size={14} />} 创建并生成令牌
          </button>
        </>}>
        <div className="space-y-3">
          <Field label="主机名称" required hint="仅用于显示与筛选，需匹配 [A-Za-z0-9._@-]">
            <input className="input" value={name} onChange={(e) => setName(e.target.value)}
              placeholder="rn / cc / hk-01" />
          </Field>
          <Field label="地址 / 备注地址" hint="可填写 IP 或域名，Agent 上报后会以真实地址为准">
            <input className="input" value={address} onChange={(e) => setAddress(e.target.value)}
              placeholder="107.x.x.x" />
          </Field>
          <Field label="备注">
            <input className="input" value={notes} onChange={(e) => setNotes(e.target.value)}
              placeholder="例如：RackNerd 服务端" />
          </Field>
        </div>
      </Modal>

      <Modal open={!!enroll} onClose={() => setEnroll(null)} title="Agent 注册令牌" width="lg"
        footer={<button className="btn-primary" onClick={() => setEnroll(null)}>完成</button>}>
        {enroll && (
          <div className="space-y-3">
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] leading-relaxed text-amber-300">
              令牌只显示这一次，服务端仅保存其哈希。有效期 {Math.round(enroll.data.expires_in / 60)} 分钟。
            </div>
            <Field label="注册令牌">
              <div className="flex gap-2">
                <input className="input font-mono text-[11.5px]" readOnly value={enroll.data.token} />
                <CopyButton text={enroll.data.token} />
              </div>
            </Field>
            <Field label="在该主机上执行" hint="需要先把项目源码放到主机（或使用 GitHub 安装命令）">
              <div className="rounded-lg bg-[#08090d] p-3">
                <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] leading-relaxed text-emerald-300">
{enroll.data.manual_command}
                </pre>
                <div className="mt-2 flex justify-end">
                  <CopyButton text={enroll.data.manual_command} label="复制命令" />
                </div>
              </div>
            </Field>
            <div className="text-[11px] leading-relaxed text-muted">
              Agent 会主动向控制中心建立出站连接，首次连接时会固定服务端证书指纹（TOFU）。
              若服务端使用自签证书，可在 enroll 时加 <span className="mono">--insecure</span> 仅用于实验环境。
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}

interface EnrollData {
  token: string; host_id: string; expires_in: number
  install_command: string; manual_command: string; note: string
}
