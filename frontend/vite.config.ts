/// <reference types="vitest/config" />
import fs from 'node:fs'
import path from 'node:path'
import zlib from 'node:zlib'
import { defineConfig, loadEnv, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'

/**
 * 把 pdfjs-dist 的 cmaps 和 standard_fonts 作为本地静态资源提供到 /pdfjs/...
 * 这样无嵌入字体的中文 CID PDF（如 PyMuPDF china-s、WPS/Word 导出课件）在严格 CSP 与离线桌面端也能准确渲染，不再出现空白页。
 */
function pdfjsStaticAssets(): Plugin {
  const pkgRoot = path.resolve(__dirname, 'node_modules/pdfjs-dist')
  const groups = ['cmaps', 'standard_fonts'] as const
  const mimeOf = (file: string) => {
    if (file.endsWith('.bcmap')) return 'application/octet-stream'
    if (file.endsWith('.pfb') || file.endsWith('.ttf')) return 'font/ttf'
    if (file.endsWith('.woff2')) return 'font/woff2'
    return 'application/octet-stream'
  }
  return {
    name: 'pdfjs-static-assets',
    configureServer(server) {
      server.middlewares.use('/pdfjs', (req, res, next) => {
        const clean = decodeURIComponent((req.url || '').split('?')[0]).replace(/^\/+/, '')
        const group = groups.find(g => clean.startsWith(`${g}/`))
        if (!group) return next()
        const base = path.resolve(pkgRoot, group)
        const target = path.resolve(pkgRoot, clean)
        if (!target.startsWith(base + path.sep) || !fs.existsSync(target) || !fs.statSync(target).isFile()) {
          return next()
        }
        res.setHeader('Content-Type', mimeOf(target))
        res.setHeader('Cache-Control', 'public, max-age=86400')
        fs.createReadStream(target).pipe(res)
      })
    },
    closeBundle() {
      const distDir = path.resolve(__dirname, 'dist', 'pdfjs')
      for (const group of groups) {
        const src = path.resolve(pkgRoot, group)
        const dst = path.resolve(distDir, group)
        if (fs.existsSync(src)) {
          fs.mkdirSync(dst, { recursive: true })
          fs.cpSync(src, dst, { recursive: true, force: true })
        }
      }
    },
  }
}

/**
 * 把项目根目录 extension/ 打包成标准 ZIP，挂在 /downloads/zhinan-echo-extension.zip
 * 供「系统设置 → 多端工具」一键下载，解压后直接加载到 Chrome / Edge。
 */
function buildZip(entries: Array<{ name: string; data: Buffer }>): Buffer {
  const crcTable = new Uint32Array(256)
  for (let i = 0; i < 256; i++) {
    let c = i
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1)
    crcTable[i] = c >>> 0
  }
  const crc32 = (buf: Buffer) => {
    let c = 0xFFFFFFFF
    for (let i = 0; i < buf.length; i++) c = crcTable[(c ^ buf[i]) & 0xFF] ^ (c >>> 8)
    return (c ^ 0xFFFFFFFF) >>> 0
  }
  const locals: Buffer[] = []
  const centrals: Buffer[] = []
  let offset = 0
  for (const e of entries) {
    const nameBuf = Buffer.from(e.name, 'utf8')
    const raw = e.data
    const comp = zlib.deflateRawSync(raw)
    const crc = crc32(raw)
    const lh = Buffer.alloc(30)
    lh.writeUInt32LE(0x04034B50, 0)
    lh.writeUInt16LE(20, 4)          // version needed 2.0
    lh.writeUInt16LE(0x0800, 6)      // UTF-8 filename flag
    lh.writeUInt16LE(8, 8)           // deflate
    lh.writeUInt32LE(crc, 14)
    lh.writeUInt32LE(comp.length, 18)
    lh.writeUInt32LE(raw.length, 22)
    lh.writeUInt16LE(nameBuf.length, 26)
    locals.push(lh, nameBuf, comp)

    const ch = Buffer.alloc(46)
    ch.writeUInt32LE(0x02014B50, 0)
    ch.writeUInt16LE(20, 4)
    ch.writeUInt16LE(20, 6)
    ch.writeUInt16LE(0x0800, 8)
    ch.writeUInt16LE(8, 10)
    ch.writeUInt32LE(crc, 16)
    ch.writeUInt32LE(comp.length, 20)
    ch.writeUInt32LE(raw.length, 24)
    ch.writeUInt16LE(nameBuf.length, 28)
    ch.writeUInt32LE(offset, 42)
    centrals.push(ch, nameBuf)
    offset += lh.length + nameBuf.length + comp.length
  }
  const centralBuf = Buffer.concat(centrals)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054B50, 0)
  eocd.writeUInt16LE(entries.length, 8)
  eocd.writeUInt16LE(entries.length, 10)
  eocd.writeUInt32LE(centralBuf.length, 12)
  eocd.writeUInt32LE(offset, 16)
  return Buffer.concat([...locals, centralBuf, eocd])
}

function extensionZipAsset(): Plugin {
  const extDir = path.resolve(__dirname, '../extension')
  const zipRoute = '/downloads/zhinan-echo-extension.zip'
  const packExtension = (): Buffer | null => {
    if (!fs.existsSync(extDir)) return null
    const entries: Array<{ name: string; data: Buffer }> = []
    const walk = (dir: string, rel: string) => {
      for (const name of fs.readdirSync(dir).sort()) {
        if (name.startsWith('.') || name === '__MACOSX') continue
        const full = path.join(dir, name)
        const st = fs.statSync(full)
        const nextRel = rel ? `${rel}/${name}` : name
        if (st.isDirectory()) walk(full, nextRel)
        else if (st.isFile()) entries.push({ name: `zhinan-echo-extension/${nextRel}`, data: fs.readFileSync(full) })
      }
    }
    walk(extDir, '')
    return entries.length ? buildZip(entries) : null
  }
  return {
    name: 'extension-zip-asset',
    configureServer(server) {
      server.middlewares.use(zipRoute, (_req, res, next) => {
        const buf = packExtension()
        if (!buf) return next()
        res.setHeader('Content-Type', 'application/zip')
        res.setHeader('Content-Disposition', 'attachment; filename="zhinan-echo-extension.zip"')
        res.setHeader('Cache-Control', 'no-cache')
        res.end(buf)
      })
    },
    closeBundle() {
      const buf = packExtension()
      if (!buf) return
      const outDir = path.resolve(__dirname, 'dist', 'downloads')
      fs.mkdirSync(outDir, { recursive: true })
      fs.writeFileSync(path.join(outDir, 'zhinan-echo-extension.zip'), buf)
    },
  }
}

export default defineConfig(({ mode }) => ({
  plugins: [vue(), pdfjsStaticAssets(), extensionZipAsset()],
  server: {
    port: 5173,
    proxy: {
      // 开发时后端的地址：默认 8000；多人并行调试时可用 VITE_API_TARGET 指到自己的后端端口
      '/api': { target: loadEnv(mode, '.', '').VITE_API_TARGET || 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    chunkSizeWarningLimit: 1500,
    rollupOptions: {
      output: {
        // 第三方库单独成块：浏览器可以长期缓存，业务代码更新时不用重新下载
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('element-plus') || id.includes('@element-plus')) return 'element-plus'
          // PDF / Word 预览库（pdf.js、mammoth）按需加载，不阻塞首屏
          if (id.includes('pdf') || id.includes('mammoth')) return 'preview'
          return 'vendor'
        },
      },
    },
  },
  // 单元测试（vitest）：npm test
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
  },
}))
