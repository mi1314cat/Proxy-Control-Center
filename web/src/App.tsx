import React, { Suspense, lazy } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { useStore } from './lib/store'
import { Spinner } from './components/ui'
import { BootSkeleton, PageSkeleton } from './components/Loading'
import Login from './pages/Login'
import ChangePassword from './pages/ChangePassword'

/**
 * 首屏拆包（Task 3.1）：登录页与改密页是"未登录时的唯一入口"，保持同步引入；
 * 其余页面（含 Layout 外壳）一律 React.lazy —— 登录页只需要 react + router +
 * store + 表单组件，不把仪表盘/图表/控制台带进首屏。
 */
const Layout = lazy(() => import('./components/Layout'))
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Cores = lazy(() => import('./pages/Cores'))
const KernelWorkspace = lazy(() => import('./pages/KernelWorkspace'))
/** Argo 不是代理内核：它有自己的工作区（四块：安装与版本 / 隧道 / 新建 / 挂载与路由），
 *  不再套内核模板 —— 内核模板里那个「添加节点」对 Argo 从来就没有对应动作（P3）。 */
const ArgoWorkspace = lazy(() => import('./pages/ArgoWorkspace'))
const Unified = lazy(() => import('./pages/Unified'))
/** 伪装页（landing）不是内核：它是 PCC 自己的单例静态服务，路由放 /services/*。
 *  它有自己的工作区（状态与端口 / 页面管理 / Host 规则 / 谁能用它），
 *  不再只是「设置」页里的一行。 */
const LandingWorkspace = lazy(() => import('./pages/LandingWorkspace'))
const Deploy = lazy(() => import('./pages/Deploy'))
const Subscription = lazy(() => import('./pages/Subscription'))
const Sharing = lazy(() => import('./pages/Sharing'))
const Egress = lazy(() => import('./pages/Egress'))
const Setup = lazy(() => import('./pages/Setup'))
const Operations = lazy(() => import('./pages/Operations'))
const Settings = lazy(() => import('./pages/Settings'))
const Security = lazy(() => import('./pages/Security'))
const NodeConsole = lazy(() => import('./pages/NodeConsole'))
/** MCP 接入：外部 Agent 的独立入口（令牌 / 连接信息 / 调用日志）。
 *  它不是内核、也不是分发渠道，所以路由挂在「系统」下的 `/system/mcp`。 */
const McpAccess = lazy(() => import('./pages/McpAccess'))
const Hosts = lazy(() => import('./pages/Hosts'))
const Clients = lazy(() => import('./pages/Clients'))
const RouteNotice = lazy(() => import('./pages/RouteNotice'))

export default function App() {
  const { me, loading, role } = useStore()

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center gap-2.5 text-[13px] text-muted">
        <Spinner /> 正在连接控制中心…
      </div>
    )
  }
  if (!me) return <Login />
  if (me.must_change_password) return <ChangePassword forced />

  const isServer = role === 'server'

  return (
    <Suspense fallback={<BootSkeleton />}>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/" element={<Dashboard />} />
          <Route path="/cores" element={<Cores />} />
          {/* 静态段优先于动态段：/cores/argo 走 Argo 自己的工作区；页面内部按角色门控。 */}
          <Route path="/cores/argo" element={<ArgoWorkspace />} />
          <Route path="/unified" element={<Unified />} />
          {/* 伪装页（landing）是 PCC 的服务、不是内核：独立在 /services/* 下；页面内部按角色门控。 */}
          <Route path="/services/landing" element={<LandingWorkspace />} />
          <Route path="/cores/:projectId" element={<KernelWorkspace />} />
          {/* Server 的 /setup 合并到 /deploy（唯一安装入口）；Client 保留一键安装。 */}
          <Route path="/setup" element={isServer ? <Navigate to="/deploy" replace /> : <Setup />} />
          <Route path="/subscription" element={<Subscription />} />
          <Route path="/hosts" element={isServer ? <Hosts /> : (
            <RouteNotice title="服务器管理仅服务端可用"
              message="客户端实例只管理本机客户端；服务器列表与多机管理在 Server 实例。"
              links={[{ to: '/clients', label: '客户端状态' }]} />
          )} />
          <Route path="/hosts/:hostId" element={isServer ? <Hosts /> : (
            <RouteNotice title="服务器管理仅服务端可用"
              message="客户端实例不管理远程服务器。"
              links={[{ to: '/clients', label: '客户端状态' }]} />
          )} />
          <Route path="/clients" element={<Clients />} />
          <Route path="/operations" element={<Operations />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/security" element={<Security />} />
          {/* MCP 接入：服务端与客户端实例都可能有 MCP 端点（工具按角色裁剪），
              所以路由不按 isServer 分叉；页面本身要求管理员会话（后端 auth="admin"）。 */}
          <Route path="/system/mcp" element={<McpAccess />} />
          <Route path="/console" element={
            <Suspense fallback={<div className="p-6"><PageSkeleton cards={1} /></div>}>
              <NodeConsole />
            </Suspense>
          } />

          {/* 角色专属 */}
          <Route path="/deploy" element={isServer ? <Deploy /> : (
            <RouteNotice title="部署与安装仅服务端可用"
              message="安装服务端内核、建节点只在 Server 实例。客户端请用「一键安装」装客户端内核。"
              links={[{ to: '/setup', label: '一键安装' }, { to: '/cores', label: '内核管理' }]} />
          )} />
          <Route path="/sharing" element={isServer ? <Sharing /> : (
            <RouteNotice title="分享服务仅服务端可用"
              message="公共分享服务属于服务端实例；客户端不需要分享服务。"
              links={[{ to: '/cores', label: '内核管理' }]} />
          )} />
          {!isServer && <Route path="/egress" element={<Egress />} />}

          {/* 旧路径：明确解释去哪了，不再静默 Navigate 回总览。 */}
          <Route path="/nodes" element={(
            <RouteNotice title="节点管理已移入内核工作区"
              message="节点不再有独立页面：请到「内核管理」选择内核，在工作区的「节点」Tab 查看/创建/分享。"
              links={[{ to: '/cores', label: '去内核管理' }]} />
          )} />
          <Route path="/lan" element={(
            <RouteNotice title="局域网入口已并入客户端状态与运维中心"
              message="局域网分发摘要现在在「客户端状态」；本机监听端口在「运维中心」的局域网入口。"
              links={[{ to: '/clients', label: '客户端状态' }, { to: '/operations', label: '运维中心' }]} />
          )} />
          <Route path="/pull" element={(
            <RouteNotice title="拉取配置已并入订阅管理"
              message="客户端订阅/配置拉取统一在「订阅管理」；服务端订阅在「统一订阅」。"
              links={[{ to: '/subscription', label: '订阅管理' }]} />
          )} />
          <Route path="*" element={(
            <RouteNotice title="页面不存在"
              message="这个地址没有对应页面，可能是旧书签或输入有误。请从左侧导航进入。"
              links={[{ to: '/', label: '回总览' }]} />
          )} />
        </Route>
      </Routes>
    </Suspense>
  )
}
