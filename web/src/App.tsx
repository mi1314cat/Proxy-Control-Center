import React from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { useStore } from './lib/store'
import { Spinner } from './components/ui'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import Hosts from './pages/Hosts'
import HostDetail from './pages/HostDetail'
import Cores from './pages/Cores'
import CoreDetail from './pages/CoreDetail'
import Nodes from './pages/Nodes'
import Sharing from './pages/Sharing'
import Studio from './pages/Studio'
import Create from './pages/Create'
import Operations from './pages/Operations'
import ServerInfo from './pages/ServerInfo'
import Security from './pages/Security'
import Settings from './pages/Settings'

export default function App() {
  const { me, loading } = useStore()

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center gap-3 text-sm text-muted">
        <Spinner /> 正在连接控制中心…
      </div>
    )
  }
  if (!me) return <Login />

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Dashboard />} />
        <Route path="/hosts" element={<Hosts />} />
        <Route path="/hosts/:id" element={<HostDetail />} />
        <Route path="/cores" element={<Cores />} />
        <Route path="/cores/:projectId" element={<CoreDetail />} />
        <Route path="/nodes" element={<Nodes />} />
        <Route path="/sharing" element={<Sharing />} />
        <Route path="/studio" element={<Studio />} />
        <Route path="/create" element={<Create />} />
        <Route path="/operations" element={<Operations />} />
        <Route path="/server" element={<ServerInfo />} />
        <Route path="/security" element={<Security />} />
        <Route path="/settings" element={<Settings />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}
