import React from 'react'
import { Download } from 'lucide-react'
import { useStore } from '../lib/store'
import { Badge, PageHeader } from '../components/ui'
import { KernelInstallPanel } from '../components/KernelInstall'

/**
 * 一键安装（Client 角色）。
 *
 * 客户端没有「协议部署」的概念：这里只负责调用三个原项目自己的**客户端安装脚本**，
 * 把内核与服务文件装好。装完后由「订阅管理」把配置同步下来。
 */
export default function Setup() {
  const { role } = useStore()
  const isClient = role === 'client'

  return (
    <div className="space-y-4">
      <PageHeader
        title={isClient ? '一键安装' : '安装内核'}
        subtitle={isClient
          ? '安装三个客户端内核与服务文件（不含协议/节点配置）'
          : '安装三个服务端内核与服务文件；装好后即可进行一键全协议部署'}
        badge={<Badge tone={isClient ? 'info' : 'accent'}>{isClient ? 'Client' : 'Server'}</Badge>}
      />

      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        <Download size={12} className="mr-1 inline" />
        安装动作来自各项目清单（`core.install.{isClient ? 'client' : 'server'}`），
        实际执行的是**原项目自己的安装脚本**；PCC 只负责调用与展示结果。
        {isClient && '安装完成后，请到「订阅管理」保存四合一订阅并同步配置。'}
      </div>

      <KernelInstallPanel />
    </div>
  )
}
