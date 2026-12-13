<template>
  <div v-if="items.length" ref="rootEl" class="ka-hist-pop-wrap">
    <button
      type="button"
      class="ka-hist-trigger"
      :class="{ open: isOpen, 'has-active': Boolean(activeId) }"
      @click="isOpen = !isOpen"
    >
      <span v-if="runningCount > 0" class="ka-hist-live-dot" aria-hidden="true"></span>
      <Icon v-else icon="lucide:history" width="13.5" height="13.5" class="ka-hist-trigger-icon" />
      <span class="ka-hist-trigger-label">{{ triggerLabel }}</span>
      <span class="ka-hist-count-pill">{{ items.length }}</span>
      <Icon icon="lucide:chevron-down" width="13" height="13" class="ka-hist-chevron" :class="{ open: isOpen }" />
    </button>

    <Transition name="ka-pop">
      <div v-if="isOpen" class="ka-hist-panel" role="dialog" :aria-label="panelTitle">
        <header class="ka-hist-head">
          <div class="ka-hist-head-left">
            <strong>{{ panelTitle }}</strong>
            <span>{{ items.length }} 条</span>
          </div>
          <div class="ka-hist-head-actions">
            <button
              v-if="failedIds.length"
              type="button"
              class="ka-hist-head-btn warn"
              title="一键清理所有失败/中断/取消的任务记录"
              @click="emitClearFailed"
            >
              清除失败 ({{ failedIds.length }})
            </button>
            <button
              v-if="deletableIds.length"
              type="button"
              class="ka-hist-head-btn"
              title="清空任务记录列表（不影响作品归档中已保存的原图）"
              @click="emitClearAll"
            >
              清空记录
            </button>
          </div>
        </header>

        <div class="ka-hist-list">
          <button
            type="button"
            class="ka-hist-wall-item"
            :class="{ active: !activeId }"
            @click="selectWall"
          >
            <span class="ka-hist-wall-icon">
              <Icon icon="lucide:layout-grid" width="14" height="14" />
            </span>
            <span class="ka-hist-wall-text">{{ wallLabel }}</span>
            <Icon v-if="!activeId" icon="lucide:check" width="13.5" height="13.5" style="color: var(--st-text)" />
          </button>

          <div
            v-for="item in items"
            :key="item.id"
            class="ka-hist-row"
            :class="{
              active: activeId === item.id,
              'is-failed': item.status === 'failed' && !(item.succeeded && item.succeeded > 0),
              'is-pending': isActive(item.status),
            }"
            @click="selectItem(item)"
          >
            <div class="ka-hist-thumb">
              <img v-if="item.thumbnail_url" :src="item.thumbnail_url" alt="" loading="lazy" />
              <video
                v-else-if="item.video_url"
                :src="item.video_url"
                muted
                playsinline
                preload="metadata"
              ></video>
              <Icon
                v-else-if="isActive(item.status)"
                icon="lucide:loader-circle"
                class="spin"
                width="15"
                height="15"
              />
              <Icon
                v-else-if="item.status === 'failed'"
                icon="lucide:triangle-alert"
                width="15"
                height="15"
                style="color: var(--st-danger)"
              />
              <Icon
                v-else-if="item.status === 'cancelled'"
                icon="lucide:square"
                width="15"
                height="15"
                style="color: var(--st-text-3)"
              />
              <Icon
                v-else-if="item.status === 'interrupted'"
                icon="lucide:unplug"
                width="15"
                height="15"
                style="color: var(--st-warn)"
              />
              <Icon
                v-else
                :icon="mediaType === 'video' ? 'lucide:clapperboard' : 'lucide:image'"
                width="15"
                height="15"
              />
            </div>

            <div class="ka-hist-meta">
              <div class="ka-hist-title-row">
                <span class="ka-hist-item-title" :title="item.prompt || itemTitle(item)">{{ itemTitle(item) }}</span>
                <span class="ka-hist-tag" :class="statusTone(item)">{{ statusText(item) }}</span>
                <span v-if="attemptText(item)" class="ka-hist-tag muted">{{ attemptText(item) }}</span>
              </div>
              <div class="ka-hist-sub-row">
                <span class="ka-hist-model">{{ item.model }}</span>
                <span v-if="mediaType === 'image' && (item.count || 1) > 1">{{ item.count }}张</span>
                <span v-if="(item.reference_count || 0) > 0">{{ item.reference_count }}图参考</span>
                <span v-if="durationText(item)">{{ durationText(item) }}</span>
                <span v-if="formatRelTime(item.updated_at || item.created_at)">{{ formatRelTime(item.updated_at || item.created_at) }}</span>
              </div>
              <div v-if="isActive(item.status) && progressPercent(item) > 0" class="ka-hist-progress">
                <div class="ka-hist-progress-track">
                  <div class="ka-hist-progress-bar" :style="{ width: `${progressPercent(item)}%` }"></div>
                </div>
                <span v-if="item.queue_reason" class="ka-hist-progress-text">{{ item.queue_reason }}</span>
              </div>
              <div v-else-if="item.error" class="ka-hist-error" :title="item.error">
                <span v-if="item.error_label" class="ka-hist-error-kind">{{ item.error_label }}</span>
                <span class="ka-hist-error-text">{{ item.error }}</span>
              </div>
            </div>

            <div class="ka-hist-actions" @click.stop>
              <button
                v-if="item.can_cancel"
                type="button"
                class="ka-hist-icon-btn warn"
                title="取消此任务（本地停止；上游是否已停止见任务中心说明）"
                @click="$emit('cancel', item)"
              >
                <Icon icon="lucide:square" width="13" height="13" />
              </button>
              <button
                v-if="item.can_retry"
                type="button"
                class="ka-hist-icon-btn"
                title="按原参数重新提交一个新任务"
                @click="$emit('retry', item)"
              >
                <Icon icon="lucide:rotate-ccw" width="13" height="13" />
              </button>
              <button
                v-if="item.prompt || (item.reference_count || 0) > 0"
                type="button"
                class="ka-hist-icon-btn"
                title="回填完整提示词、比例规格与原参考图"
                @click="$emit('refill', item); isOpen = false"
              >
                <Icon icon="lucide:corner-up-left" width="13" height="13" />
              </button>
              <button
                v-if="!isActive(item.status)"
                type="button"
                class="ka-hist-icon-btn danger"
                title="删除此条记录"
                @click="$emit('delete', item)"
              >
                <Icon icon="lucide:trash-2" width="13" height="13" />
              </button>
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { deriveSmartJobTitle } from '../studioRuntime'

export interface HistoryRecordItem {
  id: string
  media_type?: 'image' | 'video'
  name: string
  status: string
  status_label?: string
  created_at: string
  updated_at?: string
  completed_at?: string
  duration_seconds?: number
  model: string
  prompt?: string
  full_prompt?: string
  submitted_aspect_ratio?: string
  submitted_image_size?: string
  reference_count?: number
  count: number
  succeeded?: number
  failed?: number
  attempts?: number
  max_attempts?: number
  can_cancel?: boolean
  can_retry?: boolean
  error?: string
  error_label?: string
  queue_reason?: string
  progress?: { percent?: number; stage?: string; known?: boolean }
  thumbnail_url?: string
  video_url?: string
}

const ACTIVE_STATUSES = ['queued', 'running']

const props = withDefaults(defineProps<{
  items: HistoryRecordItem[]
  activeId?: string
  mediaType?: 'image' | 'video'
  wallLabel?: string
  panelTitle?: string
}>(), {
  activeId: '',
  mediaType: 'image',
  wallLabel: '近期作品墙',
  panelTitle: '创作记录',
})

const emit = defineEmits<{
  (e: 'select', jobId: string): void
  (e: 'refill', item: HistoryRecordItem): void
  (e: 'delete', item: HistoryRecordItem): void
  (e: 'delete-many', ids: string[]): void
  (e: 'cancel', item: HistoryRecordItem): void
  (e: 'retry', item: HistoryRecordItem): void
}>()

const rootEl = ref<HTMLElement | null>(null)
const isOpen = ref(false)

function isActive(status: string) {
  return ACTIVE_STATUSES.includes(status)
}

function itemTitle(item: HistoryRecordItem): string {
  return deriveSmartJobTitle(item.prompt, item.name, props.mediaType)
}

const activeItem = computed(() => props.items.find((i) => i.id === props.activeId) || null)

const triggerLabel = computed(() => {
  if (activeItem.value) return itemTitle(activeItem.value)
  return '创作记录'
})

const runningCount = computed(() => props.items.filter((i) => isActive(i.status)).length)

const failedIds = computed(() => (
  props.items
    .filter((i) => ['failed', 'interrupted', 'cancelled'].includes(i.status))
    .map((i) => i.id)
))

const deletableIds = computed(() => (
  props.items
    .filter((i) => !isActive(i.status))
    .map((i) => i.id)
))

const STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '生成中',
  completed: '已完成',
  failed: '失败',
  interrupted: '已中断',
  cancelled: '已取消',
}

function statusText(item: HistoryRecordItem): string {
  if (item.status === 'failed' && (item.succeeded || 0) > 0) {
    return `${item.succeeded}/${item.count || 1}张`
  }
  return item.status_label || STATUS_LABELS[item.status] || item.status
}

function statusTone(item: HistoryRecordItem): string {
  if (isActive(item.status)) return 'running'
  if (item.status === 'completed') return 'ok'
  if (item.status === 'failed') return (item.succeeded || 0) > 0 ? 'warn' : 'danger'
  if (item.status === 'interrupted') return 'warn'
  return 'muted'
}

function attemptText(item: HistoryRecordItem): string {
  const attempts = Number(item.attempts || 1)
  const max = Number(item.max_attempts || 1)
  return max > 1 && attempts > 1 ? `第${attempts}/${max}次` : ''
}

function durationText(item: HistoryRecordItem): string {
  const seconds = Number(item.duration_seconds || 0)
  if (!seconds || seconds <= 0) return ''
  if (seconds < 60) return `${seconds}秒`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) {
    const rest = seconds % 60
    return rest ? `${minutes}分${rest}秒` : `${minutes}分`
  }
  return `${Math.floor(minutes / 60)}小时${minutes % 60}分`
}

function progressPercent(item: HistoryRecordItem): number {
  const value = Number(item.progress?.percent ?? 0)
  return Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0))
}

function selectWall() {
  emit('select', '')
  isOpen.value = false
}

function selectItem(item: HistoryRecordItem) {
  emit('select', item.id)
  isOpen.value = false
}

function emitClearFailed() {
  if (failedIds.value.length) {
    emit('delete-many', [...failedIds.value])
  }
}

function emitClearAll() {
  if (deletableIds.value.length) {
    emit('delete-many', [...deletableIds.value])
    isOpen.value = false
  }
}

function formatRelTime(iso?: string): string {
  if (!iso) return ''
  const ts = Date.parse(iso)
  if (Number.isNaN(ts)) return ''
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000))
  if (diffSec < 45) return '刚刚'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}小时前`
  const d = new Date(ts)
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

function onDocPointerDown(event: MouseEvent) {
  if (!isOpen.value) return
  const target = event.target as Node | null
  if (rootEl.value && target && !rootEl.value.contains(target)) {
    isOpen.value = false
  }
}

function onDocKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && isOpen.value) {
    isOpen.value = false
  }
}

onMounted(() => {
  document.addEventListener('mousedown', onDocPointerDown)
  document.addEventListener('keydown', onDocKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('mousedown', onDocPointerDown)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>

<style scoped>
.ka-hist-progress {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 3px;
}

.ka-hist-progress-track {
  flex: 1;
  height: 3px;
  border-radius: 999px;
  background: var(--st-capsule-track);
  overflow: hidden;
}

.ka-hist-progress-bar {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--st-warn), var(--st-ok));
  transition: width 0.4s var(--st-ease-out);
}

.ka-hist-progress-text {
  flex: none;
  font-size: 10.5px;
  color: var(--st-text-3);
}

.ka-hist-error {
  display: flex;
  gap: 5px;
  margin-top: 3px;
  font-size: 10.5px;
  color: var(--st-danger);
  overflow: hidden;
}

.ka-hist-error-kind {
  flex: none;
  padding: 0 4px;
  border-radius: 4px;
  background: var(--st-danger-soft);
}

.ka-hist-error-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ka-hist-tag.ok { color: var(--st-ok); }
.ka-hist-tag.muted { color: var(--st-text-3); }
.ka-hist-row.is-pending { border-color: var(--st-warn-border); }
.ka-hist-icon-btn.warn { color: var(--st-warn); }
</style>
