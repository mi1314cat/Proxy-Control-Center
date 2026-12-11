import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Globe, Info, Link2, Server, Terminal, UserRound } from 'lucide-react'
import { api, fmtBytes } from '../lib/api'
import { useStore } from '../lib/store'
import { Avatar, Badge, Card, CardHeader, CopyButton, EmptyState, Field, Help, KV, PageHeader, ProjectMark, SectionTitle, Spinner, Toggle, useToast } from '../components/ui'
import { AppearanceCard } from '../components/AppearanceCard'

interface SystemInfo {
  server: {
    version: { version: string; codename: string; commit: string; protocol_version: number }
    bind: string; port: number; public_base_url: string
    /** 对外地址的来源：settings（设置里填的）/ env（启动环境变量）/ auto */
    public_url_source?: string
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

      {/* ------------------------------------------------ 外观与品牌（Task 1） */}
      <SectionTitle>外观与品牌</SectionTitle>
      <AppearanceCard />

      {/* ------------------------------------------------ 伪装页服务（端口回避 + 可见） */}
      {role === 'server' && (
        <>
          <SectionTitle>伪装页服务</SectionTitle>
          <LandingCard />
        </>
      )}

      {/* ------------------------------------------------ 日志保留（Task A） */}
      <SectionTitle>日志</SectionTitle>
      <LogRetentionCard />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="控制中心" subtitle="服务端运行信息" icon={<Info size={13} />} />
          <div className="space-y-0.5 p-4">
            <KV k="版本" v={`v${info?.server.version.version ?? me?.version.version} (${info?.server.version.codename ?? me?.version.codename})`} />
            <KV k="提交" v={info?.server.version.commit || '—'} mono />
            <KV k="监听" v={`${info?.server.bind ?? '—'}:${info?.server.port ?? '—'}`} mono />
            <KV k="对外地址（生效值）" mono v={
              <span title={PUBLIC_URL_SOURCE[info?.server.public_url_source ?? 'auto'] ?? ''}>
                {info?.server.public_base_url || '未设置'}
              </span>
            } />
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
          subtitle="统一安装脚本：服务端 Web（Server）/ 客户端 Web（Client）"
          help={{ what: "命令行管理入口：proxyctl。安装管理中心与安装代理内核是两个不同的操作，互不隐含。" }} />
        <div className="space-y-3 p-4">
          <div className="code-block rounded-lg p-3">
            <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-code-ok">
{installCmd}
            </pre>
            <div className="mt-2 flex justify-end"><CopyButton text={installCmd} label="复制" /></div>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="rounded-lg border border-line p-3">
              <div className="flex items-center gap-1.5 text-[12px] font-medium">Server · 服务端 Web
                <Help what="只装在服务端机上。管理四个服务端内核、一键部署与四合一订阅。" />
              </div>
            </div>
            <div className="rounded-lg border border-line p-3">
              <div className="flex items-center gap-1.5 text-[12px] font-medium">Client · 客户端 Web
                <Help what="只装在客户端机上。管理四个原生客户端、订阅同步与本机出口。" />
              </div>
            </div>
          </div>

        </div>
      </Card>

      <Card>
        <CardHeader title="项目清单" subtitle="manifests/projects/*.json — 决定可调用哪些原项目入口" />
        {manifestErrors.length > 0 && (
          <div className="tone-danger border-b border-line/70 px-4 py-2 text-[11px]">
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
                  {/* 只有四个代理内核有「内核工作区」；共享服务 / 隧道不往 /cores/<id> 链，
                      免得把隧道点成内核页。分类来自清单的 category（不靠 id 猜）。 */}
                  {p.category === 'kernel' ? (
                    <Link to={`/cores/${p.id}`} className="text-[12.5px] font-medium hover:text-accent">
                      {p.name}
                    </Link>
                  ) : (
                    <span className="text-[12.5px] font-medium">{p.name}</span>
                  )}
                  <div className="truncate font-mono text-[10px] text-muted">{p.repository}</div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {(['server', 'client'] as const).map((r) => (
                  <Badge key={r} tone={p.roles[r]?.supported ? 'ok' : 'neutral'}>
                    {r === 'server' ? '服务端' : '客户端'} {p.roles[r]?.supported ? '✓' : '✕'}
                  </Badge>
                ))}
                <Badge tone={p.category === 'kernel' ? 'accent' : 'neutral'}>
                  {p.category_label || (p.category === 'kernel' ? '内核' : p.category)}
                </Badge>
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
          <p className="tone-ok flex items-center gap-1.5">
            <CheckCircle2 size={13} /> 同一台机器只安装一个角色，两个角色的配置、数据库、端口完全独立。
          </p>
          <p className="tone-ok flex items-center gap-1.5">
            <CheckCircle2 size={13} /> 初始密码保存在 <span className="mono">initial-admin</span>（0600，仅 root），改密后自动销毁。
          </p>
        </div>
      </Card>
    </div>
  )
}


/* ------------------------------------------------------------------ 站点地址 */
function SiteCard() {
  const { me, site } = useStore()
  const { push } = useToast()
  const [publicUrl, setPublicUrl] = useState(site.public_url ?? '')
  const [busy, setBusy] = useState(false)
  const isAdmin = me?.user.role === 'admin'

  useEffect(() => { setPublicUrl(site.public_url ?? '') }, [site.public_url])

  const save = async () => {
    setBusy(true)
    try {
      // 只改对外地址：品牌名/副标题已经归到「外观与品牌」一节
      await api.put('/api/system/settings', { public_url: publicUrl })
      push('ok', '对外地址已保存')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  return (
    <Card>
      <CardHeader title="站点地址" icon={<Link2 size={13} />}
        subtitle={isAdmin ? '生成订阅链接用的对外地址' : '仅管理员可修改'} />
      <div className="space-y-3 p-4">
        <Field label="对外地址"
          hint="例如 https://203.0.113.10:18788">
          <input className="input" value={publicUrl} disabled={!isAdmin}
            onChange={(e) => setPublicUrl(e.target.value)}
            placeholder="https://<公网IP或域名>:<端口>" />
        </Field>
        <div className="flex items-center gap-2">
          <button className="btn-primary btn-sm" disabled={!isAdmin || busy} onClick={() => void save()}>
            {busy ? <Spinner /> : null} 保存
          </button>
          <Help what="保存后，「控制中心」里的「对外地址（生效值）」会同步更新。" />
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
        <Field label="头像文字" hint="最多 4 个字符，留空显示用户名首字母">
          <input className="input" maxLength={4} value={text} onChange={(e) => setText(e.target.value)} placeholder="如 A 或 管" />
        </Field>
        <Field label="用户名" hint="字母 / 数字 / _.-，2-32 位">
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

/* ------------------------------------------------------------------ 日志保留（Task A）
 * 用户原话："日志在面板上最好有个控制，以防存储爆满，比如 7 天一循环，我可以设置。"
 *
 * 这里只做三件事，其余交给后端（server/pcc/oplog.py）：
 *   1. 显示真实占用（行数 / 错误行 / 估算字节 / 数据库文件大小），不编数字；
 *   2. 让管理员设保留天数、最大行数、错误日志单独保留更久、自动清理开关；
 *   3. "预览清理"先看会删多少，"立即清理"才真删（即使关了自动清理也能手动清）。
 *
 * 普通用户只读（后端 PUT 有 admin 门控，前端禁用控件只是体验）。
 */
interface OplogSettings {
  retention_days: number
  max_rows: number
  error_retention_days: number
  auto_prune: boolean
  retention_choices: number[]
  error_retention_choices: number[]
  last_prune_at: number | null
  last_prune: { ts: number; by_age: number; by_error_age: number; by_cap: number
    remaining: number } | null
}
interface OplogStats {
  rows: number; errors: number; bytes: number; avg_row_bytes: number
  db_size: number; max_rows: number; estimate_at_cap: number | null
  oldest: number | null; newest: number | null; note: string
  per_kernel: { kernel: string; count: number }[]
}
interface PruneResult {
  dry_run: boolean; by_age: number; by_error_age: number; by_cap: number
  freed_bytes_est: number; remaining: number
}

const DAY_LABEL: Record<number, string> = { 0: '永久保留' }

/** 对外地址的来源（「控制中心」只读区旁边的一句话）。 */
const PUBLIC_URL_SOURCE: Record<string, string> = {
  settings: '来源：本页「站点地址」里保存的值',
  env: '来源：启动时的环境变量 PCC_PUBLIC_BASE_URL',
  auto: '还没设置：按当前访问地址生成',
}

/* ------------------------------------------------------------------ 伪装页服务
 * 用户原话："我们的服务一定要有端口回避这个东西。在面板中，我也可以看到、观察到
 * 这些东西。这个端口一定不要，不要写死。"
 *
 * 这一行必须让人一眼看懂三件事：
 *   1. 服务在不在跑、实际听到哪个端口；
 *   2. 你设的是哪个端口、有没有被回避；
 *   3. 谁占了首选端口（能定位到时给 comm(pid)）。
 * 换端口走后端 POST /api/landing/port：先探测再写，被占用直接 409。
 */
interface LandingOwner { pid: number; comm: string; cmdline: string }
interface LandingStatus {
  running: boolean
  bind: string
  host: string
  port: number
  requested: number
  bound: number
  fallback_used: boolean
  occupied_by: LandingOwner | null
  port_source: 'settings' | 'fallback' | 'ephemeral'
  page_count: number
  requests_total: number
  reason?: string
}

const LANDING_SOURCE_LABEL: Record<LandingStatus['port_source'], string> = {
  settings: '首选端口',
  fallback: '自动回避 (+1..+9)',
  ephemeral: '系统临时端口',
}

function landingLine(st: LandingStatus): string {
  if (!st.running) {
    return st.requested
      ? `未运行（首选端口 ${st.requested}，启动时自动回避占用）`
      : '未运行'
  }
  const who = st.occupied_by
    ? `${st.occupied_by.comm || '未知进程'}${st.occupied_by.pid ? `(pid ${st.occupied_by.pid})` : ''}`
    : '其他进程'
  if (st.port_source === 'ephemeral') {
    return `运行中 · ${st.bind}（${st.requested} 及后续端口都被占用，已退到系统临时端口）`
  }
  if (st.fallback_used) {
    return `运行中 · ${st.bind}（${st.requested} 被 ${who} 占用，已自动回避）`
  }
  return `运行中 · ${st.bind}（你设的是 ${st.requested}，未被回避）`
}

function LandingCard() {
  const { me } = useStore()
  const { push } = useToast()
  const isAdmin = me?.user.role === 'admin'
  const [st, setSt] = useState<LandingStatus | null>(null)
  const [port, setPort] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState('')

  const load = async () => {
    try {
      const r = await api.get<LandingStatus>('/api/landing/status')
      setSt(r)
      setPort(String(r.requested || r.port || ''))
      setError('')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }
  useEffect(() => { void load() }, [])

  const change = async () => {
    const n = Number(port)
    if (!Number.isInteger(n) || n < 1024 || n > 65535) {
      push('err', '端口必须是 1024-65535 的整数')
      return
    }
    setBusy('port')
    try {
      const r = await api.post<LandingStatus>('/api/landing/port', { port: n })
      await load()
      push('ok', r.running
        ? `伪装页已切到 ${r.bind}`
        : `已记为下次启动的首选端口 ${n}`)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  return (
    <Card>
      <CardHeader title="本地静态伪装页" icon={<Globe size={13} />}
        subtitle="单例服务，只听 127.0.0.1；端口不写死，被占用时自动回避" />
      <div className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
          <span className="text-muted">伪装页服务：</span>
          <span className={st?.running ? 'tone-ok' : 'text-muted'}>●</span>
          <span className="font-medium">{st ? landingLine(st) : '读取中…'}</span>
          {st?.fallback_used && st.occupied_by?.cmdline && (
            <span className="font-mono text-[10px] text-muted" title={st.occupied_by.cmdline}>
              占用者：{st.occupied_by.cmdline}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[10.5px] text-muted">
          <span>页面 {st?.page_count ?? 0} 个</span>
          <span>累计请求 {st?.requests_total ?? 0} 次</span>
          <span title="settings=首选即命中 / fallback=+1..+9 回避 / ephemeral=系统临时端口">
            端口来源 {LANDING_SOURCE_LABEL[st?.port_source ?? 'settings']}
          </span>
        </div>
        {error && <div className="tone-danger text-[11px]">{error}</div>}
        <Field label="换端口" hint="1024-65535；先探测占用再写，被 PCC/内核占用会被拒绝">
          <div className="flex items-center gap-2">
            <input className="input" inputMode="numeric" value={port}
              disabled={!isAdmin}
              onChange={(e) => setPort(e.target.value.replace(/[^0-9]/g, ''))}
              placeholder="18080" />
            <button className="btn-primary btn-sm" disabled={!isAdmin || busy === 'port'}
              onClick={() => void change()}>
              {busy === 'port' ? <Spinner /> : null} 换端口
            </button>
            <Help what="服务在跑就当场切过去；没在跑就只记录为下次启动的首选端口。端口被占用时不会写设置。" />
          </div>
        </Field>
      </div>
    </Card>
  )
}

function LogRetentionCard() {
  const { me } = useStore()
  const { push } = useToast()
  const isAdmin = me?.user.role === 'admin'
  const [cfg, setCfg] = useState<OplogSettings | null>(null)
  const [stats, setStats] = useState<OplogStats | null>(null)
  const [days, setDays] = useState(7)
  const [errorDays, setErrorDays] = useState(30)
  const [maxRows, setMaxRows] = useState(50000)
  const [autoPrune, setAutoPrune] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [preview, setPreview] = useState<PruneResult | null>(null)

  const load = async () => {
    try {
      const r = await api.get<{ settings: OplogSettings; stats: OplogStats }>('/api/oplog/settings')
      setCfg(r.settings); setStats(r.stats)
      setDays(r.settings.retention_days)
      setErrorDays(r.settings.error_retention_days)
      setMaxRows(r.settings.max_rows)
      setAutoPrune(r.settings.auto_prune)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }
  useEffect(() => { void load() }, [])

  const save = async () => {
    setBusy('save')
    try {
      const r = await api.put<{ ok: boolean; notes?: string[]; stats: OplogStats }>(
        '/api/oplog/settings',
        { retention_days: days, error_retention_days: errorDays,
          max_rows: maxRows, auto_prune: autoPrune })
      setStats(r.stats)
      push('ok', (r.notes && r.notes[0]) || '保留策略已保存')
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const runPrune = async (dryRun: boolean) => {
    setBusy(dryRun ? 'preview' : 'prune')
    try {
      const r = await api.post<PruneResult>('/api/oplog/prune', { dry_run: dryRun })
      setPreview(r)
      if (dryRun) {
        push('ok', `预览：到期限 ${r.by_age + r.by_error_age} 条、超行数 ${r.by_cap} 条会被清掉`)
      } else {
        push('ok', `已清理，剩余 ${r.remaining} 条`)
        await load()
      }
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const choices = cfg?.retention_choices ?? [1, 3, 7, 14, 30, 0]
  const errChoices = cfg?.error_retention_choices ?? [3, 7, 14, 30, 90, 0]
  return (
    <Card>
      <CardHeader title="日志保留" icon={<Info size={13} />}
        subtitle={isAdmin ? '操作日志的保留天数、最大行数与自动清理' : '仅管理员可修改'} />
      <div className="grid gap-4 p-4 lg:grid-cols-2">
        <div className="space-y-3">
          <Field label={<>保留天数
            <Help name="保留天数" what="超过这个天数的操作日志会被清理；0 = 永久保留。" /></>}>
            <select className="input" value={days} disabled={!isAdmin}
              onChange={(e) => setDays(Number(e.target.value))}>
              {choices.map((d) => (
                <option key={d} value={d}>
                  {d === 0 ? '永久保留' : `${d} 天`}
                </option>
              ))}
            </select>
          </Field>
          <Field label={<>错误日志单独保留更久
            <Help name="错误日志保留" what="失败、超时、回滚的行单独按这个天数保留；只能比普通日志长。" /></>}>
            <select className="input" value={errorDays} disabled={!isAdmin}
              onChange={(e) => setErrorDays(Number(e.target.value))}>
              {errChoices.map((d) => (
                <option key={d} value={d}>
                  {DAY_LABEL[d] ?? `${d} 天`}
                </option>
              ))}
            </select>
          </Field>
          <Field label={<>最大行数
            <Help name="最大行数" what="日志总行数上限，超过就删最旧的；0 = 不限。5 万行大约几十 MB。" /></>}>
            <input className="input" type="number" min={0} step={1000} value={maxRows}
              disabled={!isAdmin}
              onChange={(e) => setMaxRows(Number(e.target.value))} />
          </Field>
          <div className="flex items-center gap-2">
            <Toggle checked={autoPrune} onChange={setAutoPrune}
              label="自动清理" />
            <Help what="关掉后只有「立即清理」会删。" />
          </div>
          <div className="flex flex-wrap gap-2">
            <button className="btn-primary btn-sm" disabled={!isAdmin || busy === 'save'}
              onClick={() => void save()}>
              {busy === 'save' ? <Spinner /> : null} 保存
            </button>
            <button className="btn-outline btn-sm" disabled={busy === 'preview'}
              onClick={() => void runPrune(true)}>
              {busy === 'preview' ? <Spinner /> : null} 预览清理
            </button>
            <button className="btn-danger-ghost btn-sm" disabled={!isAdmin || busy === 'prune'}
              onClick={() => void runPrune(false)}>
              {busy === 'prune' ? <Spinner /> : null} 立即清理
            </button>
          </div>
          {preview && (
            <div className="rounded-lg border border-line p-2.5 text-[10.5px] leading-relaxed text-muted">
              最近一次{preview.dry_run ? '预览' : '清理'}：到期限 {preview.by_age} 条、
              错误行到期 {preview.by_error_age} 条、超行数 {preview.by_cap} 条，
              预计释放 {fmtBytes(preview.freed_bytes_est)}，剩余 {preview.remaining} 条。
            </div>
          )}
        </div>

        <div className="space-y-0.5">
          <KV k="日志行数" v={String(stats?.rows ?? 0)} />
          <KV k="其中错误/回滚" v={String(stats?.errors ?? 0)} />
          <KV k="估算占用" v={stats ? fmtBytes(stats.bytes) : '—'} />
          <KV k="数据库文件" v={stats ? fmtBytes(stats.db_size) : '—'} />
          <KV k="平均每行" v={stats ? fmtBytes(stats.avg_row_bytes) : '—'} />
          <KV k="上限估算" v={stats?.estimate_at_cap != null
            ? fmtBytes(stats.estimate_at_cap) : '不限'} />
          <KV k="最早一条" v={stats?.oldest ? fmtDate(stats.oldest) : '—'} />
          <KV k="上次自动清理" v={cfg?.last_prune_at ? fmtDate(cfg.last_prune_at) : '还没跑过'} />
          <div className="pt-2 text-[10.5px] leading-relaxed text-muted">
            {stats?.note || ''}
          </div>
          {stats && stats.per_kernel.length > 0 && (
            <div className="pt-2">
              <div className="label">按内核分布</div>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {stats.per_kernel.map((k) => (
                  <Badge key={k.kernel} tone="neutral">{k.kernel}: {k.count}</Badge>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </Card>
  )
}

function fmtDate(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}
