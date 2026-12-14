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
          {/* 静态段优先于动态段：/cores/argo 走 Argo 自己的工作区 */}
          <Route path="/cores/argo" element={<ArgoWorkspace />} />
          {/* 伪装页（landing）是 PCC 的服务、不是内核：独立在 /services/* 下。
              它只在服务端实例存在（client 实例没有入口层，后端会 403）。 */}
          {isServer && <Route path="/services/landing" element={<LandingWorkspace />} />}
          <Route path="/cores/:projectId" element={<KernelWorkspace />} />
          <Route path="/setup" element={<Setup />} />
          <Route path="/subscription" element={<Subscription />} />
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
          {isServer && <Route path="/deploy" element={<Deploy />} />}
          {isServer && <Route path="/sharing" element={<Sharing />} />}
          {!isServer && <Route path="/egress" element={<Egress />} />}

          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </Suspense>
  )
}
