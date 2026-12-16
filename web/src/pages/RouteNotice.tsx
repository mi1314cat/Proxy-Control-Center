import React from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, Compass } from 'lucide-react'
import { Card, PageHeader } from '../components/ui'

export interface NoticeLink { to: string; label: string }

/** 旧路径 / 无权限路由 / 未知路由的统一说明页。
 *
 *  以前未知路径静默 Navigate 回总览：用户点旧书签不知道为什么被丢回首页。
 *  这里至少说明「发生了什么、现在去哪」，不制造空白页。 */
export default function RouteNotice({ title, message, links = [] }: {
  title: string
  message: string
  links?: NoticeLink[]
}) {
  return (
    <div className="space-y-4">
      <PageHeader title={title} badge={<Compass size={14} className="text-muted" />} />
      <Card>
        <div className="space-y-3 p-5">
          <div className="text-[12.5px] leading-relaxed text-muted">{message}</div>
          {links.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {links.map((l, i) => (
                <Link key={l.to} to={l.to}
                  className={i === 0 ? 'btn-primary btn-sm' : 'btn-outline btn-sm'}>
                  {l.label} <ArrowRight size={12} />
                </Link>
              ))}
            </div>
          )}
        </div>
      </Card>
    </div>
  )
}
