/**
 * 桌面端（Electron）检测：主进程会把 User-Agent 设置成包含 ZhinanEchoDesktop/ 的字符串。
 * 只做这一条简单约定，浏览器里始终返回 false。
 */
export function isDesktopApp(): boolean {
  return typeof navigator !== 'undefined' && navigator.userAgent.includes('ZhinanEchoDesktop/')
}