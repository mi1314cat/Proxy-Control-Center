import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Info, Server, Terminal } from 'lucide-react'
import { api, fmtBytes } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, CopyButton, EmptyState, KV, ProjectMark, useToast } from '../components/ui'

interface SystemInfo {
  server: {
    version: { version: string; codename: string; commit: string; protocol_version: number }
    bind: string; port: number; public_base_url: string
    data_dir: string; db_size: number; disk_total: number; disk_free: number
    uptime_hosts: number; manifests: string[]; manifest_errors: string[]
  }
  counts: Record<string, number>
}

export default function Settings() {
  const { me, projects, manifestErrors } = useStore()
  const [info, setInfo] = useState<SystemInfo | null>(null)

  useEffect(() => {
    void api.get<SystemInfo>('/api/system').then(setInfo).catch(() => {})
  }, [])

  const installCmd = 'bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)'

  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="控制中心" subtitle="服务端运行信息" icon={<Info size={13} />} />
          <div className="space-y-0.5 p-4">
            <KV k="版本" v={`v${info?.server.version.version ?? me?.version.version} (${info?.server.version.codename ?? me?.version.codename})`} />
            <KV k="提交" v={info?.server.version.commit || '—'} mono />
            <KV k="监听" v={`${info?.server.bind ?? '—'}:${info?.server.port ?? '—'}`} mono />
            <KV k="对外地址" v={info?.server.public_base_url || '未设置'} mono />
            <KV k="数据目录" v={info?.server.data_dir ?? '—'} mono />
            <KV k="数据库大小" v={info?.server.db_size != null ? fmtBytes(info.server.db_size) : '—'} />
            <KV k="磁盘剩余" v={info?.server.disk_free != null ? fmtBytes(info.server.disk_free) : '—'} />
            <KV k="协议版本" v={String(info?.server.version.protocol_version ?? '—')} />
          </div>
        </Card>

        <Card>
          <CardHeader title="数据统计" />
          <div className="grid grid-cols-2 gap-x-6 p-4">
            {Object.entries(info?.counts ?? {}).map(([k, v]) => (
              <KV key={k} k={k} v={String(v)} />
            ))}
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="安装与部署" icon={<Terminal size={13} />}
          subtitle="统一安装脚本：服务端 / 客户端 Agent / 同机部署" />
        <div className="space-y-3 p-4">
          <div className="rounded-lg bg-[#08090d] p-3">
            <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-emerald-300">
{installCmd}
            </pre>
            <div className="mt-2 flex justify-end"><CopyButton text={installCmd} label="复制" /></div>
          </div>
          <div className="grid gap-2 sm:grid-cols-3">
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">模式 A · 仅服务端</div>
              <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                菜单 1：安装 Web UI + API + 数据库，并自动注册本机 Agent。
              </div>
            </div>
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">模式 B · 仅 Agent</div>
              <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                菜单 2：只装 Agent，连接已有控制中心，不建独立站点。
              </div>
            </div>
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">模式 C · 服务端 + Agent</div>
              <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                菜单 3：单机部署，逻辑上仍然彼此独立，后续可拆分。
              </div>
            </div>
          </div>
          <div className="text-[11px] leading-relaxed text-muted">
            命令行管理入口：<span className="mono">proxyctl</span>。
            「安装管理中心」与「安装代理内核」是两个不同的操作，互不隐含。
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader title="项目清单" subtitle="manifests/projects/*.json — 决定可调用哪些原项目入口" />
        {manifestErrors.length > 0 && (
          <div className="border-b border-line/70 bg-red-500/8 px-4 py-2 text-[11px] text-red-300">
            <div className="flex items-center gap-1.5"><AlertTriangle size={12} /> 清单加载错误</div>
            {manifestErrors.map((e) => <div key={e} className="mt-1 font-mono">{e}</div>)}
          </div>
        )}
        <div className="divide-y divide-line/60">
          {projects.map((p) => (
            <div key={p.id} className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center">
              <div className="flex min-w-0 flex-1 items-center gap-2.5">
                <ProjectMark projectId={p.id} name={p.name} size="md" />
                <div className="min-w-0">
                  <Link to={`/cores/${p.id}`} className="text-[12.5px] font-medium hover:text-accent">
                    {p.name}
                  </Link>
                  <div className="truncate font-mono text-[10px] text-muted">{p.repository}</div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {(['server', 'client'] as const).map((r) => (
                  <Badge key={r} tone={p.roles[r]?.supported ? 'ok' : 'neutral'}>
                    {r === 'server' ? '服务端' : '客户端'} {p.roles[r]?.supported ? '✓' : '✕'}
                  </Badge>
                ))}
                <Badge tone="info">{p.actions.length} 动作</Badge>
              </div>
            </div>
          ))}
          {projects.length === 0 && <EmptyState title="没有加载到任何项目清单" />}
        </div>
      </Card>

      <Card>
        <CardHeader title="本机 Agent（模式 C）" subtitle="同一台机器同时运行控制中心与 Agent" icon={<Server size={13} />} />
        <div className="space-y-2 p-4 text-[11.5px] leading-relaxed text-muted">
          <p>
            同机部署时，Agent 仍然通过正常注册流程连接本机控制中心，和远程主机完全一致。
            这样以后把 Agent 拆到其他机器不需要改架构。
          </p>
          <p className="flex items-center gap-1.5 text-emerald-400">
            <CheckCircle2 size={13} /> Agent 只做出站连接，被管理机器不需要额外开放管理端口。
          </p>
        </div>
      </Card>
    </div>
  )
}
