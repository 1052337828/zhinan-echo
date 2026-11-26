/**
 * 跨组件事件约定的测试：echo:navigate / echo:refresh。
 * 另一位工程师的视图也依赖这几个函数的签名和行为，改动前要同步。
 */
import { effectScope } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { broadcast, navigate, onEchoEvent, NAVIGATE_EVENT, REFRESH_EVENT } from '../useEvents'

describe('useEvents', () => {
  let bus: EventTarget
  const spy = vi.fn()
  let off: (() => void) | undefined

  beforeEach(() => {
    bus = new EventTarget()
    vi.stubGlobal('window', bus)
    spy.mockReset()
    bus.addEventListener(NAVIGATE_EVENT, spy)
    bus.addEventListener(REFRESH_EVENT, spy)
  })
  afterEach(() => {
    off?.()
    vi.unstubAllGlobals()
  })

  it('navigate 派发 echo:navigate，detail 带 view / prefill', () => {
    navigate({ view: 'chat', prefill: '下周有哪些DDL？' })
    navigate('ddl')
    expect(spy).toHaveBeenCalledTimes(2)
    expect(spy.mock.calls[0][0].detail).toEqual({ view: 'chat', prefill: '下周有哪些DDL？' })
    expect(spy.mock.calls[1][0].detail).toEqual({ view: 'ddl' })
  })

  it('broadcast 默认 scope = all，并带上来源', () => {
    broadcast('ddl', 'chat')
    broadcast()
    expect(spy).toHaveBeenCalledTimes(2)
    expect(spy.mock.calls[0][0].detail).toEqual({ scope: 'ddl', source: 'chat' })
    expect(spy.mock.calls[1][0].detail).toEqual({ scope: 'all', source: undefined })
  })

  it('onEchoEvent 把 detail 交给处理函数，返回的函数可以取消监听', () => {
    const handler = vi.fn()
    off = onEchoEvent(REFRESH_EVENT, handler)
    broadcast('files', 'library')
    expect(handler).toHaveBeenCalledWith({ scope: 'files', source: 'library' })
    off()
    off = undefined
    broadcast('files', 'library')
    expect(handler).toHaveBeenCalledTimes(1)
  })

  it('在组件 / effect scope 里注册的监听会随作用域销毁自动取消', () => {
    const handler = vi.fn()
    const scope = effectScope()
    scope.run(() => onEchoEvent(REFRESH_EVENT, handler))
    broadcast('review', 'chat')
    expect(handler).toHaveBeenCalledTimes(1)
    scope.stop()
    broadcast('review', 'chat')
    expect(handler).toHaveBeenCalledTimes(1)
  })
})
