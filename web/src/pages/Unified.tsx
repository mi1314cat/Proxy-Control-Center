import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { Badge, Card, CardHeader, PageHeader } from '../components/ui'

type Project = { project: string; repository: string; cli: string; notes: string;
  actions: Record<string, string> }
type Row = { kernel: string; protocol: string; transport: string; tunnel: boolean;
  recommended: boolean; note: string }
type Step = { kernel: string; action: string; command: string }

export default function Unified() {
  const [projects, setProjects] = useState<Project[]>([])
  const [rows, setRows] = useState<Row[]>([])
  const [steps, setSteps] = useState<Step[]>([])
  const [flow, setFlow] = useState('full')
  const [err, setErr] = useState('')

  useEffect(() => {
    api.get<{ projects: Project[] }>('/api/unified/projects')
      .then(d => setProjects(d.projects)).catch(e => setErr(String(e)))
    api.get<{ rows: Row[] }>('/api/unified/argo-matrix')
      .then(d => setRows(d.rows)).catch(e => setErr(String(e)))
  }, [])
  useEffect(() => {
    api.get<{ steps: Step[] }>(`/api/unified/four-in-one?flow=${flow}`)
      .then(d => setSteps(d.steps)).catch(e => setErr(String(e)))
  }, [flow])

  return (
    <div className="space-y-4">
      <PageHeader title="统一管理" subtitle="七个项目一套接口：只管理，功能调用各仓自己的非交互命令" />
      {err && <Card><p className="text-sm text-red-500">{err}</p></Card>}

      <Card>
        <CardHeader title="项目与接口" subtitle="适配层声明表，命令即各仓真实入口" />
        <div className="grid gap-3 md:grid-cols-2">
          {projects.map(p => (
            <div key={p.project} className="rounded-lg border p-3">
              <div className="flex items-center justify-between">
                <b>{p.project}</b><Badge>{p.cli}</Badge>
              </div>
              <p className="text-xs opacity-70">{p.repository}</p>
              <p className="mt-1 text-sm">{p.notes}</p>
              <p className="mt-1 text-xs opacity-70">
                动作：{Object.keys(p.actions).join(' / ')}</p>
            </div>
          ))}
        </div>
      </Card>

      <Card>
        <CardHeader title="ARGO × 内核协议矩阵"
          subtitle="隧道只转发 WS/XHTTP/gRPC；Reality/Hysteria2/TUIC 走直连" />
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left opacity-70">
              <th>内核</th><th>协议</th><th>传输</th><th>进隧道</th><th>说明</th>
            </tr></thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i} className="border-t">
                  <td>{r.kernel}</td><td>{r.protocol}</td><td>{r.transport}</td>
                  <td>{r.tunnel
                    ? <Badge tone="ok">可以{r.recommended ? ' · 推荐' : ''}</Badge>
                    : <Badge tone="bad">不行</Badge>}</td>
                  <td className="opacity-70">{r.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card>
        <CardHeader title="四合一编排预览"
          subtitle="安装 / 分享 / 导入，服务端与客户端搭配；先预览命令，确认后经任务体系执行" />
        <div className="mb-3 flex gap-2">
          {['install', 'share', 'import', 'full'].map(f => (
            <button key={f} onClick={() => setFlow(f)}
              className={`rounded px-3 py-1 text-sm ${flow === f ? 'bg-blue-600 text-white' : 'border'}`}>
              {f === 'install' ? '四合一安装' : f === 'share' ? '四合一分享'
                : f === 'import' ? '四合一导入' : '全流程'}
            </button>
          ))}
        </div>
        <ol className="space-y-1 text-sm">
          {steps.map((s, i) => (
            <li key={i}><Badge>{s.kernel}</Badge> {s.action}
              <code className="ml-2 opacity-70">{s.command}</code></li>
          ))}
        </ol>
      </Card>
    </div>
  )
}
