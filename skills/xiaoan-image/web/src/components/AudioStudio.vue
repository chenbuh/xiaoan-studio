<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'

type TtsModelId = 'seed-tts-3.0' | 'seed-audio-1.5'
type AudioScenario = 'text-reading' | 'omni-dubbing'

interface VoiceEntry {
  name: string
  voice_id: string
  duplicate?: boolean
}

interface AudioJob {
  id: string
  task_id: string
  model: TtsModelId | string
  scenario: string
  voice_id: string
  voice_name: string
  prompt: string
  char_count: number
  estimated_units: number | null
  status: 'pending' | 'processing' | 'completed' | 'failed' | string
  error: string
  duration: number | null
  usage: Record<string, any>
  mime: string
  file_size: number
  created_at: string
  updated_at: string
  expires_at?: string
  audio_url: string
  download_url: string
}

const props = defineProps<{
  api: (url: string, options?: RequestInit) => Promise<any>
  formatRetention?: (expiresIso?: string) => string
}>()

const emit = defineEmits<{
  (e: 'notify', kind: 'success' | 'error' | 'info', msg: string): void
}>()

const model = ref<TtsModelId>('seed-tts-3.0')
const scenario = ref<AudioScenario>('text-reading')
const voiceId = ref<string>('7382879228393427493') // 开朗学长 (default)
const voiceQuery = ref('')
const showAllVoicesFor15 = ref(false)
const prompt = ref('')

const imageUrlInput = ref('')
const audioUrlsInput = ref('')
const videoUrlInput = ref('')

const tts30Voices = ref<VoiceEntry[]>([])
const audio15Voices = ref<VoiceEntry[]>([])
const loadingCatalog = ref(false)

const jobs = ref<AudioJob[]>([])
const loadingJobs = ref(false)
const submitting = ref(false)
const activeJobId = ref('')
const deletingId = ref('')
let pollTimer: ReturnType<typeof setInterval> | null = null

const isTts30 = computed(() => model.value === 'seed-tts-3.0')
const isOmniDubbing = computed(() => model.value === 'seed-audio-1.5' && scenario.value === 'omni-dubbing')
const isVoiceRequired = computed(() => !isOmniDubbing.value)

const maxPromptChars = computed(() => {
  if (isTts30.value) return 10000
  return isOmniDubbing.value ? 10000 : 300
})

// Exact Unicode code-point count (supplementary plane emoji = 1).
const charCount = computed(() => Array.from(prompt.value).length)
const isOverLimit = computed(() => charCount.value > maxPromptChars.value)
const estimatedTts30Units = computed(() => (charCount.value > 0 ? Math.ceil(charCount.value / 1000) : 0))

const availableVoices = computed<VoiceEntry[]>(() => {
  const source =
    isTts30.value || showAllVoicesFor15.value ? tts30Voices.value : audio15Voices.value
  const q = voiceQuery.value.trim().toLowerCase()
  if (!q) return source
  return source.filter(
    (v) => v.name.toLowerCase().includes(q) || v.voice_id.toLowerCase().includes(q),
  )
})

const selectedVoice = computed<VoiceEntry | undefined>(() =>
  tts30Voices.value.find((v) => v.voice_id === voiceId.value)
  || audio15Voices.value.find((v) => v.voice_id === voiceId.value),
)

const activeJob = computed<AudioJob | null>(() => {
  if (activeJobId.value) {
    const found = jobs.value.find((j) => j.id === activeJobId.value)
    if (found) return found
  }
  return jobs.value[0] || null
})

const hasPendingJobs = computed(() =>
  jobs.value.some((j) => j.status === 'pending' || j.status === 'processing'),
)

watch(model, (next) => {
  if (next === 'seed-tts-3.0' && !voiceId.value && tts30Voices.value.length) {
    voiceId.value = tts30Voices.value[0].voice_id
  }
  if (next === 'seed-audio-1.5' && scenario.value === 'text-reading' && !voiceId.value && audio15Voices.value.length) {
    voiceId.value = audio15Voices.value[0].voice_id
  }
})

watch(scenario, (next) => {
  if (model.value === 'seed-audio-1.5' && next === 'text-reading' && !voiceId.value && audio15Voices.value.length) {
    voiceId.value = audio15Voices.value[0].voice_id
  }
})

function splitUrls(raw: string): string[] {
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}

function voiceSuffix(vid: string): string {
  return vid.length > 6 ? vid.slice(-6) : vid
}

function formatDuration(sec: number | null | undefined): string {
  if (sec == null || Number.isNaN(sec)) return '—'
  if (sec < 60) return `${sec.toFixed(1)}s`
  const m = Math.floor(sec / 60)
  const s = Math.round(sec % 60)
  return `${m}m${s}s`
}

function formatSize(bytes: number): string {
  if (!bytes) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function statusLabel(status: string): string {
  if (status === 'pending') return '排队中'
  if (status === 'processing') return '合成中'
  if (status === 'completed') return '已完成'
  if (status === 'failed') return '失败'
  return status
}

async function loadCatalog() {
  loadingCatalog.value = true
  try {
    const res = await props.api('/api/tts/voices')
    tts30Voices.value = Array.isArray(res?.tts_30_voices) ? res.tts_30_voices : []
    audio15Voices.value = Array.isArray(res?.audio_15_voices) ? res.audio_15_voices : []
    if (!voiceId.value && tts30Voices.value.length) {
      voiceId.value = tts30Voices.value[0].voice_id
    }
  } catch (err: any) {
    emit('notify', 'error', err?.message || '音色列表加载失败')
  } finally {
    loadingCatalog.value = false
  }
}

async function loadJobs(silent = false) {
  if (!silent) loadingJobs.value = true
  try {
    const res = await props.api('/api/tts/jobs')
    jobs.value = Array.isArray(res?.items) ? res.items : []
    if (!activeJobId.value && jobs.value.length) {
      activeJobId.value = jobs.value[0].id
    }
  } catch (err: any) {
    if (!silent) emit('notify', 'error', err?.message || '语音记录加载失败')
  } finally {
    if (!silent) loadingJobs.value = false
  }
}

function ensurePolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    if (hasPendingJobs.value) {
      void loadJobs(true)
    } else if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }, 2500)
}

watch(hasPendingJobs, (active) => {
  if (active) ensurePolling()
})

async function submitGenerate() {
  if (submitting.value) return
  if (!prompt.value.trim()) {
    emit('notify', 'error', '请输入要合成或配音的文本内容')
    return
  }
  if (isOverLimit.value) {
    emit('notify', 'error', `当前模式最多支持 ${maxPromptChars.value} 个字符`)
    return
  }
  if (isVoiceRequired.value && !voiceId.value.trim()) {
    emit('notify', 'error', '请选择一个音色')
    return
  }

  const body: Record<string, any> = {
    model: model.value,
    prompt: prompt.value,
  }
  if (isTts30.value) {
    // Strictly omit scenario / callback_url / image_urls / audio_urls / video_urls
    body.voice_id = String(voiceId.value).trim()
  } else {
    body.scenario = scenario.value
    if (voiceId.value.trim()) body.voice_id = String(voiceId.value).trim()
    if (isOmniDubbing.value) {
      const imgs = splitUrls(imageUrlInput.value)
      const auds = splitUrls(audioUrlsInput.value)
      const vids = splitUrls(videoUrlInput.value)
      if (imgs.length > 1) {
        emit('notify', 'error', '参考图片最多支持 1 个链接')
        return
      }
      if (auds.length > 6) {
        emit('notify', 'error', '参考音频最多支持 6 个链接')
        return
      }
      if (vids.length > 1) {
        emit('notify', 'error', '参考视频最多支持 1 个链接')
        return
      }
      if (imgs.length) body.image_urls = imgs
      if (auds.length) body.audio_urls = auds
      if (vids.length) body.video_urls = vids
    }
  }

  submitting.value = true
  try {
    const job: AudioJob = await props.api('/api/tts/generate', {
      method: 'POST',
      body: JSON.stringify(body),
    })
    jobs.value.unshift(job)
    activeJobId.value = job.id
    ensurePolling()
    emit('notify', 'success', '语音任务已提交，正在后台合成…')
  } catch (err: any) {
    emit('notify', 'error', err?.message || '语音任务提交失败')
  } finally {
    submitting.value = false
  }
}

async function copyAudioLink(job: AudioJob) {
  if (!job.audio_url) return
  try {
    const fullUrl = new URL(job.audio_url, window.location.origin).toString()
    await navigator.clipboard.writeText(fullUrl)
    emit('notify', 'success', '音频链接已复制')
  } catch {
    emit('notify', 'error', '复制失败，请手动复制')
  }
}

async function deleteJob(job: AudioJob) {
  if (deletingId.value) return
  deletingId.value = job.id
  try {
    await props.api('/api/tts/jobs/delete', {
      method: 'POST',
      body: JSON.stringify({ id: job.id }),
    })
    jobs.value = jobs.value.filter((item) => item.id !== job.id)
    if (activeJobId.value === job.id) {
      activeJobId.value = jobs.value[0]?.id || ''
    }
    emit('notify', 'success', '已删除该条语音记录')
  } catch (err: any) {
    emit('notify', 'error', err?.message || '删除失败')
  } finally {
    deletingId.value = ''
  }
}

function reuseJob(job: AudioJob) {
  if (job.model === 'seed-tts-3.0' || job.model === 'seed-audio-1.5') {
    model.value = job.model
  }
  if (job.scenario === 'text-reading' || job.scenario === 'omni-dubbing') {
    scenario.value = job.scenario
  }
  if (job.voice_id) voiceId.value = job.voice_id
  prompt.value = job.prompt
  emit('notify', 'info', '已回填该条语音参数')
}

onMounted(() => {
  void loadCatalog()
  void loadJobs()
})

onUnmounted(() => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<template>
  <section class="xa-audio-studio">
    <!-- Left control panel -->
    <aside class="xa-audio-controls">
      <div class="xa-audio-section">
        <label class="xa-audio-label">语音模型</label>
        <div class="xa-seg-row">
          <button
            type="button"
            class="xa-seg-btn"
            :class="{ active: model === 'seed-tts-3.0' }"
            @click="model = 'seed-tts-3.0'"
          >
            seed-tts-3.0
          </button>
          <button
            type="button"
            class="xa-seg-btn"
            :class="{ active: model === 'seed-audio-1.5' }"
            @click="model = 'seed-audio-1.5'"
          >
            seed-audio-1.5
          </button>
        </div>
        <p class="xa-audio-hint">
          {{ isTts30 ? '高质量文本朗读，50 款音色，按千字符阶梯计费' : '支持短文本朗读与全能音视频配音，按输出秒数计费' }}
        </p>
      </div>

      <div v-if="!isTts30" class="xa-audio-section">
        <label class="xa-audio-label">创作场景 (scenario)</label>
        <div class="xa-seg-row">
          <button
            type="button"
            class="xa-seg-btn"
            :class="{ active: scenario === 'text-reading' }"
            @click="scenario = 'text-reading'"
          >
            文本朗读
          </button>
          <button
            type="button"
            class="xa-seg-btn"
            :class="{ active: scenario === 'omni-dubbing' }"
            @click="scenario = 'omni-dubbing'"
          >
            全能配音
          </button>
        </div>
      </div>

      <div class="xa-audio-section">
        <div class="xa-label-row">
          <label class="xa-audio-label">
            {{ isTts30 ? '合成文本' : (isOmniDubbing ? '配音指令与台词' : '朗读文本') }}
          </label>
          <span class="xa-counter" :class="{ over: isOverLimit }">
            {{ charCount }} / {{ maxPromptChars }}
            <template v-if="isTts30 && charCount > 0">
              · 预计 {{ estimatedTts30Units }} 档
            </template>
          </span>
        </div>
        <textarea
          v-model="prompt"
          class="ka-textarea xa-audio-textarea"
          :placeholder="isOmniDubbing
            ? '描述配音场景、角色情绪、节奏与具体台词…'
            : '输入需要合成为语音的中文或英文文本…'"
          rows="5"
        />
      </div>

      <div class="xa-audio-section">
        <div class="xa-label-row">
          <label class="xa-audio-label">
            音色选择
            <span v-if="!isVoiceRequired" class="xa-opt-tag">可选</span>
          </label>
          <div class="xa-voice-actions">
            <button
              v-if="!isTts30"
              type="button"
              class="xa-link-btn"
              @click="showAllVoicesFor15 = !showAllVoicesFor15"
            >
              {{ showAllVoicesFor15 ? '仅看常用 6 款' : '展开全部 50 款' }}
            </button>
            <button
              v-if="!isVoiceRequired && voiceId"
              type="button"
              class="xa-link-btn"
              @click="voiceId = ''"
            >
              清空
            </button>
          </div>
        </div>

        <input
          v-model="voiceQuery"
          type="text"
          class="ka-input xa-voice-search"
          placeholder="搜索音色名称或 voice_id…"
        />

        <div v-if="loadingCatalog" class="xa-muted-box">
          <Icon icon="lucide:loader-circle" class="spin" width="14" height="14" /> 正在加载音色…
        </div>
        <div v-else class="xa-voice-grid">
          <button
            v-for="v in availableVoices"
            :key="v.voice_id"
            type="button"
            class="xa-voice-chip"
            :class="{ active: voiceId === v.voice_id }"
            :title="`${v.name} (${v.voice_id})`"
            @click="voiceId = v.voice_id"
          >
            <span class="xa-voice-name">{{ v.name }}</span>
            <span v-if="v.duplicate" class="xa-voice-dup">{{ voiceSuffix(v.voice_id) }}</span>
          </button>
        </div>

        <div v-if="selectedVoice" class="xa-selected-voice">
          当前：<strong>{{ selectedVoice.name }}</strong>
          <code>{{ selectedVoice.voice_id }}</code>
        </div>
      </div>

      <div v-if="isOmniDubbing" class="xa-audio-section xa-media-box">
        <div class="xa-audio-label">参考媒体公网链接（仅全能配音支持）</div>
        <label class="xa-sub-label">参考图片 image_urls（最多 1 个）</label>
        <input
          v-model="imageUrlInput"
          type="text"
          class="ka-input"
          placeholder="https://example.com/ref.png"
        />
        <label class="xa-sub-label">参考音频 audio_urls（最多 6 个，每行一个）</label>
        <textarea
          v-model="audioUrlsInput"
          class="ka-textarea"
          rows="2"
          placeholder="https://example.com/voice-a.mp3"
        />
        <label class="xa-sub-label">参考视频 video_urls（最多 1 个）</label>
        <input
          v-model="videoUrlInput"
          type="text"
          class="ka-input"
          placeholder="https://example.com/clip.mp4"
        />
      </div>

      <button
        type="button"
        class="ka-btn ka-btn-primary xa-submit-btn"
        :disabled="submitting || isOverLimit || !prompt.trim() || (isVoiceRequired && !voiceId)"
        @click="submitGenerate"
      >
        <Icon v-if="submitting" icon="lucide:loader-circle" class="spin" width="16" height="16" />
        <Icon v-else icon="lucide:mic" width="16" height="16" />
        {{ submitting ? '正在提交…' : '立即合成语音' }}
      </button>
    </aside>

    <!-- Right stage panel -->
    <main class="xa-audio-stage">
      <div class="xa-stage-header">
        <div class="xa-stage-title">
          <Icon icon="lucide:audio-lines" width="18" height="18" />
          <span>语音舞台</span>
        </div>
        <button type="button" class="ka-btn" :disabled="loadingJobs" @click="loadJobs()">
          <Icon icon="lucide:refresh-cw" :class="{ spin: loadingJobs }" width="14" height="14" />
          刷新
        </button>
      </div>

      <div v-if="activeJob" class="xa-player-card">
        <div class="xa-player-head">
          <div class="xa-badges">
            <span class="xa-badge">{{ activeJob.model }}</span>
            <span v-if="activeJob.scenario" class="xa-badge subtle">{{ activeJob.scenario }}</span>
            <span v-if="activeJob.voice_name || activeJob.voice_id" class="xa-badge subtle">
              {{ activeJob.voice_name || activeJob.voice_id }}
            </span>
            <span class="xa-status" :class="activeJob.status">{{ statusLabel(activeJob.status) }}</span>
            <span
              v-if="activeJob.expires_at && props.formatRetention"
              class="xa-badge subtle"
            >
              {{ props.formatRetention(activeJob.expires_at) }}
            </span>
          </div>
          <div class="xa-card-actions">
            <button type="button" class="ka-btn" @click="reuseJob(activeJob)">
              <Icon icon="lucide:rotate-ccw" width="14" height="14" /> 复用
            </button>
            <button
              v-if="activeJob.audio_url"
              type="button"
              class="ka-btn"
              @click="copyAudioLink(activeJob)"
            >
              <Icon icon="lucide:copy" width="14" height="14" /> 复制链接
            </button>
            <a
              v-if="activeJob.download_url"
              class="ka-btn ka-btn-primary"
              :href="activeJob.download_url"
              download
            >
              <Icon icon="lucide:download" width="14" height="14" /> 下载
            </a>
          </div>
        </div>

        <p class="xa-player-prompt">{{ activeJob.prompt }}</p>

        <div v-if="activeJob.status === 'pending' || activeJob.status === 'processing'" class="xa-pending-box">
          <Icon icon="lucide:loader-circle" class="spin" width="18" height="18" />
          <span>任务正在后台合成中（每 3 秒自动刷新进度）…</span>
        </div>
        <div v-else-if="activeJob.status === 'failed'" class="xa-error-box">
          <Icon icon="lucide:alert-circle" width="16" height="16" />
          <span>{{ activeJob.error || '合成失败' }}</span>
        </div>
        <div v-else-if="activeJob.audio_url" class="xa-audio-wrap">
          <audio :key="activeJob.id" :src="activeJob.audio_url" controls preload="metadata" class="xa-native-audio" />
        </div>

        <div class="xa-meta-row">
          <span>字符数：{{ activeJob.char_count }}</span>
          <span v-if="activeJob.duration != null">时长：{{ formatDuration(activeJob.duration) }}</span>
          <span v-if="activeJob.file_size">大小：{{ formatSize(activeJob.file_size) }}</span>
          <span v-if="activeJob.usage?.billable_thousand_characters != null">
            计费档位：{{ activeJob.usage.billable_thousand_characters }} 千字
          </span>
          <span v-else-if="activeJob.estimated_units != null">
            预计档位：{{ activeJob.estimated_units }} 千字
          </span>
          <span v-if="activeJob.usage?.billing_seconds != null">
            计费时长：{{ activeJob.usage.billing_seconds }}s
          </span>
        </div>
      </div>

      <div v-else class="xa-empty-stage">
        <Icon icon="lucide:mic" width="32" height="32" />
        <p>在左侧输入文本并选择音色，点击「立即合成语音」开始创作</p>
      </div>

      <div class="xa-history-section">
        <div class="xa-history-title">历史记录（{{ jobs.length }}）</div>
        <div v-if="!jobs.length && !loadingJobs" class="xa-muted-box">暂无语音记录</div>
        <div v-else class="xa-history-list">
          <div
            v-for="item in jobs"
            :key="item.id"
            class="xa-history-item"
            :class="{ active: activeJob?.id === item.id }"
            @click="activeJobId = item.id"
          >
            <div class="xa-history-main">
              <div class="xa-history-top">
                <span class="xa-badge">{{ item.model }}</span>
                <span class="xa-voice-tag">{{ item.voice_name || item.voice_id || '自动音色' }}</span>
                <span class="xa-status" :class="item.status">{{ statusLabel(item.status) }}</span>
                <span v-if="item.duration != null" class="xa-hist-dur">{{ formatDuration(item.duration) }}</span>
              </div>
              <div class="xa-history-text">{{ item.prompt }}</div>
            </div>
            <div class="xa-history-ops" @click.stop>
              <a v-if="item.download_url" class="xa-icon-btn" :href="item.download_url" download title="下载">
                <Icon icon="lucide:download" width="14" height="14" />
              </a>
              <button
                type="button"
                class="xa-icon-btn danger"
                :disabled="deletingId === item.id"
                title="删除"
                @click="deleteJob(item)"
              >
                <Icon icon="lucide:trash-2" width="14" height="14" />
              </button>
            </div>
          </div>
        </div>
      </div>
    </main>
  </section>
</template>

<style scoped>
.xa-audio-studio {
  display: grid;
  grid-template-columns: 360px minmax(0, 1fr);
  gap: 16px;
  height: 100%;
  min-height: 0;
  padding: 16px;
  box-sizing: border-box;
  overflow: hidden;
}

.xa-audio-controls,
.xa-audio-stage {
  background: var(--st-panel, rgba(24, 24, 28, 0.92));
  border: 1px solid var(--st-border, rgba(255, 255, 255, 0.08));
  border-radius: 14px;
  padding: 16px;
  overflow-y: auto;
  min-height: 0;
}

.xa-audio-controls {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.xa-audio-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.xa-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.xa-audio-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--st-text, #f3f4f6);
}

.xa-sub-label {
  font-size: 11.5px;
  color: var(--st-text-2, #a1a1aa);
}

.xa-opt-tag {
  font-size: 11px;
  font-weight: 400;
  color: var(--st-text-3, #71717a);
  margin-left: 4px;
}

.xa-counter {
  font-size: 11.5px;
  color: var(--st-text-3, #71717a);
}

.xa-counter.over {
  color: #f87171;
  font-weight: 600;
}

.xa-audio-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--st-text-3, #8b8b96);
  line-height: 1.4;
}

.xa-seg-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  background: var(--st-bg, rgba(0, 0, 0, 0.25));
  border: 1px solid var(--st-border, rgba(255, 255, 255, 0.08));
  border-radius: 10px;
  padding: 4px;
}

.xa-seg-btn {
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--st-text-2, #a1a1aa);
  font-size: 12.5px;
  font-weight: 500;
  padding: 7px 10px;
  border-radius: 7px;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.xa-seg-btn.active {
  background: var(--st-surface, rgba(255, 255, 255, 0.12));
  color: var(--st-text, #fff);
  font-weight: 600;
}

.xa-audio-textarea {
  resize: vertical;
  min-height: 108px;
}

.xa-voice-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.xa-link-btn {
  border: 0;
  background: transparent;
  color: #60a5fa;
  font-size: 11.5px;
  cursor: pointer;
  padding: 0;
}

.xa-voice-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 196px;
  overflow-y: auto;
  padding-right: 2px;
}

.xa-voice-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 9px;
  border-radius: 8px;
  border: 1px solid var(--st-border, rgba(255, 255, 255, 0.1));
  background: transparent;
  color: var(--st-text-2, #d4d4d8);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.xa-voice-chip:hover {
  border-color: rgba(96, 165, 250, 0.5);
  color: var(--st-text, #fff);
}

.xa-voice-chip.active {
  background: rgba(59, 130, 246, 0.22);
  border-color: rgba(96, 165, 250, 0.8);
  color: var(--st-text, #fff);
  font-weight: 600;
}

.xa-voice-dup {
  font-size: 10px;
  opacity: 0.7;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.xa-selected-voice {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--st-text-2, #a1a1aa);
}

.xa-selected-voice code {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.06);
}

.xa-media-box {
  padding: 10px;
  border-radius: 10px;
  border: 1px dashed var(--st-border, rgba(255, 255, 255, 0.14));
  background: rgba(255, 255, 255, 0.02);
}

.xa-submit-btn {
  margin-top: auto;
  width: 100%;
  justify-content: center;
  gap: 6px;
  padding: 10px 14px;
  font-weight: 600;
}

.xa-audio-stage {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.xa-stage-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.xa-stage-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
}

.xa-player-card {
  border: 1px solid var(--st-border, rgba(255, 255, 255, 0.1));
  border-radius: 12px;
  padding: 16px;
  background: var(--st-bg, rgba(0, 0, 0, 0.2));
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.xa-player-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.xa-badges,
.xa-card-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.xa-badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(59, 130, 246, 0.18);
  color: #93c5fd;
}

.xa-badge.subtle {
  background: rgba(255, 255, 255, 0.08);
  color: var(--st-text-2, #d4d4d8);
}

.xa-status {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
}

.xa-status.pending,
.xa-status.processing {
  background: rgba(245, 158, 11, 0.18);
  color: #fbbf24;
}

.xa-status.completed {
  background: rgba(34, 197, 94, 0.18);
  color: #4ade80;
}

.xa-status.failed {
  background: rgba(239, 68, 68, 0.18);
  color: #f87171;
}

.xa-player-prompt {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.55;
  color: var(--st-text, #f4f4f5);
  white-space: pre-wrap;
  max-height: 140px;
  overflow-y: auto;
}

.xa-pending-box,
.xa-error-box {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  padding: 10px 12px;
  border-radius: 8px;
}

.xa-pending-box {
  background: rgba(245, 158, 11, 0.12);
  color: #fbbf24;
}

.xa-error-box {
  background: rgba(239, 68, 68, 0.12);
  color: #f87171;
}

.xa-native-audio {
  width: 100%;
}

.xa-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 12px;
  color: var(--st-text-3, #a1a1aa);
}

.xa-empty-stage {
  border: 1px dashed var(--st-border, rgba(255, 255, 255, 0.14));
  border-radius: 12px;
  padding: 40px 20px;
  text-align: center;
  color: var(--st-text-3, #8b8b96);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.xa-history-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}

.xa-history-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--st-text-2, #d4d4d8);
}

.xa-history-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.xa-history-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--st-border, rgba(255, 255, 255, 0.08));
  background: rgba(255, 255, 255, 0.02);
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.xa-history-item:hover {
  border-color: rgba(96, 165, 250, 0.45);
}

.xa-history-item.active {
  border-color: rgba(96, 165, 250, 0.8);
  background: rgba(59, 130, 246, 0.08);
}

.xa-history-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.xa-history-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.xa-voice-tag,
.xa-hist-dur {
  font-size: 11.5px;
  color: var(--st-text-2, #a1a1aa);
}

.xa-history-text {
  font-size: 12.5px;
  color: var(--st-text, #e4e4e7);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.xa-history-ops {
  display: flex;
  align-items: center;
  gap: 6px;
}

.xa-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 7px;
  border: 1px solid var(--st-border, rgba(255, 255, 255, 0.1));
  background: transparent;
  color: var(--st-text-2, #d4d4d8);
  cursor: pointer;
  text-decoration: none;
}

.xa-icon-btn.danger:hover {
  color: #f87171;
  border-color: rgba(248, 113, 113, 0.5);
}

.xa-muted-box {
  font-size: 12px;
  color: var(--st-text-3, #8b8b96);
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 0;
}

@media (max-width: 900px) {
  .xa-audio-studio {
    grid-template-columns: 1fr;
    height: auto;
    overflow: visible;
  }
}
</style>
