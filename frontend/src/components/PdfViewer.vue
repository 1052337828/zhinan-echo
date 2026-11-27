<script setup lang="ts">
/**
 * 统一 PDF 预览器（Web + 桌面端共用）：
 *  - 按需加载 pdf.js worker、本地 CMap 与标准字体，彻底解决中文 PDF 渲染空白；
 *  - 使用 ResizeObserver 监听真实容器宽度，杜绝抽屉/弹窗展开动画期间 clientWidth=0 造成的 0×0 空白画布；
 *  - 提供页码跳转、单页/连续滚动切换、缩放、文本层选中复制、加载进度与出错兜底。
 */
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { isDesktopApp } from '../utils/desktop'
import type { PdfDocumentSource } from '../utils/pdfWorker'

const VuePdfEmbed = defineAsyncComponent(async () => {
  const [{ ensurePdfWorker }, mod] = await Promise.all([
    import('../utils/pdfWorker'),
    import('vue-pdf-embed/dist/index.essential.mjs'),
    import('vue-pdf-embed/dist/styles/textLayer.css'),
    import('vue-pdf-embed/dist/styles/annotationLayer.css'),
  ])
  ensurePdfWorker()
  return mod
})

const props = withDefaults(defineProps<{
  url: string
  initialPage?: number
  initialMode?: 'scroll' | 'single'
  height?: string
  showTextFallback?: boolean
}>(), {
  initialPage: 0,
  initialMode: 'scroll',
  height: '70vh',
  showTextFallback: false,
})

const emit = defineEmits<{
  (e: 'fallback-text'): void
}>()

const isDesktop = isDesktopApp()
const stageRef = ref<HTMLElement | null>(null)
const containerWidth = ref(0)
const zoom = ref(1)
const pageCount = ref(0)
const currentPage = ref(1)
const pageInput = ref('1')
const viewMode = ref(props.initialMode)
const loading = ref(true)
const progressPct = ref(0)
const errorMsg = ref('')
const useNativeFallback = ref(false)
const pdfSource = ref<PdfDocumentSource | null>(null)
const renderKey = ref(0)

let resizeObserver: ResizeObserver | null = null
let resizeTimer: ReturnType<typeof setTimeout> | null = null
let jumpedInitial = false

const renderWidth = computed(() => {
  if (containerWidth.value < 80) return undefined
  const base = Math.max(240, containerWidth.value - 32)
  return Math.round(base * zoom.value)
})

const activePageProp = computed<number | undefined>(() => {
  if (viewMode.value === 'single') return currentPage.value
  return undefined
})

const nativeUrl = computed(() => {
  const base = String(props.url || '').split('#')[0]
  if (!base) return ''
  return currentPage.value > 1 ? `${base}#page=${currentPage.value}` : base
})

async function prepareSource(url: string) {
  errorMsg.value = ''
  useNativeFallback.value = false
  pageCount.value = 0
  progressPct.value = 0
  jumpedInitial = false
  const initP = Number(props.initialPage)
  currentPage.value = Number.isFinite(initP) && initP > 0 ? Math.floor(initP) : 1
  pageInput.value = String(currentPage.value)
  if (!url) {
    pdfSource.value = null
    loading.value = false
    return
  }
  loading.value = true
  try {
    const { buildPdfSource } = await import('../utils/pdfWorker')
    pdfSource.value = buildPdfSource(url)
  } catch {
    errorMsg.value = 'PDF 预览组件初始化失败'
    loading.value = false
  }
}

watch(() => props.url, (u) => { void prepareSource(u) }, { immediate: true })
watch(() => props.initialPage, (p) => {
  const n = Number(p)
  if (Number.isFinite(n) && n > 0 && pageCount.value > 0) {
    goToPage(Math.floor(n))
  }
})

function measureWidth() {
  const el = stageRef.value
  if (!el) return
  const w = Math.floor(el.clientWidth)
  if (w > 80 && Math.abs(w - containerWidth.value) > 4) {
    containerWidth.value = w
  }
}

onMounted(() => {
  measureWidth()
  if (typeof ResizeObserver !== 'undefined' && stageRef.value) {
    resizeObserver = new ResizeObserver(() => {
      if (resizeTimer) clearTimeout(resizeTimer)
      resizeTimer = setTimeout(measureWidth, 80)
    })
    resizeObserver.observe(stageRef.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  if (resizeTimer) clearTimeout(resizeTimer)
})

function onLoaded(doc: any) {
  const total = Number(doc?.numPages) || 0
  pageCount.value = total
  if (total > 0 && currentPage.value > total) {
    currentPage.value = total
    pageInput.value = String(total)
  }
}

function onRendered() {
  loading.value = false
  if (!jumpedInitial && currentPage.value > 1 && viewMode.value === 'scroll') {
    jumpedInitial = true
    nextTick(() => scrollToPage(currentPage.value, 'auto'))
  }
}

function onProgress(p: { loaded?: number; total?: number }) {
  if (p?.total && p.total > 0) {
    progressPct.value = Math.min(100, Math.round((Number(p.loaded || 0) / p.total) * 100))
  }
}

function onFailed(err?: any) {
  loading.value = false
  const msg = String(err?.message || '')
  if (/password/i.test(msg)) errorMsg.value = '这份 PDF 设有打开密码，暂不支持在线预览，请下载后查看'
  else errorMsg.value = 'PDF 预览渲染失败，可以重试或下载原文件查看'
}

function retry() {
  errorMsg.value = ''
  useNativeFallback.value = false
  loading.value = true
  renderKey.value += 1
}

function scrollToPage(page: number, behavior: ScrollBehavior = 'smooth') {
  const stage = stageRef.value
  if (!stage) return
  const pages = stage.querySelectorAll('.vue-pdf-embed__page')
  const target = pages[page - 1] as HTMLElement | undefined
  if (target) target.scrollIntoView({ behavior, block: 'start' })
}

function goToPage(target: number) {
  if (!pageCount.value) return
  const clamped = Math.max(1, Math.min(pageCount.value, Math.floor(target)))
  currentPage.value = clamped
  pageInput.value = String(clamped)
  if (viewMode.value === 'scroll') {
    nextTick(() => scrollToPage(clamped))
  } else if (stageRef.value) {
    stageRef.value.scrollTop = 0
  }
}

function onPageInputSubmit() {
  const n = Number(pageInput.value)
  if (Number.isFinite(n) && n >= 1) goToPage(n)
  else pageInput.value = String(currentPage.value)
}

function zoomBy(delta: number) {
  zoom.value = Math.max(0.6, Math.min(2.0, Math.round((zoom.value + delta) * 100) / 100))
}

function resetZoom() {
  zoom.value = 1
}

function onStageScroll() {
  if (viewMode.value !== 'scroll' || !stageRef.value || !pageCount.value) return
  const stage = stageRef.value
  const pages = Array.from(stage.querySelectorAll('.vue-pdf-embed__page')) as HTMLElement[]
  if (!pages.length) return
  const top = stage.getBoundingClientRect().top
  let bestIdx = 0
  let bestDist = Infinity
  for (let i = 0; i < pages.length; i++) {
    const dist = Math.abs(pages[i].getBoundingClientRect().top - top - 16)
    if (dist < bestDist) { bestDist = dist; bestIdx = i }
  }
  const nextP = bestIdx + 1
  if (nextP !== currentPage.value) {
    currentPage.value = nextP
    pageInput.value = String(nextP)
  }
}

function openNewTab() {
  if (!nativeUrl.value) return
  window.open(nativeUrl.value, '_blank', 'noopener,noreferrer')
}
</script>

<template>
  <div class="pdf-viewer" :style="{ '--pv-height': height }">
    <!-- 顶部极简阅读工具条 -->
    <div class="pv-bar">
      <div class="pv-group">
        <button type="button" class="pv-btn" :disabled="currentPage <= 1 || !pageCount" title="上一页" @click="goToPage(currentPage - 1)">
          <el-icon :size="13"><ArrowLeft /></el-icon>
        </button>
        <input
          v-model="pageInput"
          class="pv-page-in"
          aria-label="当前页码"
          :disabled="!pageCount"
          @keydown.enter="onPageInputSubmit"
          @blur="onPageInputSubmit"
        />
        <span class="pv-total">/ {{ pageCount || '—' }} 页</span>
        <button type="button" class="pv-btn" :disabled="!pageCount || currentPage >= pageCount" title="下一页" @click="goToPage(currentPage + 1)">
          <el-icon :size="13"><ArrowRight /></el-icon>
        </button>
      </div>

      <div class="pv-sep" aria-hidden="true"></div>

      <div class="pv-group">
        <button type="button" class="pv-btn" :disabled="zoom <= 0.6 || useNativeFallback" title="缩小" @click="zoomBy(-0.15)">
          <el-icon :size="13"><ZoomOut /></el-icon>
        </button>
        <button type="button" class="pv-pct" :disabled="useNativeFallback" title="重置为适应宽度" @click="resetZoom">
          {{ Math.round(zoom * 100) }}%
        </button>
        <button type="button" class="pv-btn" :disabled="zoom >= 2.0 || useNativeFallback" title="放大" @click="zoomBy(0.15)">
          <el-icon :size="13"><ZoomIn /></el-icon>
        </button>
      </div>

      <div class="pv-grow"></div>

      <div class="pv-group">
        <button
          v-if="!useNativeFallback"
          type="button"
          class="pv-mode-btn"
          :title="viewMode === 'scroll' ? '切换为单页翻阅' : '切换为连续滚动'"
          @click="viewMode = viewMode === 'scroll' ? 'single' : 'scroll'"
        >
          {{ viewMode === 'scroll' ? '连续滚动' : '单页模式' }}
        </button>
        <button
          v-if="!isDesktop && nativeUrl"
          type="button"
          class="pv-mode-btn"
          title="在新标签页用浏览器原生 PDF 查看器打开"
          @click="openNewTab"
        >
          新标签打开
        </button>
      </div>
    </div>

    <!-- 画布舞台 -->
    <div ref="stageRef" class="pv-stage" @scroll.passive="onStageScroll">
      <!-- Web 原生 iframe 备选兜底 -->
      <iframe v-if="useNativeFallback && nativeUrl" :src="nativeUrl" class="pv-native" frameborder="0"></iframe>

      <!-- 出错状态 -->
      <div v-else-if="errorMsg" class="pv-state">
        <el-icon :size="24" class="pv-state-ico"><Warning /></el-icon>
        <p>{{ errorMsg }}</p>
        <div class="pv-state-ops">
          <el-button size="small" type="primary" plain @click="retry">重新加载</el-button>
          <el-button v-if="!isDesktop && nativeUrl" size="small" @click="useNativeFallback = true; errorMsg = ''">浏览器原生预览</el-button>
          <el-button v-if="showTextFallback" size="small" @click="emit('fallback-text')">查看解析文本</el-button>
        </div>
      </div>

      <!-- PDF.js 渲染区 -->
      <template v-else-if="pdfSource">
        <div v-if="loading" class="pv-loading">
          <el-icon class="is-loading" :size="18"><Loading /></el-icon>
          <span>正在渲染 PDF{{ progressPct > 0 && progressPct < 100 ? `（${progressPct}%）` : '…' }}</span>
        </div>
        <VuePdfEmbed
          v-if="renderWidth"
          :key="renderKey"
          :source="pdfSource"
          :page="activePageProp"
          :width="renderWidth"
          text-layer
          annotation-layer
          class="pv-embed"
          @loaded="onLoaded"
          @rendered="onRendered"
          @progress="onProgress"
          @loading-failed="onFailed"
          @rendering-failed="onFailed"
        />
      </template>
    </div>
  </div>
</template>

<style scoped>
.pdf-viewer {
  width: 100%;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line-1);
  border-radius: var(--r-md);
  background: var(--fx-surface-2, var(--brand-7));
  overflow: hidden;
}
.pv-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 7px 10px;
  background: var(--white);
  border-bottom: 1px solid var(--line-1);
  font-size: 12.5px;
  color: var(--ink-2);
}
.pv-group { display: inline-flex; align-items: center; gap: 4px; }
.pv-grow { flex: 1; min-width: 8px; }
.pv-sep { width: 1px; height: 16px; background: var(--line-1); margin: 0 2px; }
.pv-btn {
  width: 26px; height: 26px; border-radius: 6px;
  border: 1px solid var(--line-1); background: var(--white); color: var(--ink-2);
  display: inline-flex; align-items: center; justify-content: center;
  cursor: pointer; transition: border-color 0.15s, color 0.15s, background-color 0.15s;
}
.pv-btn:hover:not(:disabled) { border-color: var(--brand-3); color: var(--brand); background: var(--brand-7); }
.pv-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.pv-page-in {
  width: 40px; height: 26px; padding: 0 4px; text-align: center;
  border: 1px solid var(--line-2); border-radius: 6px;
  background: var(--white); color: var(--ink-1);
  font: inherit; font-variant-numeric: tabular-nums; outline: none;
}
.pv-page-in:focus { border-color: var(--brand); }
.pv-total { font-size: 12px; color: var(--ink-3); font-variant-numeric: tabular-nums; margin-right: 2px; }
.pv-pct {
  min-width: 48px; height: 26px; padding: 0 6px; border-radius: 6px;
  border: 1px solid transparent; background: transparent; color: var(--ink-2);
  font: inherit; font-variant-numeric: tabular-nums; cursor: pointer;
}
.pv-pct:hover:not(:disabled) { background: var(--brand-7); color: var(--brand); }
.pv-mode-btn {
  height: 26px; padding: 0 9px; border-radius: 6px;
  border: 1px solid var(--line-1); background: var(--white); color: var(--ink-2);
  font: inherit; font-size: 12px; cursor: pointer; transition: all 0.15s;
}
.pv-mode-btn:hover { border-color: var(--brand-3); color: var(--brand); background: var(--brand-7); }

.pv-stage {
  position: relative;
  width: 100%;
  height: var(--pv-height, 70vh);
  min-height: 360px;
  overflow: auto;
  padding: 16px;
}
.pv-embed {
  width: max-content;
  min-width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
}
.pv-embed :deep(.vue-pdf-embed__page) {
  background: #FFFFFF;
  box-shadow: 0 1px 4px rgba(15, 12, 24, 0.10), 0 4px 16px rgba(15, 12, 24, 0.06);
  border-radius: 4px;
  overflow: hidden;
}
.pv-embed :deep(.vue-pdf-embed__page canvas) {
  display: block;
}
.pv-loading {
  display: flex; align-items: center; gap: 8px;
  padding: 32px 16px; color: var(--ink-3); font-size: 13.5px;
}
.pv-state {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;
  padding: 48px 16px; text-align: center; color: var(--ink-2); font-size: 13.5px;
}
.pv-state p { margin: 0; }
.pv-state-ico { color: var(--ink-3); }
.pv-state-ops { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin-top: 4px; }
.pv-native {
  width: 100%; height: 100%; min-height: 520px; border-radius: 6px; background: #FFFFFF;
}

/* 窄屏：工具条可换行、按钮加大，画布留白收窄 */
@media (max-width: 600px) {
  .pdf-viewer { border-radius: var(--r-sm); }
  .pv-bar { padding: 8px; gap: 6px; }
  .pv-group { gap: 3px; }
  .pv-grow { display: none; }
  .pv-sep { display: none; }
  .pv-btn { width: 34px; height: 34px; }
  .pv-page-in { width: 46px; height: 34px; font-size: 13px; }
  .pv-total { margin-right: 0; font-size: 11.5px; }
  .pv-pct { min-width: 46px; height: 34px; padding: 0 4px; }
  .pv-mode-btn { height: 34px; padding: 0 8px; white-space: nowrap; }
  .pv-stage { padding: 10px; min-height: 280px; }
}
</style>
