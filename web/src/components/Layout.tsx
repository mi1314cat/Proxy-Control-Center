import React, { useEffect, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import clsx from 'clsx'
import {
  LayoutDashboard, Server, Boxes, Network, FlaskConical, Share2, ListChecks,
  Cpu, Settings, Moon, Sun, LogOut, Menu, X, Activity, ShieldCheck,
} from 'lucide-react'
import { KeyRound, MonitorSmartphone, Router, Terminal as TerminalIcon } from 'lucide-react'
import { useStore, useTheme } from '../lib/store'
import { Badge, ProjectMark } from './ui'

const NAV = [
  {
    label: '总览', items: [
      { to: '/', icon: LayoutDashboard, text: '仪表盘', end: true },
      { to: '/hosts', icon: Server, text: '主机管理' },
    ],
  },
  {
    label: '代理资源', items: [
      { to: '/cores', icon: Boxes, text: '内核管理' },
      { to: '/nodes', icon: Network, text: '节点管理' },
      { to: '/clients', icon: MonitorSmartphone, text: '客户端' },
      { to: '/lan', icon: Router, text: '局域网分发' },
      { to: '/pull', icon: KeyRound, text: '拉取配置' },
    ],
  },
  {
    label: '操作', items: [
      { to: '/console', icon: TerminalIcon, text: '交互终端' },
      { to: '/studio', icon: FlaskConical, text: '协议工作台' },
      { to: '/create', icon: Cpu, text: '创建节点' },
      { to: '/operations', icon: ListChecks, text: '任务与日志' },
    ],
  },
  {
    label: '服务', items: [
      { to: '/sharing', icon: Share2, text: '分享服务' },
    ],
  },
  {
    label: '系统', items: [
      { to: '/security', icon: ShieldCheck, text: '安全与审计' },
      { to: '/settings', icon: Settings, text: '设置' },
    ],
  },
]

export default function Layout() {
  const { me, projects, hosts, connected, logout } = useStore()
  const { theme, toggle } = useTheme()
  const [open, setOpen] = useState(false)
  const loc = useLocation()

  useEffect(() => { setOpen(false) }, [loc.pathname])

  const online = hosts.filter((h) => h.online).length
  const offline = hosts.length - online
  // 交互终端是整页工作区：主区域不滚动、不加内边距，让三块区域自己分配高度。
  const fullBleed = loc.pathname === '/console'

  return (
    <div className="flex h-screen overflow-hidden bg-bg text-ink">
      {/* mobile backdrop */}
      {open && (
        <div className="fixed inset-0 z-30 bg-black/50 lg:hidden" onClick={() => setOpen(false)} />
      )}

      <aside className={clsx(
        'fixed inset-y-0 left-0 z-40 flex w-64 shrink-0 flex-col border-r border-line bg-surface',
        'transition-transform duration-200 lg:static lg:translate-x-0',
        open ? 'translate-x-0' : '-translate-x-full')}>
        <div className="flex h-14 items-center gap-2.5 border-b border-line px-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent text-sm font-black text-white">
            P
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13px] font-semibold leading-tight">Proxy Control Center</div>
            <div className="truncate text-[10px] text-muted">统一代理基础设施</div>
          </div>
          <button className="btn-ghost btn-sm lg:hidden" onClick={() => setOpen(false)}>
            <X size={16} />
          </button>
        </div>

        <nav className="flex-1 overflow-y-auto px-2 py-3 scroll-thin">
          {NAV.map((group) => (
            <div key={group.label} className="mb-4">
              <div className="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-widest text-muted/70">
                {group.label}
              </div>
              <div className="space-y-0.5">
                {group.items.map((it) => (
                  <NavLink key={it.to} to={it.to} end={it.end}
                    className={({ isActive }) => clsx(
                      'flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors',
                      isActive ? 'bg-accent/12 text-accent' : 'text-muted hover:bg-elevated hover:text-ink')}>
                    <it.icon size={16} strokeWidth={2} />
                    <span className="flex-1 truncate">{it.text}</span>
                  </NavLink>
                ))}
              </div>
            </div>
          ))}

          <div className="mb-4">
            <div className="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-widest text-muted/70">
              内核
            </div>
            <div className="space-y-0.5">
              {projects.filter((p) => p.kind !== 'service').map((p) => (
                <NavLink key={p.id} to={`/cores/${p.id}`}
                  className={({ isActive }) => clsx(
                    'flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-[13px] transition-colors',
                    isActive ? 'bg-accent/12 text-accent' : 'text-muted hover:bg-elevated hover:text-ink')}>
                  <ProjectMark projectId={p.id} name={p.name} size="sm" />
                  <span className="flex-1 truncate">{p.name}</span>
                </NavLink>
              ))}
              {projects.length === 0 && (
                <div className="px-2.5 py-1.5 text-xs text-muted">清单未加载</div>
              )}
            </div>
          </div>
        </nav>

        <div className="border-t border-line px-3 py-3">
          <div className="mb-2 flex items-center justify-between text-[11px] text-muted">
            <span className="flex items-center gap-1.5">
              <span className={clsx('h-1.5 w-1.5 rounded-full',
                connected ? 'bg-emerald-500 live-dot' : 'bg-red-500')} />
              {connected ? '实时连接' : '未连接'}
            </span>
            <span>{online}/{hosts.length} 在线</span>
          </div>
          {offline > 0 && (
            <div className="mb-2">
              <Badge tone="bad">{offline} 台客户端离线</Badge>
            </div>
          )}
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-full bg-elevated text-[11px] font-semibold">
              {me?.user.username?.[0]?.toUpperCase() ?? '?'}
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[12px] font-medium">{me?.user.username}</div>
              <div className="truncate text-[10px] text-muted">
                v{me?.version.version} · {me?.user.role}
              </div>
            </div>
            <button className="btn-ghost btn-sm" title="切换主题" onClick={toggle}>
              {theme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}
            </button>
            <button className="btn-ghost btn-sm" title="退出登录" onClick={() => void logout()}>
              <LogOut size={14} />
            </button>
          </div>
        </div>
      </aside>

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="z-20 flex h-14 shrink-0 items-center gap-3 border-b border-line bg-bg/85 px-4 backdrop-blur">
          <button className="btn-ghost btn-sm lg:hidden" onClick={() => setOpen(true)}>
            <Menu size={18} />
          </button>
          <div className="min-w-0 flex-1 truncate text-sm font-medium">{pageTitle(loc.pathname)}</div>
          <div className="flex items-center gap-2 text-[11px] text-muted">
            <span className={clsx('h-1.5 w-1.5 rounded-full',
              connected ? 'bg-emerald-500' : 'bg-red-500')} />
            <span className="hidden sm:inline">{connected ? 'SSE 已连接' : 'SSE 断开'}</span>
          </div>
        </header>
        <main
          className={clsx(
            'min-h-0 min-w-0 flex-1',
            fullBleed ? 'flex flex-col overflow-hidden' : 'overflow-y-auto px-4 py-5 sm:px-6',
          )}
          key={loc.pathname}
        >
          <Outlet />
        </main>
      </div>
    </div>
  )
}

function pageTitle(path: string): string {
  if (path === '/') return '仪表盘'
  if (path.startsWith('/hosts/')) return '主机详情'
  if (path === '/hosts') return '主机管理'
  if (path.startsWith('/cores/')) return '内核详情'
  if (path === '/cores') return '内核管理'
  if (path === '/nodes') return '节点管理'
  if (path === '/sharing') return '分享服务'
  if (path === '/studio') return '协议工作台'
  if (path === '/create') return '创建节点'
  if (path === '/operations') return '任务与日志'
  if (path === '/pull') return '拉取配置'
  if (path === '/clients') return '客户端'
  if (path === '/lan') return '局域网分发'
  if (path === '/console') return '交互终端'
  if (path === '/security') return '安全与审计'
  if (path === '/settings') return '设置'
  return 'Proxy Control Center'
}
