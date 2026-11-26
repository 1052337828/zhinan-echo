/**
 * 跨组件事件约定（所有视图共用，各页面之间不用互相 import）。
 *
 *   echo:navigate  detail: { view, prefill?, tab? }   让 MainView 切到某个视图
 *   echo:refresh   detail: { scope?, source? }        某个视图改了数据，请相关方刷新
 *
 * 约定：
 *  - 改了数据的视图在保存成功后调用 broadcast(scope, '自己的名字')；
 *  - 监听方发现 detail.source 等于自己时直接忽略（自己刚改完，不需要刷新）。
 *
 * 用法：
 *   import { navigate, broadcast, onEchoEvent } from '../composables/useEvents'
 *   navigate({ view: 'chat', prefill: '下周有哪些DDL？' })
 *   broadcast('ddl', 'chat')
 *   onEchoEvent<RefreshDetail>('echo:refresh', (detail) => {
 *     if (detail.source !== 'ddl') refresh()
 *   })                       // 在组件 setup 里调用时会随组件卸载自动取消监听
 */
import { getCurrentScope, onScopeDispose } from 'vue'

export type EchoView = 'dashboard' | 'chat' | 'library' | 'ddl' | 'review' | 'settings'
/** all = 全部刷新；courses = 课程增删改合；settings 用于「模式」标签这类读完设置才知道的状态 */
export type RefreshScope = 'ddl' | 'files' | 'review' | 'courses' | 'notifications' | 'settings' | 'profile' | 'all'

export interface NavigateDetail {
  view: EchoView
  /** view === 'chat' 时填进输入框 */
  prefill?: string
  /** view === 'chat' 时是否立即发送 prefill（用于复习知识点「精讲 / 自测」直达） */
  autoSend?: boolean
  /** 视图内部的子标签 */
  tab?: string
  /** 深链定位：高亮指定 DDL / 打开指定资料预览 / 滚动到指定复习计划 / 预选课程 */
  ddlId?: number
  fileId?: number
  examId?: number
  courseId?: number
  examDate?: string
  action?: 'create' | 'manage-courses'
}
export interface RefreshDetail {
  scope?: RefreshScope
  /** 是谁发的（'ddl' | 'library' | 'review' | 'chat' | 'dashboard' | 'settings' | 'main' …） */
  source?: string
}

export const NAVIGATE_EVENT = 'echo:navigate'
export const REFRESH_EVENT = 'echo:refresh'

function fire(name: string, detail: any) {
  window.dispatchEvent(new CustomEvent(name, { detail }))
}

/** 切换到某个视图（不带 prefill 时可以直接传视图名） */
export function navigate(detail: NavigateDetail | EchoView): void {
  fire(NAVIGATE_EVENT, typeof detail === 'string' ? { view: detail } : detail)
}

/** 告诉别人「我改了 X」。scope 省略时按 all 处理。 */
export function broadcast(scope: RefreshScope | 'all' = 'all', source?: string): void {
  fire(REFRESH_EVENT, { scope, source })
}

/**
 * 监听一个 echo:* 事件，handler 直接收到 detail。返回取消监听的函数。
 * 在组件 setup（或任意 effect scope）里调用时，作用域销毁会自动取消监听。
 */
export function onEchoEvent<T = any>(name: string, handler: (detail: T) => void): () => void {
  const listener = (e: Event) => handler((e as CustomEvent<T>).detail)
  window.addEventListener(name, listener)
  const off = () => window.removeEventListener(name, listener)
  if (getCurrentScope()) onScopeDispose(off)
  return off
}

/** 这条刷新事件是不是我自己发的（自己刚改完数据，不用刷新） */
export function isSelf(detail: RefreshDetail | undefined, name: string): boolean {
  return !!detail && detail.source === name
}

/** scope 是否包含某个领域：all 永远为真 */
export function touches(detail: RefreshDetail | undefined, scope: RefreshScope): boolean {
  const s = detail?.scope || 'all'
  return s === 'all' || s === scope
}
