import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { Plus, RefreshCw, Server, Terminal, Trash2, Wifi, WifiOff } from 'lucide-react'
import { api, fmtBytes, fmtDuration, timeAgo, type Host } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, Field, HostLinkBadge, Modal,
  ProjectMark, Spinner, StatusPill, useToast,
} from '../components/ui'

export default function Hosts() {
  const { hosts, refreshHosts } = useStore()
  const { push } = useToast()
  const [addOpen, setAddOpen] = useState(false)
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const [access, setAccess] = useState<Host | null>(null)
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
      setAccess(h)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const setTransport = async (h: Host, which: 'local' | 'ssh') => {
    try {
      await api.patch(`/api/hosts/${h.id}`, { transport: which })
      push('ok', which === 'ssh' ? '已切换为 SSH 执行器' : '已切换为本机执行器')
      await reload()
      setAccess({ ...h, transport: which })
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-[12px] text-muted">
          {hosts.length} 台主机 · {hosts.filter((h) => h.online).length} 可达。
          本机命令在本地执行，远程主机通过 SSH 执行；被管机器不需要安装任何组件。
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
            hint="添加一台服务器，在详情里把执行方式设为 SSH 即可纳管。"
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
                  <th className="th">执行方式</th>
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
                      <HostLinkBadge online={h.online} lastScanAt={h.last_scan_at}
                        transport={h.transport} reason={h.online_reason} />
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
                        {h.transport === 'ssh' ? 'SSH 远程' : '本机'}
                      </div>
                      <div className="text-[10.5px] text-muted">
                        {h.last_scan_at ? timeAgo(h.last_scan_at) : '尚未采集'}
                      </div>
                    </td>
                    <td className="td">
                      <div className="flex justify-end gap-1.5">
                        <button className="btn-outline btn-sm" onClick={() => setAccess(h)}>
                          <Terminal size={12} /> 接入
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

      <Modal open={!!access} onClose={() => setAccess(null)} title="接入方式" width="lg"
        footer={<button className="btn-primary" onClick={() => setAccess(null)}>完成</button>}>
        {access && (
          <div className="space-y-3">
            <div className="grid gap-2 sm:grid-cols-2">
              <button className="btn-outline btn-sm" onClick={() => void setTransport(access, 'local')}>
                本机执行器
              </button>
              <button className="btn-outline btn-sm" onClick={() => void setTransport(access, 'ssh')}>
                SSH 远程执行器
              </button>
            </div>
            <Field label="SSH 目标"
              hint="在主机详情里填写 SSH 用户 / 端口 / 私钥路径，然后点「重新扫描」">
              <div className="rounded-lg bg-[#08090d] p-3">
                <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] leading-relaxed text-emerald-300">
{`# 1) 在控制中心这台机器上分发公钥
ssh-copy-id -i ~/.ssh/id_ed25519.pub root@${access.address ?? '目标IP'}
# 2) 验证免密（返回 0 才算通）
ssh -o BatchMode=yes -i /root/.ssh/id_ed25519 root@${access.address ?? '目标IP'} true`}
                </pre>
              </div>
            </Field>
            <div className="text-[11px] leading-relaxed text-muted">
              目标机不需要安装任何组件：控制中心直接用 SSH 运行原项目的脚本与菜单。
              只允许 manifest 里登记的动作，SSH 强制 BatchMode 且带程序白名单，每次执行都写审计。
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}
