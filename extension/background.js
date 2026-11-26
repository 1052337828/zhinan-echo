// 知南·Echo Chrome 扩展后台脚本（Manifest V3）
// 监听右键菜单「发送到知南·Echo 提取 DDL」，把选中文本暂存到扩展本地存储后拉起弹窗。

const MENU_ID = 'zhinan-echo-extract-ddl'

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: '发送到 知南·Echo 提取 DDL',
      contexts: ['selection'],
    })
  })
})

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU_ID) return
  const text = (info.selectionText || '').trim()
  if (!text) return
  await chrome.storage.local.set({
    pendingText: text,
    pendingSourceUrl: tab?.url || '',
    pendingAt: Date.now(),
  })
  await chrome.action.setBadgeText({ text: '1' })
  await chrome.action.setBadgeBackgroundColor({ color: '#7B4B9A' })
  try {
    if (chrome.action.openPopup) {
      await chrome.action.openPopup()
    }
  } catch {
    // 部分浏览器版本不允许从右键回调直接打开弹窗，用户点击扩展图标即可继续确认
  }
})
