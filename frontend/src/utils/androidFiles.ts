// Native file saving is available only to the main Android WebView document.
export const isAndroidApp = () => navigator.userAgent.includes('ZhinanEchoAndroid/')

let androidFiles: MessagePort | undefined
let saving = false

if (typeof window !== 'undefined' && isAndroidApp()) {
  window.addEventListener('message', event => {
    if (event.data !== 'zhinan-echo-files-v1' || !event.ports[0]) return
    androidFiles?.close()
    androidFiles = event.ports[0]
  })
}

function exchange(port: MessagePort, message: object): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => finish(new Error('保存文件超时，请重试')), 90000)
    function finish(error?: Error) {
      window.clearTimeout(timer)
      port.onmessage = null
      error ? reject(error) : resolve()
    }
    port.onmessage = event => {
      if (event.data === 'ok' || event.data === 'cancelled') finish()
      else finish(new Error(String(event.data || '手机保存文件失败')))
    }
    port.postMessage(JSON.stringify(message))
  })
}

export async function saveAndroidFile(blob: Blob, name: string): Promise<void> {
  const port = androidFiles
  if (!port) throw new Error('手机文件服务正在启动，请稍后重试')
  if (saving) throw new Error('请先完成上一个文件的保存')
  saving = true
  const chunkSize = 48 * 1024
  try {
    await exchange(port, { type: 'begin', name, size: blob.size, mime: blob.type })
    for (let offset = 0; offset < blob.size; offset += chunkSize) {
      const bytes = new Uint8Array(await blob.slice(offset, offset + chunkSize).arrayBuffer())
      let binary = ''
      for (const byte of bytes) binary += String.fromCharCode(byte)
      await exchange(port, { type: 'chunk', data: btoa(binary) })
    }
    await exchange(port, { type: 'commit' })
  } catch (error) {
    port.postMessage(JSON.stringify({ type: 'abort' }))
    throw error
  } finally {
    saving = false
  }
}
