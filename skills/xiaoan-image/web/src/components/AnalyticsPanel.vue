<template>
  <Teleport to="body">
    <Transition name="ka-an-fade">
      <div v-if="open" class="ka-an-mask" @click.self="emit('close')">
        <section class="ka-an-panel" role="dialog" aria-modal="true" aria-label="运行与用量分析">
          <header class="ka-an-head">
            <div class="ka-an-head-main">
              <strong>运行与用量分析</strong>
              <span class="ka-an-head-sub">{{ rangeLabel }}</span>
            </div>
            <div class="ka-an-head-actions">
              <button
                v-for="option in dayOptions"
                :key="option"
                type="button"
                class="ka-an-chip"
                :class="{ active: days === option }"
                @click="setDays(option)"
              >{{ rangeText(option) }}</button>
              <button type="button" class="ka-an-icon" title="导出 CSV" @click="exportCsv">
                <Icon icon="lucide:download" width="14" height="14" />
              </button>
              <button type="button" class="ka-an-icon" title="刷新" @click="load(true)">
                <Icon icon="lucide:refresh-cw" width="14" height="14" :class="{ spin: loading }" />
              </button>
              <button type="button" class="ka-an-icon" title="关闭" @click="emit('close')">
                <Icon icon="lucide:x" width="15" height="15" />
              </button>
            </div>
          </header>

          <div v-if="errorMessage" class="ka-an-banner danger">{{ errorMessage }}</div>

          <div class="ka-an-body">
            <div class="ka-an-filters">
              <label class="ka-an-field">
                <span>模型</span>
                <select v-model="modelFilter" class="ka-an-select" @change="load(true)">
                  <option value="all">全部模型</option>
                  <option v-for="row in modelOptions" :key="row" :value="row">{{ row }}</option>
                </select>
              </label>
              <label class="ka-an-field">
                <span>类型</span>
                <select v-model="mediaFilter" class="ka-an-select" @change="load(true)">
                  <option value="all">全部类型</option>
                  <option value="image">图片</option>
                  <option value="video">视频</option>
                </select>
              </label>
              <span class="ka-an-basis">
                统计来源：{{ report?.basis?.source || '任务记录' }} · 样本 {{ report?.basis?.sample_jobs ?? 0 }} 个任务
              </span>
            </div>

            <div v-if="report" class="ka-an-cards">
              <div class="ka-an-card">
                <span class="ka-an-card-label">任务总数</span>
                <strong>{{ totals.jobs ?? 0 }}</strong>
                <small>进行中 {{ totals.active ?? 0 }}</small>
              </div>
              <div class="ka-an-card">
                <span class="ka-an-card-label">成功率</span>
                <strong>{{ rateText(totals.success_rate) }}</strong>
                <small>分母 {{ totals.terminal ?? 0 }} 个终态任务</small>
              </div>
              <div class="ka-an-card">
                <span class="ka-an-card-label">平均耗时</span>
                <strong>{{ durationText(totals.avg_duration_seconds) }}</strong>
                <small>P90 {{ durationText(totals.p90_duration_seconds) }}</small>
              </div>
              <div class="ka-an-card">
                <span class="ka-an-card-label">失败 / 中断 / 取消</span>
                <strong>{{ totals.failed ?? 0 }} / {{ totals.interrupted ?? 0 }} / {{ totals.cancelled ?? 0 }}</strong>
                <small>分开统计，不合并</small>
              </div>
            </div>

            <div v-if="report" class="ka-an-section">
              <h4>按天趋势</h4>
              <div class="ka-an-chart">
                <div v-for="day in report.by_day" :key="day.date" class="ka-an-bar-wrap" :title="dayTitle(day)">
                  <div class="ka-an-bar">
                    <div class="ka-an-bar-ok" :style="{ height: `${barHeight(day.completed)}%` }"></div>
                    <div class="ka-an-bar-fail" :style="{ height: `${barHeight(day.failed)}%` }"></div>
                    <div class="ka-an-bar-interrupt" :style="{ height: `${barHeight(day.interrupted)}%` }"></div>
                    <div class="ka-an-bar-cancel" :style="{ height: `${barHeight(day.cancelled)}%` }"></div>
                  </div>
                  <span class="ka-an-bar-label">{{ day.date.slice(5) }}</span>
                </div>
              </div>
              <div class="ka-an-legend">
                <span class="ok">已完成</span>
                <span class="fail">失败</span>
                <span class="interrupt">已中断</span>
                <span class="cancel">已取消</span>
              </div>
            </div>

            <div v-if="report" class="ka-an-section">
              <h4>按模型</h4>
              <table class="ka-an-table">
                <thead>
                  <tr>
                    <th>模型</th><th>任务</th><th>完成</th><th>失败</th><th>中断</th><th>取消</th>
                    <th>成功率</th><th>平均耗时</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in report.by_model" :key="row.model">
                    <td class="ka-an-model">{{ row.model }}</td>
                    <td>{{ row.jobs }}</td>
                    <td class="ok">{{ row.completed }}</td>
                    <td class="fail">{{ row.failed }}</td>
                    <td class="interrupt">{{ row.interrupted }}</td>
                    <td class="cancel">{{ row.cancelled }}</td>
                    <td>{{ rateText(row.success_rate) }}</td>
                    <td>{{ durationText(row.avg_duration_seconds) }}</td>
                  </tr>
                  <tr v-if="!report.by_model.length">
                    <td colspan="8" class="ka-an-empty">该时间范围内没有任务记录</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <div v-if="report" class="ka-an-section">
              <h4>用量与费用</h4>
              <p class="ka-an-note" :class="{ warn: !report.usage?.available }">{{ report.usage?.note }}</p>
              <table v-if="report.usage?.available" class="ka-an-table">
                <thead>
                  <tr><th>任务</th><th>模型</th><th>类型</th><th>用量字段</th></tr>
                </thead>
                <tbody>
                  <tr v-for="row in report.usage.items.slice(0, 20)" :key="row.job_id">
                    <td class="ka-an-model">{{ String(row.job_id).slice(0, 10) }}</td>
                    <td>{{ row.model }}</td>
                    <td>{{ row.media_type === 'video' ? '视频' : '图片' }}</td>
                    <td>{{ usageText(row) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <div v-if="report" class="ka-an-section">
              <h4>口径说明</h4>
              <ul class="ka-an-notes">
                <li v-for="note in report.basis?.notes || []" :key="note">{{ note }}</li>
              </ul>
            </div>
          </div>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, ref, watch } from 'vue'

type Bucket = {
  jobs?: number
  completed?: number
  failed?: number
  interrupted?: number
  cancelled?: number
  active?: number
  terminal?: number
  success_rate?: number | null
  avg_duration_seconds?: number | null
  p90_duration_seconds?: number | null
}

type Report = {
  range: { days: number; label: string; start: string; end: string }
  filters: { model: string; media_type: string }
  totals: Bucket
  by_model: Array<Bucket & { model: string }>
  by_day: Array<Bucket & { date: string }>
  usage: { available: boolean; items: Array<Record<string, any>>; note: string }
  basis: { source: string; sample_jobs: number; notes: string[]; job_ids: string[] }
}

const props = withDefaults(defineProps<{
  open: boolean
  api: (path: string, options?: RequestInit) => Promise<any>
}>(), {})

const emit = defineEmits<{ (e: 'close'): void }>()

const dayOptions = [1, 7, 30, 90]
const days = ref(7)
const modelFilter = ref('all')
const mediaFilter = ref('all')
const report = ref<Report | null>(null)
const loading = ref(false)
const errorMessage = ref('')

const totals = computed<Bucket>(() => report.value?.totals || {})
const rangeLabel = computed(() => report.value?.range?.label || `近 ${days.value} 天`)
const modelOptions = computed(() => (report.value?.by_model || []).map((row) => row.model))

const maxDayTotal = computed(() => {
  const rows = report.value?.by_day || []
  return Math.max(1, ...rows.map((row) => Number(row.jobs || 0)))
})

function rangeText(value: number): string {
  if (value === 1) return '今天'
  return `近 ${value} 天`
}

function setDays(value: number) {
  if (days.value === value) return
  days.value = value
  void load(true)
}

function rateText(value?: number | null): string {
  if (value === null || value === undefined) return '暂无数据'
  return `${(Number(value) * 100).toFixed(1)}%`
}

function durationText(value?: number | null): string {
  if (value === null || value === undefined || !Number(value)) return '未提供'
  const seconds = Number(value)
  if (seconds < 60) return `${seconds} 秒`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分 ${seconds % 60} 秒`
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`
}

function barHeight(count?: number): number {
  const value = Number(count || 0)
  if (!value) return 0
  return Math.max(4, Math.round((value / maxDayTotal.value) * 100))
}

function dayTitle(day: Bucket & { date: string }): string {
  return `${day.date} 完成 ${day.completed || 0} / 失败 ${day.failed || 0} / 中断 ${day.interrupted || 0} / 取消 ${day.cancelled || 0}`
}

function usageText(row: Record<string, any>): string {
  return Object.entries(row)
    .filter(([key]) => !['job_id', 'model', 'media_type'].includes(key))
    .map(([key, value]) => `${key}=${value}`)
    .join(' · ') || '—'
}

async function load(force = false) {
  if (!props.open && !force) return
  loading.value = true
  errorMessage.value = ''
  try {
    const params = new URLSearchParams({ days: String(days.value) })
    if (modelFilter.value !== 'all') params.set('model', modelFilter.value)
    if (mediaFilter.value !== 'all') params.set('media_type', mediaFilter.value)
    report.value = await props.api(`/api/analytics?${params.toString()}`)
  } catch (error: any) {
    errorMessage.value = String(error?.message || error || '统计数据加载失败')
  } finally {
    loading.value = false
  }
}

function exportCsv() {
  const params = new URLSearchParams({ days: String(days.value), format: 'csv' })
  if (modelFilter.value !== 'all') params.set('model', modelFilter.value)
  if (mediaFilter.value !== 'all') params.set('media_type', mediaFilter.value)
  window.open(`/api/analytics?${params.toString()}`, '_blank', 'noopener')
}

watch(() => props.open, (open) => {
  if (open) void load(true)
})
</script>

<style scoped>
.ka-an-mask {
  position: fixed;
  inset: 0;
  z-index: 3350;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: var(--st-backdrop);
  backdrop-filter: blur(6px);
}

.ka-an-panel {
  display: flex;
  flex-direction: column;
  width: min(960px, 100%);
  height: min(86vh, 800px);
  overflow: hidden;
  background: var(--st-popover);
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-xl);
  box-shadow: var(--st-shadow-float);
  color: var(--st-text);
}

.ka-an-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px 11px;
  border-bottom: 1px solid var(--st-border);
  flex-wrap: wrap;
}

.ka-an-head-main { display: flex; align-items: baseline; gap: 10px; }
.ka-an-head-main strong { font-size: 15px; }
.ka-an-head-sub { font-size: 12px; color: var(--st-text-3); }
.ka-an-head-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }

.ka-an-chip {
  padding: 3px 10px;
  font-size: 11.5px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}
.ka-an-chip.active { background: var(--st-active-soft); border-color: var(--st-border-strong); color: var(--st-text); }

.ka-an-icon {
  width: 28px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 9px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}
.ka-an-icon:hover { background: var(--st-active-soft); color: var(--st-text); }

.ka-an-banner { padding: 7px 18px; font-size: 11.5px; border-bottom: 1px solid var(--st-border); }
.ka-an-banner.danger { color: var(--st-danger); background: var(--st-danger-soft); }

.ka-an-body { flex: 1; overflow-y: auto; padding: 12px 18px 20px; }

.ka-an-filters { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }
.ka-an-field { display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--st-text-3); }

.ka-an-select {
  padding: 4px 8px;
  font-size: 11.5px;
  font-family: inherit;
  color: var(--st-text);
  background: var(--st-inset);
  border: 1px solid var(--st-border);
  border-radius: 8px;
  outline: none;
}

.ka-an-basis { font-size: 11px; color: var(--st-text-3); margin-left: auto; }

.ka-an-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin-bottom: 16px;
}

.ka-an-card {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 12px 14px;
  border-radius: var(--st-radius-md);
  border: 1px solid var(--st-border);
  background: var(--st-card);
}
.ka-an-card-label { font-size: 11px; color: var(--st-text-3); }
.ka-an-card strong { font-size: 20px; font-weight: 640; font-variant-numeric: tabular-nums; }
.ka-an-card small { font-size: 10.5px; color: var(--st-text-3); }

.ka-an-section { margin-bottom: 18px; }
.ka-an-section h4 { margin: 0 0 8px; font-size: 12px; color: var(--st-text-3); font-weight: 560; }

.ka-an-chart {
  display: flex;
  align-items: flex-end;
  gap: 4px;
  height: 130px;
  padding: 8px 6px;
  border-radius: var(--st-radius-md);
  border: 1px solid var(--st-border);
  background: var(--st-inset);
  overflow-x: auto;
}

.ka-an-bar-wrap { display: flex; flex-direction: column; align-items: center; gap: 4px; flex: 1; min-width: 16px; height: 100%; }
.ka-an-bar { flex: 1; width: 100%; max-width: 26px; display: flex; flex-direction: column-reverse; gap: 1px; }
.ka-an-bar-label { font-size: 9px; color: var(--st-text-3); white-space: nowrap; }

.ka-an-bar-ok { background: var(--st-ok); border-radius: 2px; }
.ka-an-bar-fail { background: var(--st-danger); border-radius: 2px; }
.ka-an-bar-interrupt { background: var(--st-warn); border-radius: 2px; }
.ka-an-bar-cancel { background: var(--st-text-3); border-radius: 2px; }

.ka-an-legend { display: flex; gap: 12px; margin-top: 6px; font-size: 10.5px; color: var(--st-text-3); }
.ka-an-legend .ok { color: var(--st-ok); }
.ka-an-legend .fail { color: var(--st-danger); }
.ka-an-legend .interrupt { color: var(--st-warn); }
.ka-an-legend .cancel { color: var(--st-text-3); }

.ka-an-table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
.ka-an-table th {
  text-align: left;
  padding: 5px 8px;
  font-weight: 560;
  color: var(--st-text-3);
  border-bottom: 1px solid var(--st-border);
  white-space: nowrap;
}
.ka-an-table td { padding: 5px 8px; border-bottom: 1px solid var(--st-border); font-variant-numeric: tabular-nums; }
.ka-an-model { max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ka-an-table .ok { color: var(--st-ok); }
.ka-an-table .fail { color: var(--st-danger); }
.ka-an-table .interrupt { color: var(--st-warn); }
.ka-an-table .cancel { color: var(--st-text-3); }
.ka-an-empty { text-align: center; color: var(--st-text-3); padding: 18px 0; }

.ka-an-note { margin: 0 0 8px; font-size: 11.5px; color: var(--st-text-2); }
.ka-an-note.warn { color: var(--st-warn); }

.ka-an-notes { margin: 0; padding-left: 18px; font-size: 11px; color: var(--st-text-3); line-height: 1.7; }

.ka-an-fade-enter-active, .ka-an-fade-leave-active { transition: opacity 0.18s var(--st-ease-out); }
.ka-an-fade-enter-from, .ka-an-fade-leave-to { opacity: 0; }

.spin { animation: ka-an-spin 1s linear infinite; }
@keyframes ka-an-spin { to { transform: rotate(360deg); } }

@media (max-width: 900px) {
  .ka-an-mask { padding: 0; align-items: flex-end; }
  .ka-an-panel { height: 92vh; border-radius: var(--st-radius-lg) var(--st-radius-lg) 0 0; }
  .ka-an-basis { margin-left: 0; }
}
</style>
