import React, { useCallback, useEffect } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, CheckCircle2, RefreshCw, ShieldAlert,
} from 'lucide-react'
import { api, KERNEL_LABEL } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, LoadingState, PageHeader, ProjectMark, SectionTitle, Spinner, useToast } from '../components/ui'
import { KernelInstallPanel } from '../components/KernelInstall'
import { NodeRunPanel } from '../components/NodeRun'

/** 原生入口门控：后端判定「能不能点 + 为什么」，前端**只照着渲染**。 */
interface Gate {
  code: string
  label: string
  severity: 'ok' | 'warn' | 'block' | string
  clickable: boolean
  reason: string
  fix: string
}
interface KernelAvail {
  kernel: string
  available: boolean
  state?: string
  reason: string
  script: string
  install_dir: string
  source: string
  notes: string[]
  gate?: Gate
}
interface StatusResp {
  kernels: KernelAvail[]
  certs: unknown[]
  last_scan_at: number | null
  confirm_token: string
  role_gate?: Gate | null
}

/** 部署页：**只有一个**带参数的提交区（一键建节点）。
 *
 *  这一页以前有两块参数区（旧的「原生入口探测 + 部署参数」和新的「一键建节点」），
 *  同一个"选内核 / 选端口 / 选证书"出现两遍，用户问"为什么上下各有一个"。
 *  现在顺序固定为：
 *    ① 一键安装内核（只装二进制与服务单元）
 *    ② 一键建节点（唯一一块可编辑参数）
 *    ③ 原生入口状态（只读：能不能调用各内核自己的脚本 + 不能的原因）
 */
export default function Deploy() {
  const { role } = useStore()
  const { push } = useToast()
  const [status, setStatus] = React.useState<StatusResp | null>(null)
  const [loading, setLoading] = React.useState(true)

  const load = useCallback(async () => {
    try {
      const s = await api.get<StatusResp>('/api/deploy/status')
      setStatus(s)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [push])

  useEffect(() => { void load() }, [load])

  const isServer = role === 'server'

  if (!isServer) {
    const rg = status?.role_gate
    return (
      <Card>
        <CardHeader title="部署" subtitle="仅服务端角色可用" icon={<ShieldAlert size={14} />} />
        <div className="space-y-1 p-4 text-[12.5px] leading-relaxed">
          <div className="text-muted">
            当前是客户端实例。安装内核、建节点都只在服务端角色上执行。
          </div>
          {rg && (
            <div className="tone-warn tone-panel rounded-lg border px-2.5 py-1.5 text-[11.5px]">
              为什么点不了：{rg.reason}
              {rg.fix && <span className="text-faint"> · 怎么修：{rg.fix}</span>}
            </div>
          )}
        </div>
      </Card>
    )
  }

  if (loading) {
    return <Card><LoadingState label="检测原生入口…" /></Card>
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="部署"
        subtitle="服务端的安装与建节点，按顺序三步：装内核 → 建节点 → 看原生入口是否就绪"
        badge={<Badge tone="accent">Server</Badge>}
        actions={
          <button className="btn-outline btn-sm" onClick={() => void load()}>
            <RefreshCw size={13} /> 重新检测
          </button>
        }
      />

      {/* ① 内核与服务安装（缺内核时先在这里装） */}
      <section className="space-y-2">
        <SectionTitle
          help={{ what: '一键安装 / 更新四个内核的二进制与 systemd 单元。只动内核，不动 PCC 自身。' }}>
          ① 装内核
        </SectionTitle>
        <KernelInstallPanel compact />
      </section>

      {/* ② 建节点：左边预设（一键建一组），右边自定义（按字段建一个） */}
      <section className="space-y-2">
        <SectionTitle
          help={{ what: '两条路：左边「预设」按默认组合给每个勾选的内核各建一套；右边「自定义」按内核自报的字段表只建一个。' }}>
          ② 建节点
        </SectionTitle>
        <NodeRunPanel />
      </section>

      {/* ③ 只读：各内核自己的脚本现在能不能调用 */}
      <section className="space-y-2">
        <SectionTitle
          help={{ what: '只读状态：每个内核自己的安装 / 批量脚本是否就位、现在能不能调用；不能调用时给出原因与修法。' }}>
          ③ 原生入口是否就绪
        </SectionTitle>
      <Card>
        <CardHeader title="原生入口状态" subtitle="只读：能不能调用内核自己的脚本"
          icon={<ShieldAlert size={14} />}
          help={{
            name: '原生入口状态',
            what: '显示每个内核自己的安装 / 批量脚本是否就位，以及现在能不能调用。不能调用时给出原因和修法。',
          }}
          right={<button className="btn-ghost btn-sm" onClick={() => void load()}>
            <RefreshCw size={13} /> 重新检测
          </button>} />
        <div className="grid gap-2 p-4 sm:grid-cols-2">
          {(status?.kernels ?? []).map((k) => {
            const gate = k.gate
            const pickable = gate ? gate.clickable : k.available
            const warn = gate?.severity === 'warn'
            return (
              <div key={k.kernel} className={clsx(
                'flex items-start gap-2.5 rounded-lg border p-2.5',
                pickable ? 'border-line' : 'border-line/60 bg-elevated/20')}>
                <ProjectMark projectId={k.kernel} name={KERNEL_LABEL[k.kernel]} size="sm" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[12.5px] font-medium">{KERNEL_LABEL[k.kernel] ?? k.kernel}</span>
                    {pickable
                      ? (warn
                        ? <Badge tone="warn">{gate?.label ?? '可调用（有提醒）'}</Badge>
                        : <Badge tone="ok">{gate?.label ?? '就绪'}</Badge>)
                      : <Badge tone="bad">{gate?.label ?? (k.state === 'not_installed'
                        ? '未安装' : '入口缺失')}</Badge>}
                    {k.source === 'cache' && <Badge>源码缓存</Badge>}
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10px] text-muted">
                    {k.script || k.install_dir || '—'}
                  </div>
                  {!pickable && (
                    <div className="tone-warn mt-1 space-y-0.5 text-[10.5px] leading-relaxed">
                      <div><AlertTriangle size={10} className="mr-1 inline" />{gate?.reason || k.reason}</div>
                      {gate?.fix && <div className="text-faint">怎么修：{gate.fix}</div>}
                    </div>
                  )}
                  {pickable && warn && (
                    <div className="tone-warn mt-1 text-[10.5px] leading-relaxed">
                      {gate?.reason}
                    </div>
                  )}
                  {pickable && !warn && (
                    <div className="mt-1 inline-flex items-center gap-1 text-[10.5px] text-ok">
                      <CheckCircle2 size={10} /> 可调用
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </Card>
      </section>
    </div>
  )
}
