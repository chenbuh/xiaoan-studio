<template>
  <Transition name="ka-dialog">
    <div v-if="open" class="ka-backdrop" @mousedown.self="$emit('close')">
      <section class="ka-modal ka-canvas-modal" role="dialog" aria-modal="true" aria-label="轻量精修与拼贴微画布">
        <header class="ka-modal-head" style="padding: 12px 16px">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <strong style="font-size: 14.5px">画布构图与局部重绘</strong>
            <span class="ka-pill">{{ activeRatio }} ({{ logicalSize.w }}x{{ logicalSize.h }})</span>
            <span v-if="hasMaskPixels" class="ka-pill ok">已绘制重绘蒙版</span>
          </div>

          <div style="display: flex; align-items: center; gap: 8px">
            <button type="button" class="ka-icon-btn" @click="$emit('close')">
              <Icon icon="lucide:x" width="15" height="15" />
            </button>
          </div>
        </header>

        <div class="ka-canvas-body">
          <!-- Left Cross-Folder Asset Tray -->
          <aside class="ka-canvas-tray">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px">
              <strong style="font-size: 12px">跨夹素材箱</strong>
              <button type="button" class="ka-link" style="font-size: 11.5px" @click="localFileInput?.click()">
                + 本地图片
              </button>
              <input ref="localFileInput" type="file" accept="image/png,image/jpeg,image/webp" multiple style="display: none" @change="onPickLocalFiles" />
            </div>

            <div class="ka-picker-scope-bar">
              <button
                type="button"
                class="ka-scope-pill"
                :class="{ active: assetScope === 'current' }"
                @click="assetScope = 'current'"
              >
                当前夹
              </button>
              <button
                type="button"
                class="ka-scope-pill"
                :class="{ active: assetScope === 'starred' }"
                @click="assetScope = 'starred'"
              >
                星标
              </button>
              <button
                type="button"
                class="ka-scope-pill"
                :class="{ active: assetScope === 'all' }"
                @click="assetScope = 'all'"
              >
                全部
              </button>
            </div>

            <select
              v-if="assetScope === 'all' && folders.length > 1"
              v-model="selectedFolderFilter"
              class="ka-input"
              style="height: 28px; font-size: 11.5px; padding: 0 8px"
            >
              <option value="all">全部项目文件夹</option>
              <option v-for="f in folders" :key="f.id" :value="f.id">{{ f.name }}</option>
            </select>

            <div v-if="filteredTrayAssets.length" class="ka-canvas-tray-grid">
              <button
                v-for="asset in filteredTrayAssets"
                :key="asset.id"
                type="button"
                class="ka-canvas-tray-tile"
                :title="`点击将「${asset.name || '作品'}」置入画布拼贴`"
                @click="addLayerFromUrl(asset.url, asset.name || '素材')"
              >
                <img :src="asset.url" :alt="asset.name" loading="lazy" />
                <span v-if="asset.starred" class="ka-tray-star"><Icon icon="lucide:star-filled" width="10" height="10" /></span>
              </button>
            </div>
            <div v-else style="padding: 20px 8px; text-align: center; font-size: 11.5px; color: var(--st-text-3); line-height: 1.5">
              {{ assetScope === 'starred' ? '暂无星标素材，可在作品卡片上点星标收藏跨夹复用' : '此分类暂无图片，可切换上方范围或上传本地图' }}
            </div>

            <!-- Layer Inspector -->
            <div v-if="selectedLayer" class="ka-canvas-layer-box">
              <div style="display: flex; align-items: center; justify-content: space-between; gap: 4px">
                <span style="font-size: 11.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
                  图层：{{ selectedLayer.name }}
                </span>
                <div style="display: inline-flex; gap: 4px">
                  <button type="button" class="ka-hist-icon-btn" title="水平镜像翻转" @click="flipSelectedLayer">
                    <Icon icon="lucide:flip-horizontal" width="12.5" height="12.5" />
                  </button>
                  <button type="button" class="ka-hist-icon-btn" title="置顶图层" @click="bringSelectedToFront">
                    <Icon icon="lucide:layers" width="12.5" height="12.5" />
                  </button>
                  <button type="button" class="ka-hist-icon-btn danger" title="移除此图层" @click="removeSelectedLayer">
                    <Icon icon="lucide:trash-2" width="12.5" height="12.5" />
                  </button>
                </div>
              </div>
              <label style="display: flex; align-items: center; gap: 8px; font-size: 11px; color: var(--st-text-2)">
                <span style="flex-shrink: 0">缩放</span>
                <input
                  type="range"
                  min="0.15"
                  max="2.6"
                  step="0.02"
                  :value="selectedLayer.scale"
                  style="flex: 1"
                  @input="onScaleInput(($event.target as HTMLInputElement).value)"
                />
                <span style="width: 36px; text-align: right">{{ Math.round(selectedLayer.scale * 100) }}%</span>
              </label>
              <button type="button" class="ka-btn sm" style="width: 100%; height: 26px; font-size: 11px" @click="fitSelectedLayerToCanvas">
                铺满画幅居中
              </button>
            </div>
          </aside>

          <!-- Center Interactive 2D Stage -->
          <div class="ka-canvas-center">
            <!-- Top Toolbar -->
            <div class="ka-canvas-toolbar">
              <div style="display: inline-flex; gap: 4px; flex-wrap: wrap">
                <button
                  v-for="t in toolItems"
                  :key="t.id"
                  type="button"
                  class="ka-filter-pill"
                  style="height: 28px; padding: 0 10px; font-size: 12px"
                  :class="{ active: activeTool === t.id }"
                  @click="activeTool = t.id"
                >
                  <Icon :icon="t.icon" width="13" height="13" />
                  <span>{{ t.label }}</span>
                </button>
              </div>

              <div style="display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <template v-if="activeTool === 'brush' || activeTool === 'arrow'">
                  <div style="display: inline-flex; gap: 5px; align-items: center">
                    <button
                      v-for="c in strokePalette"
                      :key="c"
                      type="button"
                      class="ka-color-dot"
                      :class="{ active: strokeColor === c }"
                      :style="{ background: c }"
                      @click="strokeColor = c"
                    ></button>
                  </div>
                </template>

                <template v-if="activeTool === 'brush' || activeTool === 'mask' || activeTool === 'mask-erase'">
                  <label style="display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; color: var(--st-text-2)">
                    <span>笔刷</span>
                    <input v-model.number="brushSize" type="range" min="8" max="110" step="2" style="width: 72px" />
                  </label>
                </template>

                <button
                  v-if="annotations.length"
                  type="button"
                  class="ka-btn sm"
                  style="height: 26px; font-size: 11.5px"
                  @click="undoAnnotation"
                >
                  撤销笔迹
                </button>
                <button
                  v-if="hasMaskPixels"
                  type="button"
                  class="ka-btn sm"
                  style="height: 26px; font-size: 11.5px"
                  @click="clearMaskCanvas"
                >
                  清空蒙版
                </button>
              </div>
            </div>

            <!-- Ratio & Background Bar -->
            <div class="ka-canvas-subbar">
              <div style="display: inline-flex; align-items: center; gap: 5px; flex-wrap: wrap">
                <span style="font-size: 11.5px; color: var(--st-text-3)">画幅：</span>
                <button
                  v-for="r in ratioPresets"
                  :key="r.ratio"
                  type="button"
                  class="ka-scope-pill"
                  :class="{ active: activeRatio === r.ratio }"
                  @click="setCanvasRatio(r.ratio)"
                >
                  {{ r.ratio }}
                </button>
              </div>

              <div style="display: inline-flex; align-items: center; gap: 5px">
                <span style="font-size: 11.5px; color: var(--st-text-3)">底色：</span>
                <button
                  v-for="bg in bgPresets"
                  :key="bg.value"
                  type="button"
                  class="ka-color-dot"
                  :class="{ active: bgFill === bg.value, 'is-checker': bg.value === 'transparent' }"
                  :style="bg.value !== 'transparent' ? { background: bg.value } : undefined"
                  :title="bg.label"
                  @click="bgFill = bg.value; renderStage()"
                ></button>
              </div>
            </div>

            <!-- Interactive Stage Viewport -->
            <div ref="viewportEl" class="ka-canvas-viewport">
              <div
                class="ka-canvas-board-wrap"
                :style="{
                  aspectRatio: `${logicalSize.w} / ${logicalSize.h}`,
                  maxWidth: logicalSize.w >= logicalSize.h ? '100%' : 'min(100%, 420px)',
                }"
              >
                <canvas
                  ref="displayCanvasEl"
                  :width="logicalSize.w"
                  :height="logicalSize.h"
                  class="ka-canvas-el"
                  :style="{ cursor: activeTool === 'move' ? 'grab' : 'crosshair' }"
                  @pointerdown="onPointerDown"
                  @pointermove="onPointerMove"
                  @pointerup="onPointerUp"
                  @pointercancel="onPointerUp"
                ></canvas>
              </div>
            </div>
          </div>
        </div>

        <footer class="ka-modal-foot" style="padding: 11px 16px; display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap">
          <span style="font-size: 11.5px; color: var(--st-text-3)">
            <template v-if="activeTool === 'mask' || activeTool === 'mask-erase'">
              涂抹区域会在导出的 PNG 蒙版中变为透明
            </template>
            <template v-else-if="activeTool === 'arrow'">
              在画面上拖拽绘制动作或镜头移动方向箭头，辅助图生图与首帧运镜理解
            </template>
            <template v-else>
              从左侧不同文件夹点选多张素材自由摆位拼贴，拖拽图层右下角控制点可直接缩放
            </template>
          </span>

          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <button type="button" class="ka-btn sm" :disabled="exporting || isEmptyCanvas" @click="saveToCurrentFolder">
              <Icon icon="lucide:folder-plus" width="13.5" height="13.5" />
              <span>存入当前文件夹</span>
            </button>
            <button type="button" class="ka-btn sm" :disabled="exporting || isEmptyCanvas" @click="applyToVideoFirstFrame">
              <Icon icon="lucide:clapperboard" width="13.5" height="13.5" />
              <span>设为视频首帧</span>
            </button>
            <button v-if="hasMaskPixels" type="button" class="ka-btn sm primary" :disabled="exporting" @click="downloadMask">
              <Icon icon="lucide:sparkles" width="13.5" height="13.5" />
              <span>导出蒙版</span>
            </button>
          </div>
        </footer>
      </section>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, nextTick, ref, watch } from 'vue'
import type { ProjectFolderItem } from './ProjectFolderPopover.vue'

interface CanvasLayer {
  id: string
  name: string
  img: HTMLImageElement
  x: number
  y: number
  w: number
  h: number
  scale: number
  flipX: boolean
}

type ToolKind = 'move' | 'brush' | 'arrow' | 'mask' | 'mask-erase'

type AnnotationItem =
  | { kind: 'brush'; color: string; size: number; points: Array<{ x: number; y: number }> }
  | { kind: 'arrow'; color: string; size: number; from: { x: number; y: number }; to: { x: number; y: number } }

const props = defineProps<{
  open: boolean
  activeProjectId: string
  folders: ProjectFolderItem[]
  assets: Array<Record<string, any>>
  initialAssets?: Array<{ url: string; name?: string }>
  initialRatio?: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'apply-video', payload: { baseFile: File; aspectRatio: string }): void
  (e: 'save-gallery', payload: { dataUrl: string; name: string }): void
}>()

const ratioPresets = [
  { ratio: '1:1', w: 1024, h: 1024 },
  { ratio: '16:9', w: 1280, h: 720 },
  { ratio: '9:16', w: 720, h: 1280 },
  { ratio: '4:3', w: 1200, h: 900 },
  { ratio: '3:4', w: 900, h: 1200 },
  { ratio: '21:9', w: 1344, h: 576 },
]

const bgPresets = [
  { value: '#14161a', label: '深灰暗底' },
  { value: '#ffffff', label: '纯白画布' },
  { value: '#f4efe6', label: '暖米纸底' },
  { value: '#808080', label: '中性灰底' },
  { value: 'transparent', label: '透明棋盘底' },
]

const strokePalette = ['#ffffff', '#ef4444', '#f59e0b', '#10b981', '#3b82f6', '#111827']

const toolItems: Array<{ id: ToolKind; label: string; icon: string }> = [
  { id: 'move', label: '拼贴摆位', icon: 'lucide:move' },
  { id: 'brush', label: '画笔引导', icon: 'lucide:paintbrush' },
  { id: 'arrow', label: '运镜箭头', icon: 'lucide:move-up-right' },
  { id: 'mask', label: '重绘蒙版', icon: 'lucide:sparkles' },
  { id: 'mask-erase', label: '擦除蒙版', icon: 'lucide:eraser' },
]

const localFileInput = ref<HTMLInputElement | null>(null)
const displayCanvasEl = ref<HTMLCanvasElement | null>(null)
const activeRatio = ref('1:1')
const bgFill = ref('#14161a')
const activeTool = ref<ToolKind>('move')
const strokeColor = ref('#ef4444')
const brushSize = ref(36)
const assetScope = ref<'current' | 'starred' | 'all'>('current')
const selectedFolderFilter = ref('all')
const exporting = ref(false)

const layers = ref<CanvasLayer[]>([])
const selectedLayerId = ref('')
const annotations = ref<AnnotationItem[]>([])
const hasMaskPixels = ref(false)

// Offscreen mask canvas (opaque white = masked region)
let maskCanvas: HTMLCanvasElement | null = null

const logicalSize = computed(() => (
  ratioPresets.find((r) => r.ratio === activeRatio.value) || ratioPresets[0]
))

const selectedLayer = computed(() => (
  layers.value.find((l) => l.id === selectedLayerId.value) || null
))

const isEmptyCanvas = computed(() => (
  layers.value.length === 0 && annotations.value.length === 0
))

const filteredTrayAssets = computed(() => {
  const imgs = (props.assets || []).filter((a) => (a.media_type || 'image') === 'image' && a.url)
  if (assetScope.value === 'starred') {
    return imgs.filter((a) => Boolean(a.starred))
  }
  if (assetScope.value === 'current') {
    const cur = props.activeProjectId || 'default'
    return imgs.filter((a) => (a.project_id || 'default') === cur)
  }
  if (selectedFolderFilter.value !== 'all') {
    return imgs.filter((a) => (a.project_id || 'default') === selectedFolderFilter.value)
  }
  return imgs
})

function ensureMaskCanvas() {
  const { w, h } = logicalSize.value
  if (!maskCanvas) {
    maskCanvas = document.createElement('canvas')
  }
  if (maskCanvas.width !== w || maskCanvas.height !== h) {
    maskCanvas.width = w
    maskCanvas.height = h
    hasMaskPixels.value = false
  }
  return maskCanvas
}

function clearMaskCanvas() {
  if (maskCanvas) {
    const ctx = maskCanvas.getContext('2d')
    ctx?.clearRect(0, 0, maskCanvas.width, maskCanvas.height)
  }
  hasMaskPixels.value = false
  renderStage()
}

function setCanvasRatio(ratio: string) {
  if (!ratioPresets.some((r) => r.ratio === ratio)) return
  activeRatio.value = ratio
  void nextTick(() => {
    ensureMaskCanvas()
    renderStage()
  })
}

function loadHtmlImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image()
    if (/^https?:\/\//i.test(url)) img.crossOrigin = 'anonymous'
    img.onload = () => resolve(img)
    img.onerror = () => reject(new Error('图片加载失败'))
    img.src = url
  })
}

async function addLayerFromUrl(url: string, name = '素材', fitFull = false) {
  try {
    const img = await loadHtmlImage(url)
    const { w: cw, h: ch } = logicalSize.value
    const iw = img.naturalWidth || 512
    const ih = img.naturalHeight || 512
    const targetFactor = fitFull || layers.value.length === 0 ? 0.92 : 0.56
    const baseScale = Math.min((cw * targetFactor) / iw, (ch * targetFactor) / ih)
    const drawW = iw * baseScale
    const drawH = ih * baseScale
    const offset = layers.value.length * 18
    const id = `lyr-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
    layers.value.push({
      id,
      name,
      img,
      x: (cw - drawW) / 2 + (fitFull ? 0 : (offset % 90) - 30),
      y: (ch - drawH) / 2 + (fitFull ? 0 : (offset % 90) - 30),
      w: drawW,
      h: drawH,
      scale: 1,
      flipX: false,
    })
    selectedLayerId.value = id
    activeTool.value = 'move'
    renderStage()
  } catch {}
}

function onPickLocalFiles(ev: Event) {
  const el = ev.target as HTMLInputElement
  const files = Array.from(el.files || [])
  el.value = ''
  for (const f of files) {
    const objUrl = URL.createObjectURL(f)
    void addLayerFromUrl(objUrl, f.name)
  }
}

function flipSelectedLayer() {
  const l = selectedLayer.value
  if (!l) return
  l.flipX = !l.flipX
  renderStage()
}

function bringSelectedToFront() {
  const idx = layers.value.findIndex((l) => l.id === selectedLayerId.value)
  if (idx < 0 || idx === layers.value.length - 1) return
  const [picked] = layers.value.splice(idx, 1)
  layers.value.push(picked)
  renderStage()
}

function removeSelectedLayer() {
  layers.value = layers.value.filter((l) => l.id !== selectedLayerId.value)
  selectedLayerId.value = layers.value[layers.value.length - 1]?.id || ''
  renderStage()
}

function onScaleInput(rawVal: string) {
  const l = selectedLayer.value
  if (!l) return
  const nextScale = Math.max(0.15, Math.min(2.6, Number(rawVal) || 1))
  const cx = l.x + (l.w * l.scale) / 2
  const cy = l.y + (l.h * l.scale) / 2
  l.scale = nextScale
  l.x = cx - (l.w * nextScale) / 2
  l.y = cy - (l.h * nextScale) / 2
  renderStage()
}

function fitSelectedLayerToCanvas() {
  const l = selectedLayer.value
  if (!l) return
  const { w: cw, h: ch } = logicalSize.value
  const iw = l.img.naturalWidth || l.w
  const ih = l.img.naturalHeight || l.h
  const coverScale = Math.min(cw / iw, ch / ih)
  l.w = iw * coverScale
  l.h = ih * coverScale
  l.scale = 1
  l.x = (cw - l.w) / 2
  l.y = (ch - l.h) / 2
  renderStage()
}

function undoAnnotation() {
  annotations.value.pop()
  renderStage()
}

function drawArrowPath(ctx: CanvasRenderingContext2D, from: { x: number; y: number }, to: { x: number; y: number }, color: string, width: number) {
  const dx = to.x - from.x
  const dy = to.y - from.y
  const len = Math.hypot(dx, dy)
  if (len < 6) return
  const angle = Math.atan2(dy, dx)
  const headLen = Math.max(18, width * 3.2)
  ctx.save()
  ctx.strokeStyle = color
  ctx.fillStyle = color
  ctx.lineWidth = width
  ctx.lineCap = 'round'
  ctx.lineJoin = 'round'
  ctx.beginPath()
  ctx.moveTo(from.x, from.y)
  ctx.lineTo(to.x, to.y)
  ctx.stroke()
  ctx.beginPath()
  ctx.moveTo(to.x, to.y)
  ctx.lineTo(to.x - headLen * Math.cos(angle - Math.PI / 6), to.y - headLen * Math.sin(angle - Math.PI / 6))
  ctx.lineTo(to.x - headLen * Math.cos(angle + Math.PI / 6), to.y - headLen * Math.sin(angle + Math.PI / 6))
  ctx.closePath()
  ctx.fill()
  ctx.restore()
}

function drawBaseComposition(ctx: CanvasRenderingContext2D, w: number, h: number, forExport = false) {
  ctx.clearRect(0, 0, w, h)
  if (bgFill.value !== 'transparent') {
    ctx.fillStyle = bgFill.value
    ctx.fillRect(0, 0, w, h)
  } else if (!forExport) {
    const cell = 24
    for (let y = 0; y < h; y += cell) {
      for (let x = 0; x < w; x += cell) {
        ctx.fillStyle = ((x / cell + y / cell) % 2 === 0) ? '#23262d' : '#181a20'
        ctx.fillRect(x, y, cell, cell)
      }
    }
  }

  for (const l of layers.value) {
    const dw = l.w * l.scale
    const dh = l.h * l.scale
    ctx.save()
    if (l.flipX) {
      ctx.translate(l.x + dw, l.y)
      ctx.scale(-1, 1)
      ctx.drawImage(l.img, 0, 0, dw, dh)
    } else {
      ctx.drawImage(l.img, l.x, l.y, dw, dh)
    }
    ctx.restore()
  }

  for (const ann of annotations.value) {
    if (ann.kind === 'brush' && ann.points.length) {
      ctx.save()
      ctx.strokeStyle = ann.color
      ctx.lineWidth = ann.size
      ctx.lineCap = 'round'
      ctx.lineJoin = 'round'
      ctx.beginPath()
      ctx.moveTo(ann.points[0].x, ann.points[0].y)
      for (let i = 1; i < ann.points.length; i += 1) {
        ctx.lineTo(ann.points[i].x, ann.points[i].y)
      }
      ctx.stroke()
      ctx.restore()
    } else if (ann.kind === 'arrow') {
      drawArrowPath(ctx, ann.from, ann.to, ann.color, ann.size)
    }
  }
}

function renderStage() {
  const canvas = displayCanvasEl.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const { w, h } = logicalSize.value
  drawBaseComposition(ctx, w, h, false)

  // Overlay semi-transparent magenta Inpaint mask
  if (maskCanvas && hasMaskPixels.value) {
    ctx.save()
    ctx.globalAlpha = 0.48
    ctx.drawImage(maskCanvas, 0, 0)
    ctx.restore()
  }

  // Selection frame & corner resize handle in move mode
  if (activeTool.value === 'move' && selectedLayer.value) {
    const l = selectedLayer.value
    const dw = l.w * l.scale
    const dh = l.h * l.scale
    ctx.save()
    ctx.strokeStyle = '#38bdf8'
    ctx.lineWidth = 2.5
    ctx.setLineDash([8, 5])
    ctx.strokeRect(l.x, l.y, dw, dh)
    ctx.setLineDash([])
    ctx.fillStyle = '#38bdf8'
    ctx.beginPath()
    ctx.arc(l.x + dw, l.y + dh, 10, 0, Math.PI * 2)
    ctx.fill()
    ctx.strokeStyle = '#0f172a'
    ctx.lineWidth = 2
    ctx.stroke()
    ctx.restore()
  }
}

// Pointer Interaction State
let pointerMode: 'none' | 'drag-layer' | 'resize-layer' | 'brush' | 'arrow' | 'mask' = 'none'
let dragStartPt = { x: 0, y: 0 }
let layerOrigin = { x: 0, y: 0, scale: 1 }
let activeAnnotation: AnnotationItem | null = null

function canvasCoords(ev: PointerEvent) {
  const canvas = displayCanvasEl.value
  if (!canvas) return { x: 0, y: 0 }
  const rect = canvas.getBoundingClientRect()
  const sx = canvas.width / Math.max(1, rect.width)
  const sy = canvas.height / Math.max(1, rect.height)
  return {
    x: (ev.clientX - rect.left) * sx,
    y: (ev.clientY - rect.top) * sy,
  }
}

function paintMaskDot(from: { x: number; y: number }, to: { x: number; y: number }, erase: boolean) {
  const mc = ensureMaskCanvas()
  const mctx = mc.getContext('2d')
  if (!mctx) return
  mctx.save()
  mctx.globalCompositeOperation = erase ? 'destination-out' : 'source-over'
  mctx.strokeStyle = '#f43f5e'
  mctx.fillStyle = '#f43f5e'
  mctx.lineWidth = brushSize.value
  mctx.lineCap = 'round'
  mctx.lineJoin = 'round'
  mctx.beginPath()
  mctx.moveTo(from.x, from.y)
  mctx.lineTo(to.x, to.y)
  mctx.stroke()
  mctx.restore()
  if (!erase) hasMaskPixels.value = true
}

function onPointerDown(ev: PointerEvent) {
  const canvas = displayCanvasEl.value
  if (!canvas) return
  canvas.setPointerCapture(ev.pointerId)
  const pt = canvasCoords(ev)
  dragStartPt = pt

  if (activeTool.value === 'move') {
    const sel = selectedLayer.value
    if (sel) {
      const hx = sel.x + sel.w * sel.scale
      const hy = sel.y + sel.h * sel.scale
      if (Math.hypot(pt.x - hx, pt.y - hy) <= 22) {
        pointerMode = 'resize-layer'
        layerOrigin = { x: sel.x, y: sel.y, scale: sel.scale }
        return
      }
    }
    for (let i = layers.value.length - 1; i >= 0; i -= 1) {
      const l = layers.value[i]
      const dw = l.w * l.scale
      const dh = l.h * l.scale
      if (pt.x >= l.x && pt.x <= l.x + dw && pt.y >= l.y && pt.y <= l.y + dh) {
        selectedLayerId.value = l.id
        pointerMode = 'drag-layer'
        layerOrigin = { x: l.x, y: l.y, scale: l.scale }
        renderStage()
        return
      }
    }
    selectedLayerId.value = ''
    renderStage()
    return
  }

  if (activeTool.value === 'brush') {
    pointerMode = 'brush'
    activeAnnotation = { kind: 'brush', color: strokeColor.value, size: Math.max(4, Math.round(brushSize.value * 0.35)), points: [pt] }
    annotations.value.push(activeAnnotation)
    renderStage()
    return
  }

  if (activeTool.value === 'arrow') {
    pointerMode = 'arrow'
    activeAnnotation = { kind: 'arrow', color: strokeColor.value, size: 7, from: pt, to: pt }
    annotations.value.push(activeAnnotation)
    renderStage()
    return
  }

  if (activeTool.value === 'mask' || activeTool.value === 'mask-erase') {
    pointerMode = 'mask'
    paintMaskDot(pt, pt, activeTool.value === 'mask-erase')
    renderStage()
  }
}

function onPointerMove(ev: PointerEvent) {
  if (pointerMode === 'none') return
  const pt = canvasCoords(ev)
  if (pointerMode === 'drag-layer' && selectedLayer.value) {
    selectedLayer.value.x = layerOrigin.x + (pt.x - dragStartPt.x)
    selectedLayer.value.y = layerOrigin.y + (pt.y - dragStartPt.y)
    renderStage()
  } else if (pointerMode === 'resize-layer' && selectedLayer.value) {
    const l = selectedLayer.value
    const newW = Math.max(40, pt.x - l.x)
    l.scale = Math.max(0.15, Math.min(2.8, newW / Math.max(1, l.w)))
    renderStage()
  } else if (pointerMode === 'brush' && activeAnnotation?.kind === 'brush') {
    activeAnnotation.points.push(pt)
    renderStage()
  } else if (pointerMode === 'arrow' && activeAnnotation?.kind === 'arrow') {
    activeAnnotation.to = pt
    renderStage()
  } else if (pointerMode === 'mask') {
    paintMaskDot(dragStartPt, pt, activeTool.value === 'mask-erase')
    dragStartPt = pt
    renderStage()
  }
}

function onPointerUp() {
  if (pointerMode === 'mask' && activeTool.value === 'mask-erase' && maskCanvas) {
    const mctx = maskCanvas.getContext('2d')
    if (mctx) {
      const data = mctx.getImageData(0, 0, maskCanvas.width, maskCanvas.height).data
      let anyAlpha = false
      for (let i = 3; i < data.length; i += 16) {
        if (data[i] > 10) {
          anyAlpha = true
          break
        }
      }
      hasMaskPixels.value = anyAlpha
    }
  }
  pointerMode = 'none'
  activeAnnotation = null
  renderStage()
}

function canvasToBlob(c: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    c.toBlob((b) => (b ? resolve(b) : reject(new Error('画布导出失败'))), 'image/png')
  })
}

async function buildExportFiles(): Promise<{ baseBlob: Blob; baseDataUrl: string; maskFile: File | null }> {
  const { w, h } = logicalSize.value
  const outCanvas = document.createElement('canvas')
  outCanvas.width = w
  outCanvas.height = h
  const octx = outCanvas.getContext('2d')!
  drawBaseComposition(octx, w, h, true)
  const baseBlob = await canvasToBlob(outCanvas)
  const baseDataUrl = outCanvas.toDataURL('image/png')

  let maskFile: File | null = null
  if (hasMaskPixels.value && maskCanvas) {
    // OpenAI /v1/images/edits mask convention: transparent pixels (alpha=0) indicate areas to edit
    const mOut = document.createElement('canvas')
    mOut.width = w
    mOut.height = h
    const mctx = mOut.getContext('2d')!
    mctx.fillStyle = '#000000'
    mctx.fillRect(0, 0, w, h)
    mctx.globalCompositeOperation = 'destination-out'
    mctx.drawImage(maskCanvas, 0, 0)
    const mBlob = await canvasToBlob(mOut)
    maskFile = new File([mBlob], `inpaint-mask-${Date.now()}.png`, { type: 'image/png' })
  }
  return { baseBlob, baseDataUrl, maskFile }
}

async function downloadMask() {
  try {
    exporting.value = true
    const { maskFile } = await buildExportFiles()
    if (!maskFile) return
    const url = URL.createObjectURL(maskFile)
    const link = document.createElement('a')
    link.href = url
    link.download = maskFile.name
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } finally {
    exporting.value = false
  }
}

async function applyToVideoFirstFrame() {
  try {
    exporting.value = true
    const { baseBlob } = await buildExportFiles()
    const baseFile = new File([baseBlob], `canvas-firstframe-${Date.now()}.png`, { type: 'image/png' })
    emit('apply-video', { baseFile, aspectRatio: activeRatio.value })
  } finally {
    exporting.value = false
  }
}

async function saveToCurrentFolder() {
  try {
    exporting.value = true
    const { baseDataUrl } = await buildExportFiles()
    emit('save-gallery', { dataUrl: baseDataUrl, name: `画布构图-${activeRatio.value.replace(':', 'x')}` })
  } finally {
    exporting.value = false
  }
}

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    layers.value = []
    annotations.value = []
    selectedLayerId.value = ''
    activeTool.value = 'move'
    if (props.initialRatio && ratioPresets.some((r) => r.ratio === props.initialRatio)) {
      activeRatio.value = props.initialRatio
    }
    await nextTick()
    ensureMaskCanvas()
    clearMaskCanvas()
    const init = props.initialAssets || []
    for (let i = 0; i < init.length; i += 1) {
      if (init[i]?.url) {
        await addLayerFromUrl(init[i].url, init[i].name || `素材 ${i + 1}`, init.length === 1)
      }
    }
    renderStage()
  },
)
</script>
