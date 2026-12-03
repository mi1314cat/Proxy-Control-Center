import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Info, Server, Terminal, UserRound, Palette } from 'lucide-react'
import { api, fmtBytes } from '../lib/api'
import { useStore } from '../lib/store'
import { Avatar, Badge, Card, CardHeader, CopyButton, EmptyState, Field, KV, PageHeader, ProjectMark, Spinner, useToast } from '../components/ui'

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
  const { me, projects, manifestErrors, role, refreshMe, site } = useStore()
  const [info, setInfo] = useState<SystemInfo | null>(null)

  useEffect(() => {
    void api.get<SystemInfo>('/api/system').then(setInfo).catch(() => {})
  }, [])

  // 未使用的占位，避免 lint 报错

  const installCmd = 'bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)'

  return (
    <div className="space-y-4">
      <PageHeader
        title="系统设置"
        subtitle="站点展示、管理员账户与运行信息"
        badge={<Badge tone={role === 'server' ? 'accent' : 'info'}>{role === 'server' ? 'Server' : 'Client'}</Badge>}
      />

      <div className="grid gap-4 lg:grid-cols-2">
        <SiteCard />
        <ProfileCard />
      </div>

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
          subtitle="统一安装脚本：服务端 Web（RN）/ 客户端 Web（CC）" />
        <div className="space-y-3 p-4">
          <div className="rounded-lg bg-[#08090d] p-3">
            <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-emerald-300">
{installCmd}
            </pre>
            <div className="mt-2 flex justify-end"><CopyButton text={installCmd} label="复制" /></div>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">Server · 服务端 Web</div>
              <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                只装在服务端机（RN）。管理四个服务端内核、一键部署与四合一订阅。
              </div>
            </div>
            <div className="rounded-lg border border-line p-3">
              <div className="text-[12px] font-medium">Client · 客户端 Web</div>
              <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                只装在客户端机（CC）。管理四个原生客户端、订阅同步与本机出口。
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
        <CardHeader title="角色与边界" subtitle="两台机器各自自治，客户端单向拉取" icon={<Server size={13} />} />
        <div className="space-y-2 p-4 text-[11.5px] leading-relaxed text-muted">
          <p>
            服务端只记录订阅与分享的请求事实，<b>不需要</b>知道客户端机器的
            CPU、内存、端口或内核状态；客户端只通过 HTTPS 主动拉取配置。
          </p>
          <p className="flex items-center gap-1.5 text-emerald-400">
            <CheckCircle2 size={13} /> 同一台机器只安装一个角色，两个角色的配置、数据库、端口完全独立。
          </p>
          <p className="flex items-center gap-1.5 text-emerald-400">
            <CheckCircle2 size={13} /> 初始密码保存在 <span className="mono">initial-admin</span>（0600，仅 root），改密后自动销毁。
          </p>
        </div>
      </Card>
    </div>
  )
}


/* ------------------------------------------------------------------ 站点标题 */
function SiteCard() {
  const { me, role, refreshMe, site } = useStore()
  const { push } = useToast()
  const [title, setTitle] = useState(site.title)
  const [subtitle, setSubtitle] = useState(site.subtitle)
  const [publicUrl, setPublicUrl] = useState((site as any).public_url ?? '')
  const [busy, setBusy] = useState(false)
  const isAdmin = me?.user.role === 'admin'

  useEffect(() => { setTitle(site.title); setSubtitle(site.subtitle) }, [site.title, site.subtitle])

  const save = async () => {
    setBusy(true)
    try {
      await api.put('/api/system/settings', { title, subtitle, public_url: publicUrl })
      await refreshMe()
      // 立刻刷新页面标题与侧栏
      const s = await api.get<{ title: string; subtitle: string }>('/api/site')
      document.title = s.title
      push('ok', '站点标题已更新')
      window.location.reload()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  return (
    <Card>
      <CardHeader title="站点标题" icon={<Palette size={13} />}
        subtitle={isAdmin ? '显示在浏览器标签与登录页' : '仅管理员可修改'} />
      <div className="space-y-3 p-4">
        <Field label="标题" hint="留空则恢复默认 Proxy Control Center">
          <input className="input" value={title} disabled={!isAdmin}
            onChange={(e) => setTitle(e.target.value)} placeholder="Proxy Control Center" />
        </Field>
        <Field label="副标题" hint="登录页的一句话说明">
          <input className="input" value={subtitle} disabled={!isAdmin}
            onChange={(e) => setSubtitle(e.target.value)} placeholder="统一代理基础设施" />
        </Field>
        <Field label="对外地址"
          hint="生成订阅链接用，例如 https://203.0.113.10:18788；留空则自动用公网 IP">
          <input className="input" value={publicUrl} disabled={!isAdmin}
            onChange={(e) => setPublicUrl(e.target.value)}
            placeholder="https://<公网IP或域名>:<端口>" />
        </Field>
        <div className="flex items-center gap-2">
          <button className="btn-primary btn-sm" disabled={!isAdmin || busy} onClick={() => void save()}>
            {busy ? <Spinner /> : null} 保存
          </button>
          <button className="btn-ghost btn-sm" disabled={!isAdmin || busy}
            onClick={() => { setTitle('Proxy Control Center'); setSubtitle('统一代理基础设施') }}>
            恢复默认
          </button>
        </div>
      </div>
    </Card>
  )
}

/* ------------------------------------------------------------------ 账户资料 */
const AVATAR_LABEL: Record<string, string> = {
  accent: '靛蓝', ok: '绿色', warn: '琥珀', info: '天蓝',
  danger: '红色', violet: '紫色', slate: '石板',
}

function ProfileCard() {
  const { me, refreshMe } = useStore()
  const { push } = useToast()
  const [username, setUsername] = useState(me?.user.username ?? '')
  const [preset, setPreset] = useState(me?.avatar?.preset ?? 'accent')
  const [text, setText] = useState(me?.avatar?.text ?? '')
  const [curPw, setCurPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [newPw2, setNewPw2] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const presets = ['accent', 'ok', 'warn', 'info', 'danger', 'violet', 'slate']

  const saveProfile = async () => {
    setBusy('profile')
    try {
      const r = await api.patch<{ username: string }>('/api/me/profile', {
        username, avatar: { preset, text },
      })
      await refreshMe()
      push('ok', `已保存：${r.username}`)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const changePw = async () => {
    if (newPw !== newPw2) { push('err', '两次输入的新密码不一致'); return }
    if (newPw.length < 10) { push('err', '新密码至少 10 位'); return }
    setBusy('pw')
    try {
      await api.post('/api/me/password', { current: curPw, new: newPw })
      push('ok', '密码已修改，请重新登录')
      window.location.reload()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  return (
    <Card>
      <CardHeader title="我的账户" icon={<UserRound size={13} />}
        subtitle="头像、用户名与密码" />
      <div className="space-y-3 p-4">
        <div className="flex items-center gap-3">
          <Avatar name={username} avatar={{ preset, text }} size={44} />
          <div className="min-w-0 flex-1">
            <Field label="头像配色">
              <div className="flex flex-wrap gap-1.5">
                {presets.map((p) => (
                  <button key={p} onClick={() => setPreset(p)}
                    className={`rounded-md border px-2 py-1 text-[11px] ${preset === p ? 'border-accent text-accent' : 'border-line text-muted'}`}>
                    {AVATAR_LABEL[p] ?? p}
                  </button>
                ))}
              </div>
            </Field>
          </div>
        </div>
        <Field label="头像文字" hint="最多 4 个字符；留空则显示用户名首字母">
          <input className="input" maxLength={4} value={text} onChange={(e) => setText(e.target.value)} placeholder="如 A 或 管" />
        </Field>
        <Field label="用户名" hint="字母/数字/_.-，2-32 位；修改后下次登录生效">
          <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} />
        </Field>
        <button className="btn-primary btn-sm" disabled={busy === 'profile'} onClick={() => void saveProfile()}>
          {busy === 'profile' ? <Spinner /> : null} 保存资料
        </button>

        <div className="border-t border-line pt-3">
          <div className="mb-2 text-[12px] font-medium">修改密码</div>
          <div className="space-y-2">
            <input className="input" type="password" placeholder="当前密码" value={curPw}
              autoComplete="current-password" onChange={(e) => setCurPw(e.target.value)} />
            <div className="grid gap-2 sm:grid-cols-2">
              <input className="input" type="password" placeholder="新密码（≥10 位）" value={newPw}
                autoComplete="new-password" onChange={(e) => setNewPw(e.target.value)} />
              <input className="input" type="password" placeholder="确认新密码" value={newPw2}
                autoComplete="new-password" onChange={(e) => setNewPw2(e.target.value)} />
            </div>
            <button className="btn-outline btn-sm" disabled={busy === 'pw'} onClick={() => void changePw()}>
              {busy === 'pw' ? <Spinner /> : null} 更新密码
            </button>
          </div>
        </div>
      </div>
    </Card>
  )
}
