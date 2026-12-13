<template>
  <Teleport to="body">
    <Transition name="ka-task-fade">
      <div v-if="open" class="ka-task-mask" @click.self="emit('close')">
        <section class="ka-task-panel" role="dialog" aria-modal="true" aria-label="任务中心">
          <header class="ka-task-head">
            <div class="ka-task-head-main">
              <strong>任务中心</strong>
              <span class="ka-task-head-sub">{{ headSummary }}</span>
            </div>
            <div class="ka-task-head-actions">
              <button type="button" class="ka-task-icon-btn" :title="'刷新'" @click="load(true)">
                <Icon icon="lucide:refresh-cw" width="14" height="14" :class="{ spin: loading }" />
              </button>
              <button type="button" class="ka-task-icon-btn" title="关闭" @click="emit('close')">
                <Icon icon="lucide:x" width="15" height="15" />
              </button>
            </div>
          </header>

          <div class="ka-task-filters">
            <button
              v-for="chip in statusChips"
              :key="chip.id"
              type="button"
              class="ka-task-chip"
              :class="{ active: statusFilter === chip.id, empty: chip.count === 0 }"
              @click="setStatus(chip.id)"
            >
              <span>{{ chip.label }}</span>
              <span v-if="chip.count > 0" class="ka-task-chip-count">{{ chip.count }}</span>
            </button>
            <span class="ka-task-filter-sep"></span>
            <button
              v-for="media in mediaChips"
              :key="media.id"
              type="button"
              class="ka-task-chip subtle"
              :class="{ active: mediaFilter === media.id }"
              @click="setMedia(media.id)"
            >
              {{ media.label }}
            </button>
            <input
              v-model="keyword"
              type="search"
              class="ka-task-search"
              placeholder="搜索名称 / 提示词 / 模型"
              @keyup.enter="load(true)"
            />
          </div>

          <div v-if="errorMessage" class="ka-task-banner danger">{{ errorMessage }}</div>
          <div v-else-if="snapshot?.concurrency" class="ka-task-banner subtle">
            <span>
              并发 {{ snapshot.concurrency.in_flight }}/{{ snapshot.concurrency.limits.max_total }}
              （单模型 {{ snapshot.concurrency.limits.max_per_model }}，单连接 {{ snapshot.concurrency.limits.max_per_connection }}）
            </span>
            <span v-if="snapshot.retry_policy">自动重试上限 {{ snapshot.retry_policy.max_attempts }} 次</span>
          </div>

          <div class="ka-task-list">
            <div v-if="!items.length && !loading" class="ka-task-empty">
              <Icon icon="lucide:inbox" width="26" height="26" />
              <p>没有符合条件的任务</p>
            </div>
            <article
              v-for="item in items"
              :key="item.id"
              class="ka-task-row"
              :class="[`is-${item.status}`]"
            >
              <div class="ka-task-thumb">
                <img v-if="item.thumbnail_url" :src="item.thumbnail_url" alt="" loading="lazy" />
                <video v-else-if="item.video_url" :src="item.video_url" muted playsinline preload="metadata"></video>
                <Icon
                  v-else
                  :icon="item.media_type === 'video' ? 'lucide:clapperboard' : 'lucide:image'"
                  width="17"
                  height="17"
                />
              </div>

              <div class="ka-task-body">
                <div class="ka-task-title-row">
                  <span class="ka-task-title" :title="item.full_prompt || item.name">{{ item.name || item.model }}</span>
                  <span class="ka-task-badge" :class="item.status">
                    <Icon v-if="isActive(item.status)" icon="lucide:loader-circle" class="spin" width="11" height="11" />
                    {{ item.status_label || item.status }}
                  </span>
                  <span v-if="attemptLabel(item)" class="ka-task-badge subtle">{{ attemptLabel(item) }}</span>
                </div>

                <div class="ka-task-meta-row">
                  <span class="ka-task-model">{{ item.model }}</span>
                  <span v-if="item.connection_name">{{ item.connection_name }}</span>
                  <span v-if="item.media_type === 'image' && (item.count || 1) > 1">
                    {{ item.succeeded || 0 }}/{{ item.count }} 张
                  </span>
                  <span v-if="durationLabel(item)">{{ durationLabel(item) }}</span>
                  <span>{{ relativeTime(item.updated_at || item.created_at) }}</span>
                </div>

                <div v-if="isActive(item.status)" class="ka-task-progress">
                  <div class="ka-task-progress-track">
                    <div class="ka-task-progress-bar" :style="{ width: `${progressPercent(item)}%` }"></div>
                  </div>
                  <span class="ka-task-progress-text">{{ item.queue_reason || stageText(item) || '生成中' }}</span>
                </div>

                <div v-if="item.error" class="ka-task-error" :title="item.error">
                  <span v-if="item.error_label" class="ka-task-error-kind">{{ item.error_label }}</span>
                  <span class="ka-task-error-text">{{ item.error }}</span>
                </div>
                <div v-else-if="item.queue_reason && !isActive(item.status)" class="ka-task-hint">
                  {{ item.queue_reason }}
                </div>
              </div>

              <div class="ka-task-actions">
                <button
                  v-if="item.can_cancel"
                  type="button"
                  class="ka-task-btn warn"
                  :disabled="busyId === item.id"
                  @click="cancelJob(item)"
                >
                  <Icon icon="lucide:square" width="12" height="12" />
                  取消
                </button>
                <button
                  v-if="item.can_retry"
                  type="button"
                  class="ka-task-btn"
                  :disabled="busyId === item.id"
                  :title="retryTitle(item)"
                  @click="retryJob(item)"
                >
                  <Icon icon="lucide:rotate-ccw" width="12" height="12" />
                  重试
                </button>
                <button
                  v-if="(item.succeeded || 0) > 0 || item.thumbnail_url || item.video_url"
                  type="button"
                  class="ka-task-btn subtle"
                  @click="emit('open-view', item.media_type === 'video' ? 'video' : 'create')"
                >
                  查看
                </button>
              </div>
            </article>
          </div>

          <footer class="ka-task-foot">
            <span v-if="total > items.length">显示前 {{ items.length }} / {{ total }} 条</span>
            <span v-else>共 {{ total }} 条</span>
            <span class="ka-task-foot-hint">取消仅保证本地停止；上游是否已停止见任务说明</span>
          </footer>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

export interface TaskCenterItem {
  id: string
  name?: string
  media_type?: 'image' | 'video'
  status: string
  status_label?: string
  status_hint?: string
  model?: string
  connection_name?: string
  prompt?: string
  full_prompt?: string
  created_at?: string
  updated_at?: string
  completed_at?: string
  duration_seconds?: number
  count?: number
  succeeded?: number
  failed?: number
  attempts?: number
  max_attempts?: number
  error?: string
  error_label?: string
  error_kind?: string
  retryable?: boolean
  resumable?: boolean
  can_cancel?: boolean
  can_retry?: boolean
  queue_reason?: string
  progress?: { percent?: number; stage?: string; known?: boolean }
  thumbnail_url?: string
  video_url?: string
  remote_task_id?: string
}

interface StatusChip {
  id: string
  label: string
  count: number
}

const ACTIVE_STATUSES = ['queued', 'running']

const props = withDefaults(defineProps<{
  open: boolean
  request: (path: string, options?: RequestInit) => Promise<any>
  notify?: (kind: 'success' | 'error' | 'info', message: string) => void
}>(), {
  notify: undefined,
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'open-view', view: 'create' | 'video'): void
}>()

const items = ref<TaskCenterItem[]>([])
const total = ref(0)
const counts = ref<Record<string, number>>({})
const snapshot = ref<any>(null)
const loading = ref(false)
const busyId = ref('')
const errorMessage = ref('')
const statusFilter = ref('all')
const mediaFilter = ref<'all' | 'image' | 'video'>('all')
const keyword = ref('')

let pollTimer: ReturnType<typeof setInterval> | null = null

const STATUS_CHIPS: Array<{ id: string; label: string }> = [
  { id: 'all', label: '全部' },
  { id: 'queued', label: '排队中' },
  { id: 'running', label: '运行中' },
  { id: 'completed', label: '已完成' },
  { id: 'failed', label: '失败' },
  { id: 'interrupted', label: '已中断' },
  { id: 'cancelled', label: '已取消' },
]

const MEDIA_CHIPS: Array<{ id: 'all' | 'image' | 'video'; label: string }> = [
  { id: 'all', label: '全部类型' },
  { id: 'image', label: '图片' },
  { id: 'video', label: '视频' },
]

const statusChips = computed<StatusChip[]>(() => STATUS_CHIPS.map((chip) => ({
  ...chip,
  count: chip.id === 'all'
    ? Object.values(counts.value).reduce((sum, n) => sum + Number(n || 0), 0)
    : Number(counts.value[chip.id] || 0),
})))

const mediaChips = MEDIA_CHIPS

const headSummary = computed(() => {
  const active = ACTIVE_STATUSES.reduce((sum, status) => sum + Number(counts.value[status] || 0), 0)
  if (active > 0) return `${active} 个任务进行中`
  return total.value ? `${total.value} 条任务记录` : '暂无任务记录'
})

function isActive(status: string) {
  return ACTIVE_STATUSES.includes(status)
}

function progressPercent(item: TaskCenterItem) {
  const value = Number(item.progress?.percent ?? 0)
  return Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0))
}

const STAGE_TEXT: Record<string, string> = {
  waiting: '等待并发槽位',
  submitted: '已提交上游',
  running: '生成中',
  downloading: '下载结果',
  archiving: '归档中',
}

function stageText(item: TaskCenterItem) {
  return STAGE_TEXT[String(item.progress?.stage || '')] || ''
}

function attemptLabel(item: TaskCenterItem) {
  const attempts = Number(item.attempts || 1)
  const max = Number(item.max_attempts || 1)
  return max > 1 && attempts > 1 ? `第 ${attempts}/${max} 次尝试` : ''
}

function durationLabel(item: TaskCenterItem) {
  const seconds = Number(item.duration_seconds || 0)
  if (!seconds || seconds <= 0) return ''
  if (seconds < 60) return `${seconds} 秒`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) {
    const rest = seconds % 60
    return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分`
  }
  const hours = Math.floor(minutes / 60)
  return `${hours} 小时 ${minutes % 60} 分`
}

function relativeTime(iso?: string) {
  if (!iso) return ''
  const ts = Date.parse(iso)
  if (Number.isNaN(ts)) return ''
  const diff = Math.max(0, Math.floor((Date.now() - ts) / 1000))
  if (diff < 45) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  const date = new Date(ts)
  return `${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

function retryTitle(item: TaskCenterItem) {
  if (item.resumable) return '重新提交会新建任务；上游已受理建议用「续取」避免重复扣费'
  if (item.error_kind === 'auth' || item.error_kind === 'quota') return '请先修复密钥或额度，否则重试会再次失败'
  return '按原参数重新提交一个新任务'
}

function setStatus(id: string) {
  if (statusFilter.value === id) return
  statusFilter.value = id
  void load(true)
}

function setMedia(id: 'all' | 'image' | 'video') {
  if (mediaFilter.value === id) return
  mediaFilter.value = id
  void load(true)
}

async function load(force = false) {
  if (!props.open && !force) return
  loading.value = true
  errorMessage.value = ''
  try {
    const params = new URLSearchParams({ limit: '50', offset: '0' })
    if (statusFilter.value !== 'all') params.set('status', statusFilter.value)
    if (mediaFilter.value !== 'all') params.set('media_type', mediaFilter.value)
    if (keyword.value.trim()) params.set('keyword', keyword.value.trim())
    const [page, center] = await Promise.all([
      props.request(`/api/jobs?${params.toString()}`),
      props.request('/api/jobs/center').catch(() => null),
    ])
    items.value = Array.isArray(page?.items) ? page.items : []
    total.value = Number(page?.total || items.value.length)
    counts.value = page?.counts && typeof page.counts === 'object' ? page.counts : {}
    snapshot.value = center
  } catch (error: any) {
    errorMessage.value = String(error?.message || error || '任务列表加载失败')
  } finally {
    loading.value = false
    schedulePoll()
  }
}

function schedulePoll() {
  stopPoll()
  const hasActive = items.value.some((item) => isActive(item.status))
  if (!props.open || !hasActive) return
  pollTimer = setInterval(() => { void load(false) }, 4000)
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function cancelJob(item: TaskCenterItem) {
  if (busyId.value) return
  busyId.value = item.id
  try {
    const result = await props.request(`/api/jobs/${encodeURIComponent(item.id)}/cancel`, {
      method: 'POST',
      body: JSON.stringify({ reason: '用户从任务中心取消' }),
      headers: { 'Content-Type': 'application/json' },
    })
    props.notify?.('info', String(result?.note || '已请求取消'))
    await load(true)
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '取消失败'))
  } finally {
    busyId.value = ''
  }
}

async function retryJob(item: TaskCenterItem) {
  if (busyId.value) return
  busyId.value = item.id
  try {
    const result = await props.request(`/api/jobs/${encodeURIComponent(item.id)}/retry`, {
      method: 'POST',
      body: '{}',
      headers: { 'Content-Type': 'application/json' },
    })
    props.notify?.('success', `已重新提交任务 ${String(result?.job?.id || '').slice(0, 8)}`)
    await load(true)
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '重试失败'))
  } finally {
    busyId.value = ''
  }
}

watch(() => props.open, (open) => {
  if (open) {
    void load(true)
  } else {
    stopPoll()
  }
})

onBeforeUnmount(stopPoll)
</script>

<style scoped>
.ka-task-mask {
  position: fixed;
  inset: 0;
  z-index: 3200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--st-backdrop);
  backdrop-filter: blur(6px);
}

.ka-task-panel {
  display: flex;
  flex-direction: column;
  width: min(880px, 100%);
  max-height: min(82vh, 760px);
  overflow: hidden;
  background: var(--st-popover);
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-xl);
  box-shadow: var(--st-shadow-float);
  color: var(--st-text);
}

.ka-task-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--st-border);
}

.ka-task-head-main {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.ka-task-head-main strong { font-size: 15px; }

.ka-task-head-sub {
  font-size: 12px;
  color: var(--st-text-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ka-task-head-actions { display: flex; gap: 6px; flex: none; }

.ka-task-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}

.ka-task-icon-btn:hover { background: var(--st-active-soft); color: var(--st-text); }

.ka-task-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 10px 18px;
  border-bottom: 1px solid var(--st-border);
}

.ka-task-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}

.ka-task-chip.active {
  background: var(--st-active-soft);
  border-color: var(--st-border-strong);
  color: var(--st-text);
}

.ka-task-chip.empty { opacity: 0.5; }
.ka-task-chip.subtle { font-size: 11.5px; }
.ka-task-chip-count { font-size: 11px; color: var(--st-text-3); }
.ka-task-filter-sep { width: 1px; height: 16px; background: var(--st-border); margin: 0 4px; }

.ka-task-search {
  flex: 1;
  min-width: 140px;
  padding: 5px 10px;
  font-size: 12px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  background: var(--st-inset);
  color: var(--st-text);
  outline: none;
}

.ka-task-search:focus { border-color: var(--st-border-focus); }

.ka-task-banner {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 18px;
  font-size: 11.5px;
  border-bottom: 1px solid var(--st-border);
}

.ka-task-banner.subtle { color: var(--st-text-3); }
.ka-task-banner.danger { color: var(--st-danger); background: var(--st-danger-soft); }

.ka-task-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ka-task-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 48px 0;
  color: var(--st-text-3);
  font-size: 12.5px;
}

.ka-task-row {
  display: flex;
  gap: 10px;
  padding: 10px;
  border-radius: var(--st-radius-md);
  border: 1px solid var(--st-border);
  background: var(--st-card);
}

.ka-task-row.is-running { border-color: var(--st-warn-border); }
.ka-task-row.is-failed { border-color: var(--st-danger-border); }
.ka-task-row.is-interrupted { border-color: var(--st-border-strong); }

.ka-task-thumb {
  flex: none;
  width: 46px;
  height: 46px;
  border-radius: 10px;
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--st-inset);
  color: var(--st-text-3);
}

.ka-task-thumb img,
.ka-task-thumb video { width: 100%; height: 100%; object-fit: cover; }

.ka-task-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }

.ka-task-title-row { display: flex; align-items: center; gap: 6px; min-width: 0; }

.ka-task-title {
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ka-task-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  padding: 1px 7px;
  font-size: 10.5px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  color: var(--st-text-2);
}

.ka-task-badge.running,
.ka-task-badge.queued { color: var(--st-warn); border-color: var(--st-warn-border); background: var(--st-warn-soft); }
.ka-task-badge.completed { color: var(--st-ok); border-color: var(--st-ok-border); background: var(--st-ok-soft); }
.ka-task-badge.failed { color: var(--st-danger); border-color: var(--st-danger-border); background: var(--st-danger-soft); }
.ka-task-badge.interrupted { color: var(--st-warn); border-color: var(--st-warn-border); }
.ka-task-badge.cancelled { color: var(--st-text-3); }
.ka-task-badge.subtle { color: var(--st-text-3); border-style: dashed; }

.ka-task-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11.5px;
  color: var(--st-text-3);
}

.ka-task-model { color: var(--st-text-2); }

.ka-task-progress { display: flex; align-items: center; gap: 8px; margin-top: 2px; }

.ka-task-progress-track {
  flex: 1;
  height: 4px;
  border-radius: 999px;
  background: var(--st-capsule-track);
  overflow: hidden;
}

.ka-task-progress-bar {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--st-warn), var(--st-ok));
  transition: width 0.4s var(--st-ease-out);
}

.ka-task-progress-text { font-size: 11px; color: var(--st-text-3); flex: none; }

.ka-task-error,
.ka-task-hint {
  display: flex;
  gap: 6px;
  font-size: 11.5px;
  line-height: 1.45;
  overflow: hidden;
}

.ka-task-error { color: var(--st-danger); }
.ka-task-hint { color: var(--st-text-3); }

.ka-task-error-kind {
  flex: none;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--st-danger-soft);
}

.ka-task-error-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ka-task-actions { display: flex; align-items: flex-start; gap: 6px; flex: none; }

.ka-task-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 9px;
  font-size: 11.5px;
  border-radius: 8px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
  white-space: nowrap;
}

.ka-task-btn:hover:not(:disabled) { background: var(--st-active-soft); color: var(--st-text); }
.ka-task-btn:disabled { opacity: 0.55; cursor: default; }
.ka-task-btn.warn { color: var(--st-warn); border-color: var(--st-warn-border); }
.ka-task-btn.subtle { color: var(--st-text-3); }

.ka-task-foot {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 9px 18px;
  border-top: 1px solid var(--st-border);
  font-size: 11px;
  color: var(--st-text-3);
}

.ka-task-foot-hint { color: var(--st-text-3); opacity: 0.8; }

.ka-task-fade-enter-active,
.ka-task-fade-leave-active { transition: opacity 0.18s var(--st-ease-out); }
.ka-task-fade-enter-from,
.ka-task-fade-leave-to { opacity: 0; }

.spin { animation: ka-task-spin 1s linear infinite; }

@keyframes ka-task-spin {
  to { transform: rotate(360deg); }
}

@media (max-width: 768px) {
  .ka-task-mask { padding: 0; align-items: flex-end; }
  .ka-task-panel { max-height: 92vh; border-radius: var(--st-radius-lg) var(--st-radius-lg) 0 0; }
  .ka-task-actions { flex-direction: column; }
  .ka-task-foot-hint { display: none; }
}
</style>
