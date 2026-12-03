import React, { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, CircleSlash, Plug, RefreshCw, ShieldAlert, XCircle } from 'lucide-react'
import clsx from 'clsx'
import { api } from '../lib/api'
import { Badge, Card, CardHeader, Spinner, useToast, ProjectMark } from '../components/ui'

interface Candidate {
  kernel: string
  host: string
  port: number
  scheme: string
  source: string
  note: string
  url: string
}
interface EgressState {
  choice: string
  candidate: any
  verified_at: number | null
  verified_ok: boolean
  detail: string
}
interface EgressResp {
  state: EgressState
  choices: string[]
  candidates: Candidate[]
  excluded: Candidate[]
}

const LABEL: Record<string, string> = {
  direct: '直连', xray: 'Xray', mihomo: 'Mihomo', 'sing-box': 'Sing-box', hysteria2: 'Hysteria2',
}

export default function Egress() {
  const { push } = useToast()
  const [data, setData] = useState<EgressResp | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<Record<string, any>>({})

  const load = useCallback(async () => {
    try {
      const r = await api.get<EgressResp>('/api/client/egress')
      setData(r)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [push])

  useEffect(() => { void load() }, [load])

  const choose = async (choice: string, kernel?: string, port?: number) => {
    setBusy(choice + (kernel ?? ''))
    try {
      const r = await api.post<EgressResp>('/api/client/egress',
        { choice, kernel, port, host: '127.0.0.1', scheme: 'http' })
      setData(r)
      if (r.state.verified_ok || choice === 'direct') push('ok', `出口已切换为 ${LABEL[choice] ?? choice}`)
      else push('err', r.state.detail || '出口验证失败')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  const test = async (c: Candidate) => {
    setBusy('test' + c.port)
    try {
      const r = await api.post<any>('/api/client/egress/test',
        { host: c.host, port: c.port, scheme: c.scheme, kernel: c.kernel })
      setTestResult((v) => ({ ...v, [c.port]: r }))
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  if (loading) {
    return <div className="flex h-32 items-center justify-center"><Spinner /></div>
  }

  const st = data?.state

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="PCC 自身出口" icon={<Plug size={14} />}
          subtitle="只影响 PCC Client 自己的网络请求，不影响其它程序"
          right={<button className="btn-ghost btn-sm" onClick={() => void load()}>
            <RefreshCw size={13} /> 重新发现
          </button>} />

        <div className="space-y-3 p-4">
          <div className="flex flex-wrap items-center gap-2 text-[12px]">
            <span className="text-muted">当前：</span>
            <Badge tone={st?.choice === 'direct' ? 'neutral' : st?.verified_ok ? 'ok' : 'bad'}>
              {LABEL[st?.choice ?? 'direct'] ?? st?.choice}
            </Badge>
            {st?.candidate && (
              <span className="font-mono text-[11px] text-muted">
                {st.candidate.host}:{st.candidate.port}
              </span>
            )}
            {st?.detail && <span className="text-[11px] text-muted">{st.detail}</span>}
          </div>

          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            <ChoiceCard title="Direct" desc="不使用代理（默认）" active={st?.choice === 'direct'}
              busy={busy === 'direct'} onClick={() => void choose('direct')} />
            {(data?.candidates ?? []).map((c) => (
              <div key={`${c.kernel}-${c.port}`} className={clsx(
                'rounded-lg border p-3',
                st?.candidate?.port === c.port ? 'border-accent/50 bg-accent/8' : 'border-line')}>
                <div className="flex items-center gap-2">
                  <ProjectMark projectId={c.kernel} name={LABEL[c.kernel]} size="sm" />
                  <span className="flex-1 text-[12.5px] font-medium">{LABEL[c.kernel] ?? c.kernel}</span>
                  <Badge>{c.scheme}</Badge>
                </div>
                <div className="mt-1 font-mono text-[10.5px] text-muted">{c.host}:{c.port}</div>
                <div className="mt-0.5 truncate text-[10px] text-muted">{c.source}</div>
                {testResult[c.port] && (
                  <div className={clsx('mt-1 flex items-center gap-1 text-[10.5px]',
                    testResult[c.port].ok ? 'text-emerald-400' : 'text-red-400')}>
                    {testResult[c.port].ok ? <CheckCircle2 size={11} /> : <XCircle size={11} />}
                    {testResult[c.port].detail?.slice(0, 60)}
                  </div>
                )}
                <div className="mt-2 flex gap-1">
                  <button className="btn-ghost btn-sm" disabled={!!busy}
                    onClick={() => void test(c)}>测试</button>
                  <button className="btn-primary btn-sm" disabled={!!busy || c.scheme !== 'http'}
                    title={c.scheme !== 'http' ? '当前只支持 HTTP 入站作为 PCC 出口' : ''}
                    onClick={() => void choose(c.kernel, c.kernel, c.port)}>
                    {busy === c.kernel + c.kernel ? <Spinner /> : null} 使用
                  </button>
                </div>
              </div>
            ))}
            {(data?.candidates ?? []).length === 0 && (
              <div className="rounded-lg border border-line p-3 text-[11.5px] text-muted">
                没有发现可用的 HTTP 代理入站。确认本机客户端已运行并监听混合/HTTP 端口。
              </div>
            )}
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader title="被排除的端口" icon={<ShieldAlert size={14} />}
          subtitle="控制 API / gRPC 不是代理出口，永远不会出现在可选项里" />
        <div className="space-y-1 p-4">
          {(data?.excluded ?? []).length === 0 ? (
            <div className="text-[11.5px] text-muted">未发现控制类端口</div>
          ) : (data?.excluded ?? []).map((c) => (
            <div key={`${c.kernel}-${c.port}-${c.scheme}`} className="flex items-center gap-2 text-[11.5px] text-muted">
              <CircleSlash size={12} />
              <span>{LABEL[c.kernel] ?? c.kernel}</span>
              <span className="font-mono">{c.host}:{c.port}</span>
              <span className="truncate">{c.note || c.source}</span>
            </div>
          ))}
        </div>
      </Card>

      <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/8 px-3 py-2 text-[11.5px] leading-relaxed text-amber-300">
        <AlertTriangle size={13} className="mt-0.5 shrink-0" />
        <span>
          出口失效时同步会**明确失败**，不会悄悄改走直连。
          Web 不可用时可在服务器上执行 <code className="font-mono">proxyctl egress off</code> 恢复直连。
        </span>
      </div>
    </div>
  )
}

function ChoiceCard({ title, desc, active, busy, onClick }: {
  title: string; desc: string; active: boolean; busy: boolean; onClick: () => void
}) {
  return (
    <div className={clsx('rounded-lg border p-3', active ? 'border-accent/50 bg-accent/8' : 'border-line')}>
      <div className="flex items-center gap-2">
        <span className="flex-1 text-[12.5px] font-medium">{title}</span>
        {active && <Badge tone="ok">当前</Badge>}
      </div>
      <div className="mt-1 text-[10.5px] text-muted">{desc}</div>
      <div className="mt-2">
        <button className="btn-ghost btn-sm" disabled={busy || active} onClick={onClick}>
          {busy ? <Spinner /> : null} 使用
        </button>
      </div>
    </div>
  )
}
