/**
 * 跨视图联动：看板 / 资料库 / 复习 / 主页 / 设置之间互相通知「数据变了，重新拉一下」和跳转。
 *
 * 事件约定和三个基础函数（navigate / broadcast / onEchoEvent）在 composables/useEvents.ts 里；
 * 这里只是把我的视图用得到的两件事补上：
 *   - onRefresh：只关心某几个 scope、并且忽略自己发起的刷新；
 *   - takeNavigation：视图组件是在切换之后才挂载的，监听不到那次 echo:navigate，挂载后来这里取跳转参数
 *     （例如「数据与隐私」入口要打开设置页的 privacy 标签）。
 */
import {
  broadcast as fireBroadcast,
  navigate as fireNavigate,
  onEchoEvent,
} from '../composables/useEvents'
import type { NavigateDetail, RefreshDetail } from '../composables/useEvents'

export type NavPayload = NavigateDetail

let lastNav: { payload: NavigateDetail; at: number } | null = null

/** 跳到某个视图（可带预填文字 / 设置页标签）。 */
export function navigate(payload: NavigateDetail) {
  lastNav = { payload, at: Date.now() }
  fireNavigate(payload)
}

/** 我改了某个 scope 的数据，通知关心它的视图刷新。 */
export function broadcast(scope: Parameters<typeof fireBroadcast>[0], source: string) {
  fireBroadcast(scope, source)
}

/** 别的视图改了数据时重新加载；自己发起的刷新忽略。scopes 留空表示任何 scope 都关心。 */
export function onRefresh(source: string, scopes: string[], reload: () => void) {
  onEchoEvent<RefreshDetail>('echo:refresh', (detail) => {
    if (!detail || detail.source === source) return
    const s = detail.scope || 'all'
    if (!scopes.length || s === 'all' || scopes.includes(s)) reload()
  })
}

/**
 * 取出最近一次跳转到某个视图时带的参数（取过一次就清掉，避免之后从侧边栏进来时还带着旧的标签）。
 */
export function takeNavigation(view: string): NavigateDetail | null {
  if (lastNav && lastNav.payload.view === view && Date.now() - lastNav.at < 8000) {
    const payload = lastNav.payload
    lastNav = null
    return payload
  }
  return null
}

/**
 * 监听针对当前视图的实时深链跳转（用于视图已经挂载、用户从通知抽屉再次点进同一视图的场景）。
 */
export function onNavigate(view: string, handler: (detail: NavigateDetail) => void) {
  onEchoEvent<NavigateDetail>('echo:navigate', (detail) => {
    if (!detail || detail.view !== view) return
    if (lastNav && lastNav.payload === detail) lastNav = null
    handler(detail)
  })
}
