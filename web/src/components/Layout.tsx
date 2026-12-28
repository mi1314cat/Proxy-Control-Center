import React, { Suspense, useEffect, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import clsx from 'clsx'
import {
  LayoutDashboard, Boxes, Rocket, Link2, Share2, ListChecks, Settings,
  Moon, Sun, LogOut, Menu, X, TerminalSquare, Plug, Download, Cloud, Globe, Bot,
  Server, ShieldCheck, MonitorSmartphone,
  type LucideIcon,
} from 'lucide-react'
import { useStore, useTheme } from '../lib/store'
import { Avatar, Badge } from './ui'
import { BrandMark } from './BrandMark'
import { PageSkeleton, RouteProgress } from './Loading'

interface NavItem { to: string; icon: LucideIcon; text: string; end?: boolean; adminOnly?: boolean }
interface NavGroup { label?: string; items: NavItem[] }

/** Server Web 主导航（目标 IA：资源 / 公共服务 / 运维 / 系统）。 */
const SERVER_NAV: NavGroup[] = [
  { items: [
    { to: '/', icon: LayoutDashboard, text: '总览', end: true },
  ] },
  { label: '资源', items: [
    { to: '/cores', icon: Boxes, text: '内核管理' },
    /* 服务器/客户端管理：当前版本单机双角色，页面如实说明只列本机。 */
    { to: '/hosts', icon: Server, text: '服务器与客户端' },
    { to: '/deploy', icon: Rocket, text: '部署与安装' },
  ] },
  { label: '公共服务', items: [
    { to: '/subscription', icon: Link2, text: '统一订阅' },
    { to: '/sharing', icon: Share2, text: '分享服务' },
    /* 伪装页（landing）不是内核，是 PCC 自己的单例静态服务。 */
    { to: '/services/landing', icon: Globe, text: '伪装页', end: true },
    /* Argo 有自己的工作区（/cores/argo）。 */
    { to: '/cores/argo', icon: Cloud, text: '隧道（Argo）', end: true },
    { to: '/unified', icon: Boxes, text: '统一管理', end: true },
  ] },
  { label: '运维', items: [
    { to: '/operations', icon: ListChecks, text: '运维中心' },
  ] },
  { label: '系统', items: [
    /* 账号/密码/会话与审计入口；审计日志本身只在运维中心。 */
    { to: '/security', icon: ShieldCheck, text: '账号与安全' },
    /* MCP 接入：后端 auth="admin"，普通用户不显示入口。 */
    { to: '/system/mcp', icon: Bot, text: 'MCP 接入', adminOnly: true },
    { to: '/settings', icon: Settings, text: '系统设置' },
  ] },
]

/** Client Web 主导航（本机 / 运维 / 系统）。 */
const CLIENT_NAV: NavGroup[] = [
  { items: [
    { to: '/', icon: LayoutDashboard, text: '总览', end: true },
  ] },
  { label: '本机', items: [
    { to: '/cores', icon: Boxes, text: '内核管理' },
    { to: '/clients', icon: MonitorSmartphone, text: '客户端状态' },
    { to: '/setup', icon: Download, text: '一键安装' },
    { to: '/subscription', icon: Link2, text: '订阅管理' },
    { to: '/egress', icon: Plug, text: '代理出口' },
  ] },
  { label: '运维', items: [
    { to: '/operations', icon: ListChecks, text: '运维中心' },
  ] },
  { label: '系统', items: [
    { to: '/security', icon: ShieldCheck, text: '账号与安全' },
    { to: '/system/mcp', icon: Bot, text: 'MCP 接入', adminOnly: true },
    { to: '/settings', icon: Settings, text: '系统设置' },
  ] },
]

export default function Layout() {
  const { me, connected, logout, role, site, appearance } = useStore()
  const { theme, toggle } = useTheme()
  const [open, setOpen] = useState(false)
  const loc = useLocation()

  useEffect(() => { setOpen(false) }, [loc.pathname])

  const isServer = role === 'server'
  // adminOnly 入口只对管理员显示：MCP 管理接口是 auth="admin"，
  // 普通用户点进去只会看到一组 403（不给"点了才被拒"的体验）。
  const isAdmin = me?.user?.role === 'admin'
  const groups = (isServer ? SERVER_NAV : CLIENT_NAV)
    .map((g) => ({ ...g, items: g.items.filter((it) => !it.adminOnly || isAdmin) }))
    .filter((g) => g.items.length > 0)
  const fullBleed = loc.pathname === '/console'

  return (
    <div className="flex min-h-screen bg-bg text-ink">
      {open && <div className="fixed inset-0 z-30 bg-ink/25 backdrop-blur-[2px] lg:hidden" onClick={() => setOpen(false)} />}

      <aside className={clsx(
        'fixed inset-y-0 left-0 z-40 flex w-[228px] shrink-0 flex-col border-r border-line bg-surface',
        'transition-transform duration-200 lg:static lg:translate-x-0',
        open ? 'translate-x-0' : '-translate-x-full')}>
        {/* 品牌（logo 来自数据目录；没有则用主色字母块） */}
        <div className="flex h-14 items-center gap-2.5 border-b border-line px-4">
          <BrandMark size={28} className="rounded-lg" />
          <div className="min-w-0 flex-1 leading-tight">
            <div className="truncate text-[12.5px] font-semibold" title={site.title}>
              {appearance.brand || site.title || 'Proxy Control Center'}
            </div>
            <div className="truncate text-[10.5px] text-muted">
              {isServer ? 'Server · 服务端' : 'Client · 客户端'}
            </div>
          </div>
          <button className="btn-ghost btn-sm lg:hidden" onClick={() => setOpen(false)} aria-label="关闭菜单">
            <X size={15} />
          </button>
        </div>

        {/* 主导航 */}
        <nav className="flex-1 overflow-y-auto px-2 py-3 scroll-thin">
          {groups.map((g, gi) => (
            <div key={g.label ?? gi} className="mb-3">
              {g.label && (
                <div className="px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-faint">
                  {g.label}
                </div>
              )}
              <div className="space-y-0.5">
                {g.items.map((it) => (
                  <NavLink key={it.to} to={it.to} end={it.end}
                    className={({ isActive }) => clsx(
                      'flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors',
                      isActive
                        ? 'bg-accent-soft text-accent-ink'
                        : 'text-muted hover:bg-elevated hover:text-ink')}>
                    <it.icon size={15} strokeWidth={2} />
                    <span className="flex-1 truncate">{it.text}</span>
                  </NavLink>
                ))}
              </div>
            </div>
          ))}

          {/* 辅助入口：PTY 控制台不占主导航 */}
          <div className="mt-1 border-t border-line pt-2">
            <NavLink to="/console"
              className={({ isActive }) => clsx(
                'flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] transition-colors',
                isActive ? 'bg-elevated text-ink' : 'text-faint hover:bg-elevated hover:text-muted')}>
              <TerminalSquare size={14} strokeWidth={2} />
              <span className="flex-1 truncate">原生菜单 / 控制台</span>
            </NavLink>
          </div>
        </nav>

        {/* 副标题/一句话说明（登录页与侧栏下方同一份文案） */}
        {appearance.tagline && (
          <div className="px-3.5 pb-2 text-[10px] leading-relaxed text-faint">
            {appearance.tagline}
          </div>
        )}

        {/* 底部账户 */}
        <div className="border-t border-line px-3 py-2.5">
          <div className="mb-2 flex items-center gap-1.5 text-[10.5px] text-faint">
            <span className={clsx('h-1.5 w-1.5 rounded-full', connected ? 'bg-ok live-dot' : 'bg-danger')} />
            {connected ? '实时连接' : '连接断开'}
          </div>
          <div className="flex items-center gap-2">
            <Avatar name={me?.user.username} avatar={me?.avatar} size={26} />
            <div className="min-w-0 flex-1 leading-tight">
              <div className="truncate text-[12px] font-medium">{me?.user.username}</div>
              <div className="truncate text-[10px] text-faint"
                title={me ? `发布 ${me.version.pin || me.version.release || ''} · 提交 ${me.version.commit || '未知'}` : ''}>
                v{me?.version.version}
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
        {/* 页面切换：细进度条（不白屏） */}
        <RouteProgress />
        <header className="sticky top-0 z-20 flex h-12 shrink-0 items-center gap-3 border-b border-line bg-bg/85 px-4 backdrop-blur sm:px-6">
          <button className="btn-ghost btn-sm lg:hidden" onClick={() => setOpen(true)} aria-label="打开菜单">
            <Menu size={17} />
          </button>
          <div className="min-w-0 flex-1 truncate text-[12.5px] font-medium text-muted">
            {pageTitle(loc.pathname)}
          </div>
          <Badge tone={isServer ? 'accent' : 'info'}>
            {isServer ? 'Server' : 'Client'}
          </Badge>
        </header>
        <main
          className={clsx(
            'min-h-0 min-w-0 flex-1',
            fullBleed ? 'flex flex-col overflow-hidden' : 'overflow-y-auto px-4 py-5 sm:px-6',
          )}
          key={loc.pathname}
        >
          <div className={fullBleed ? 'flex min-h-0 flex-1 flex-col' : 'mx-auto w-full max-w-[1400px]'}>
            {/* 拆包后的页面 chunk 还没到时给骨架屏，而不是空白 */}
            <Suspense fallback={<PageSkeleton />}>
              <Outlet />
            </Suspense>
          </div>
        </main>
      </div>
    </div>
  )
}

function pageTitle(path: string): string {
  const map: Record<string, string> = {
    '/': '总览',
    '/cores': '内核管理',
    '/cores/argo': '隧道（Argo）',
    '/unified': '统一管理',
    '/services/landing': '伪装页',
    '/deploy': '部署与安装',
    '/subscription': '订阅',
    '/setup': '一键安装',
    '/sharing': '分享服务',
    '/hosts': '服务器与客户端',
    '/clients': '客户端状态',
    '/egress': '代理出口',
    '/operations': '运维中心',
    '/settings': '系统设置',
    '/security': '账号与安全',
    '/system/mcp': 'MCP 接入',
    '/console': '原生菜单 / 控制台',
  }
  if (path.startsWith('/cores/')) return '内核工作区'
  if (path.startsWith('/hosts/')) return '服务器详情'
  return map[path] ?? 'Proxy Control Center'
}
