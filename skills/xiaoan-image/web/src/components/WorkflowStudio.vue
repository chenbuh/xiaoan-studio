<template>
  <section class="ka-flow-page">
    <!-- 左：流程列表 -->
    <aside class="ka-flow-side">
      <div class="ka-flow-side-head">
        <strong>创作流程</strong>
        <button type="button" class="ka-flow-mini-btn" title="新建流程" @click="createWorkflow">
          <Icon icon="lucide:plus" width="14" height="14" />
        </button>
      </div>
      <div class="ka-flow-side-list">
        <button
          v-for="item in snapshot.items"
          :key="item.id"
          type="button"
          class="ka-flow-side-item"
          :class="{ active: item.id === currentId }"
          @click="openWorkflow(item.id)"
        >
          <span class="ka-flow-side-title">{{ item.title }}</span>
          <span class="ka-flow-side-meta">
            <span class="ka-flow-state" :class="item.state">{{ item.state_label }}</span>
            <span>{{ item.completed_steps }}/{{ item.step_count }}</span>
          </span>
        </button>
        <p v-if="!snapshot.items.length" class="ka-flow-side-empty">还没有流程，点右上角 + 新建</p>
      </div>

      <div v-if="snapshot.templates.length" class="ka-flow-side-templates">
        <div class="ka-flow-side-sub">已存模板</div>
        <div class="ka-flow-tpl-list">
          <div v-for="tpl in snapshot.templates" :key="tpl.id" class="ka-flow-tpl">
            <button type="button" class="ka-flow-tpl-use" @click="createFromTemplate(tpl.id)">
              {{ tpl.title }}
            </button>
            <button type="button" class="ka-flow-tpl-del" title="删除模板" @click="deleteTemplate(tpl.id)">
              <Icon icon="lucide:x" width="12" height="12" />
            </button>
          </div>
        </div>
      </div>
    </aside>

    <!-- 右：步骤工作区 -->
    <div class="ka-flow-main">
      <div v-if="errorMessage" class="ka-flow-banner danger">{{ errorMessage }}</div>

      <div v-if="!detail" class="ka-flow-placeholder">
        <Icon icon="lucide:route" width="30" height="30" />
        <p>选择左侧流程，或新建一条「提示词 → 生图 → 挑选 → 转视频 → 归档」的创作链</p>
        <button type="button" class="ka-btn" @click="createWorkflow">新建流程</button>
      </div>

      <template v-else>
        <header class="ka-flow-head">
          <div class="ka-flow-head-main">
            <input
              class="ka-flow-title-input"
              :value="titleDraft"
              maxlength="60"
              @change="onTitleChange"
            />
            <span class="ka-flow-state" :class="detail.state">{{ detail.state_label }}</span>
          </div>
          <div class="ka-flow-head-actions">
            <button type="button" class="ka-flow-mini-btn wide" :disabled="busy" @click="duplicateWorkflow">
              <Icon icon="lucide:copy" width="13" height="13" /> 复制流程
            </button>
            <button type="button" class="ka-flow-mini-btn wide" :disabled="busy" @click="saveAsTemplate">
              <Icon icon="lucide:bookmark-plus" width="13" height="13" /> 存为模板
            </button>
            <button type="button" class="ka-flow-mini-btn wide danger" :disabled="busy" @click="deleteWorkflow">
              <Icon icon="lucide:trash-2" width="13" height="13" /> 删除
            </button>
          </div>
        </header>

        <ol class="ka-flow-rail">
          <li
            v-for="(step, index) in detail.steps"
            :key="step.id"
            class="ka-flow-rail-item"
            :class="[step.status, { active: step.id === activeStepId, locked: step.locked }]"
            @click="activeStepId = step.id"
          >
            <span class="ka-flow-rail-index">
              <Icon v-if="step.status === 'completed'" icon="lucide:check" width="12" height="12" />
              <Icon v-else-if="step.status === 'running' || step.status === 'queued'" icon="lucide:loader-circle" class="spin" width="12" height="12" />
              <Icon v-else-if="step.status === 'failed'" icon="lucide:x" width="12" height="12" />
              <Icon v-else-if="step.status === 'skipped'" icon="lucide:minus" width="12" height="12" />
              <span v-else>{{ index + 1 }}</span>
            </span>
            <span class="ka-flow-rail-text">
              <span class="ka-flow-rail-title">{{ step.title }}</span>
              <span class="ka-flow-rail-status">{{ step.status_label }}<template v-if="step.optional"> · 可选</template></span>
            </span>
            <span v-if="index < detail.steps.length - 1" class="ka-flow-rail-line"></span>
          </li>
        </ol>

        <div class="ka-flow-panel">
          <div class="ka-flow-panel-head">
            <div>
              <strong>{{ activeStep.title }}</strong>
              <p>{{ activeStep.description }}</p>
            </div>
            <div class="ka-flow-panel-actions">
              <span v-if="activeStep.attempts > 1" class="ka-flow-tag">第 {{ activeStep.attempts }} 次</span>
              <button
                v-if="canSkip(activeStep)"
                type="button"
                class="ka-flow-mini-btn wide"
                :disabled="busy"
                @click="skipStep(activeStep.id)"
              >
                跳过此步
              </button>
              <button
                v-if="canRetry(activeStep)"
                type="button"
                class="ka-flow-mini-btn wide"
                :disabled="busy"
                @click="retryStep(activeStep.id)"
              >
                <Icon icon="lucide:rotate-ccw" width="12" height="12" /> 只重试此步
              </button>
            </div>
          </div>

          <div v-if="activeStep.error" class="ka-flow-banner danger">{{ activeStep.error }}</div>
          <div v-else-if="activeStep.locked" class="ka-flow-banner subtle">
            请先完成前置步骤
          </div>
          <div v-else-if="isStepActive(activeStep)" class="ka-flow-banner subtle">
            任务{{ activeStep.status_label }}，进度 {{ activeStep.progress }}%
            <button type="button" class="ka-flow-link" @click="emit('open-tasks')">在任务中心查看</button>
          </div>

          <!-- 提示词 -->
          <div v-if="activeStep.kind === 'prompt'" class="ka-flow-form">
            <label class="ka-flow-label">提示词</label>
            <textarea
              v-model="forms.prompt"
              class="ka-flow-textarea"
              rows="6"
              placeholder="描述你想要的画面、风格与镜头"
            ></textarea>
            <div class="ka-flow-row">
              <button type="button" class="ka-flow-mini-btn wide" @click="togglePromptPicker">
                <Icon icon="lucide:book-open" width="13" height="13" /> 从提示词模板选择
              </button>
              <button type="button" class="ka-btn" :disabled="busy || !forms.prompt.trim()" @click="runStep('prompt')">
                保存提示词
              </button>
            </div>

            <div v-if="promptPickerOpen" class="ka-flow-picker">
              <input v-model="promptKeyword" class="ka-flow-input" placeholder="搜索提示词" @keyup.enter="loadPromptOptions" />
              <div class="ka-flow-picker-list">
                <button
                  v-for="item in promptOptions"
                  :key="item.id"
                  type="button"
                  class="ka-flow-picker-item"
                  @click="applyPromptOption(item)"
                >
                  <span class="ka-flow-picker-title">{{ item.title }}</span>
                  <span class="ka-flow-picker-text">{{ (item.prompt || '').slice(0, 60) }}</span>
                </button>
                <p v-if="!promptOptions.length" class="ka-flow-picker-empty">没有匹配的提示词</p>
              </div>
            </div>
          </div>

          <!-- 生图 -->
          <div v-else-if="activeStep.kind === 'generate'" class="ka-flow-form">
            <div class="ka-flow-grid">
              <label class="ka-flow-field">
                <span>模型</span>
                <select v-model="forms.imageModel" class="ka-flow-input">
                  <option v-for="model in imageModelOptions" :key="model" :value="model">{{ model }}</option>
                </select>
              </label>
              <label class="ka-flow-field">
                <span>尺寸</span>
                <select v-model="forms.imageSize" class="ka-flow-input">
                  <option v-for="size in imageSizeOptions" :key="size" :value="size">{{ size }}</option>
                </select>
              </label>
              <label class="ka-flow-field">
                <span>数量</span>
                <input v-model.number="forms.count" type="number" min="1" max="16" class="ka-flow-input" />
              </label>
            </div>
            <label class="ka-flow-label">提示词（留空则沿用流程提示词）</label>
            <textarea v-model="forms.prompt" class="ka-flow-textarea" rows="4"></textarea>
            <div class="ka-flow-row end">
              <button type="button" class="ka-btn" :disabled="busy" @click="runStep('generate')">
                开始生成
              </button>
            </div>
            <div v-if="stepJobs('generate').length" class="ka-flow-jobs">
              <div v-for="job in stepJobs('generate')" :key="job.id" class="ka-flow-job">
                <span class="ka-flow-job-name">{{ job.name || job.model }}</span>
                <span class="ka-flow-tag" :class="job.status">{{ job.status_label || job.status }}</span>
                <span class="ka-flow-job-meta">{{ job.succeeded || 0 }}/{{ job.count || 1 }} 张</span>
              </div>
            </div>
          </div>

          <!-- 挑选 -->
          <div v-else-if="activeStep.kind === 'select'" class="ka-flow-form">
            <p class="ka-flow-hint">
              已选 {{ activeStep.asset_ids.length }} 件。点击作品切换选中状态，随后可转视频或直接归档。
            </p>
            <div v-if="!stepAssets.images.length && !stepAssets.videos.length" class="ka-flow-empty">
              还没有可挑选的作品，请先完成「生图」步骤
            </div>
            <div v-else class="ka-flow-gallery">
              <button
                v-for="asset in stepAssets.images"
                :key="asset.id"
                type="button"
                class="ka-flow-asset"
                :class="{ selected: activeStep.asset_ids.includes(asset.id) }"
                @click="toggleAsset(asset.id)"
              >
                <img :src="asset.url" alt="" loading="lazy" />
                <span class="ka-flow-asset-check">
                  <Icon v-if="activeStep.asset_ids.includes(asset.id)" icon="lucide:check" width="12" height="12" />
                </span>
              </button>
            </div>
            <div class="ka-flow-row end">
              <button
                type="button"
                class="ka-btn"
                :disabled="busy || !activeStep.asset_ids.length"
                @click="runStep('select')"
              >
                确认挑选
              </button>
            </div>
          </div>

          <!-- 转视频 -->
          <div v-else-if="activeStep.kind === 'video'" class="ka-flow-form">
            <div v-if="!activeStep.asset_ids.length" class="ka-flow-banner subtle">
              尚未挑选作品，将按纯文生视频生成。
            </div>
            <div class="ka-flow-grid">
              <label class="ka-flow-field">
                <span>模型</span>
                <select v-model="forms.videoModel" class="ka-flow-input">
                  <option v-for="model in videoModelOptions" :key="model" :value="model">{{ model }}</option>
                </select>
              </label>
              <label class="ka-flow-field">
                <span>分辨率</span>
                <select v-model="forms.videoResolution" class="ka-flow-input">
                  <option v-for="res in videoResolutions" :key="res" :value="res">{{ res }}</option>
                </select>
              </label>
              <label class="ka-flow-field">
                <span>时长（秒）</span>
                <input
                  v-model.number="forms.videoSeconds"
                  type="number"
                  :min="videoSecondsRange.min"
                  :max="videoSecondsRange.max"
                  class="ka-flow-input"
                />
              </label>
            </div>
            <label class="ka-flow-label">镜头与运镜提示词</label>
            <textarea v-model="forms.prompt" class="ka-flow-textarea" rows="4"></textarea>
            <div class="ka-flow-row end">
              <button type="button" class="ka-btn" :disabled="busy" @click="runStep('video')">
                开始生成视频
              </button>
            </div>
            <div v-if="stepJobs('video').length" class="ka-flow-jobs">
              <div v-for="job in stepJobs('video')" :key="job.id" class="ka-flow-job">
                <span class="ka-flow-job-name">{{ job.name || job.model }}</span>
                <span class="ka-flow-tag" :class="job.status">{{ job.status_label || job.status }}</span>
              </div>
            </div>
            <div v-if="stepAssets.videos.length" class="ka-flow-gallery video">
              <video
                v-for="asset in stepAssets.videos"
                :key="asset.id"
                :src="asset.url"
                controls
                playsinline
                preload="metadata"
              ></video>
            </div>
          </div>

          <!-- 归档 -->
          <div v-else-if="activeStep.kind === 'archive'" class="ka-flow-form">
            <div class="ka-flow-grid">
              <label class="ka-flow-field">
                <span>目标项目</span>
                <input v-model="forms.archiveProject" class="ka-flow-input" placeholder="default" />
              </label>
              <label class="ka-flow-field">
                <span>将归档</span>
                <input class="ka-flow-input" :value="`${activeStep.asset_ids.length} 件作品`" disabled />
              </label>
            </div>
            <p class="ka-flow-hint">
              归档会把「挑选」步骤选中的作品移动到目标项目，作品与来源任务的关联保持不变。
            </p>
            <div class="ka-flow-row end">
              <button
                type="button"
                class="ka-btn"
                :disabled="busy || !activeStep.asset_ids.length"
                @click="runStep('archive')"
              >
                归档到项目
              </button>
            </div>
            <p v-if="activeStep.note" class="ka-flow-hint ok">{{ activeStep.note }}</p>
          </div>
        </div>
      </template>
    </div>
  </section>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import {
  DEFAULT_IMAGE_MODEL,
  IMAGE_MODELS,
  imageSizeOptionsForModel,
  videoModelSpec,
} from '../imageModels'

type FlowStep = {
  id: string
  kind: string
  title: string
  description: string
  optional: boolean
  status: string
  status_label: string
  locked: boolean
  progress: number
  job_ids: string[]
  asset_ids: string[]
  input: Record<string, any>
  attempts: number
  error: string
  note: string
  job_count: number
  succeeded: number
  failed: number
}

type FlowItem = {
  id: string
  title: string
  state: string
  state_label: string
  created_at: string
  updated_at: string
  prompt: string
  completed_steps: number
  step_count: number
  next_step_id: string
}

type FlowDetail = FlowItem & {
  steps: FlowStep[]
  project_id: string
  cover_url?: string
}

const props = defineProps<{
  api: (path: string, options?: RequestInit) => Promise<any>
  notify?: (kind: 'success' | 'error' | 'info', message: string) => void
}>()

const emit = defineEmits<{
  (e: 'open-tasks'): void
}>()

const snapshot = ref<{ items: FlowItem[]; templates: Array<{ id: string; title: string }> }>({
  items: [],
  templates: [],
})
const detail = ref<FlowDetail | null>(null)
const currentId = ref('')
const activeStepId = ref('')
const busy = ref(false)
const errorMessage = ref('')
const titleDraft = ref('')
const promptPickerOpen = ref(false)
const promptKeyword = ref('')
const promptOptions = ref<Array<{ id: string; title: string; prompt: string }>>([])
const stepJobsMap = reactive<Record<string, any[]>>({})
const stepAssets = reactive<{ images: Array<{ id: string; url: string }>; videos: Array<{ id: string; url: string }> }>({
  images: [],
  videos: [],
})

const forms = reactive({
  prompt: '',
  imageModel: DEFAULT_IMAGE_MODEL as string,
  imageSize: '1024x1024',
  count: 1,
  videoModel: 'seedance2.5',
  videoResolution: '720p',
  videoSeconds: 5,
  archiveProject: 'default',
})

const IMAGE_MODEL_OPTIONS = [...IMAGE_MODELS]
const VIDEO_MODEL_OPTIONS = ['seedance2.5', 'seedance2.0', 'sdj-2.5', 'happywan', 'MiniMax-H3']

const imageModelOptions = computed(() => IMAGE_MODEL_OPTIONS)
const videoModelOptions = computed(() => VIDEO_MODEL_OPTIONS)
const imageSizeOptions = computed(() => {
  const options = imageSizeOptionsForModel(forms.imageModel)
  return options.length ? [...options] : ['1024x1024']
})
const videoSpec = computed(() => videoModelSpec(forms.videoModel))
const videoResolutions = computed(() => {
  const list = videoSpec.value?.resolutions || []
  return list.length ? [...list] : ['720p']
})
const videoSecondsRange = computed(() => ({
  min: Number(videoSpec.value?.min_seconds || 1),
  max: Number(videoSpec.value?.max_seconds || 45),
}))

const activeStep = computed<FlowStep>(() => {
  if (!detail.value) return emptyStep()
  return detail.value.steps.find((step) => step.id === activeStepId.value) || detail.value.steps[0] || emptyStep()
})

function emptyStep(): FlowStep {
  return {
    id: '', kind: '', title: '', description: '', optional: false, status: 'pending',
    status_label: '', locked: false, progress: 0, job_ids: [], asset_ids: [], input: {},
    attempts: 0, error: '', note: '', job_count: 0, succeeded: 0, failed: 0,
  }
}

function isStepActive(step: FlowStep) {
  return ['queued', 'running'].includes(step.status)
}

function canSkip(step: FlowStep) {
  return step.optional && !isStepActive(step) && step.status !== 'completed' && !step.locked
}

function canRetry(step: FlowStep) {
  return !isStepActive(step) && ['failed', 'interrupted', 'cancelled'].includes(step.status)
}

function stepJobs(stepId: string): any[] {
  return stepJobsMap[stepId] || []
}

// -- 数据加载 ---------------------------------------------------------------------
async function loadSnapshot(preserveId = '') {
  try {
    const data = await props.api('/api/workflows')
    snapshot.value = {
      items: Array.isArray(data?.items) ? data.items : [],
      templates: Array.isArray(data?.templates) ? data.templates : [],
    }
    const target = preserveId || currentId.value || snapshot.value.items[0]?.id || ''
    if (target && (!detail.value || detail.value.id !== target)) {
      await openWorkflow(target)
    } else if (!target) {
      detail.value = null
      currentId.value = ''
    }
  } catch (error: any) {
    errorMessage.value = String(error?.message || error || '流程列表加载失败')
  }
}

async function openWorkflow(workflowId: string) {
  if (!workflowId) return
  errorMessage.value = ''
  try {
    const data = await props.api(`/api/workflows/${encodeURIComponent(workflowId)}`)
    applyDetail(data)
  } catch (error: any) {
    errorMessage.value = String(error?.message || error || '流程加载失败')
  }
}

function applyDetail(data: any) {
  detail.value = data as FlowDetail
  currentId.value = String(data?.id || '')
  titleDraft.value = String(data?.title || '')
  const steps: FlowStep[] = Array.isArray(data?.steps) ? data.steps : []
  const preferred = String(data?.next_step_id || '')
  const exists = steps.some((step) => step.id === activeStepId.value)
  if (!exists || steps.find((step) => step.id === activeStepId.value)?.status === 'completed') {
    activeStepId.value = preferred || steps[0]?.id || ''
  }
  syncForms()
  void loadStepJobs(steps)
}

function syncForms() {
  const steps = detail.value?.steps || []
  const find = (id: string) => steps.find((step) => step.id === id)
  const promptStep = find('prompt')
  const generateStep = find('generate')
  const videoStep = find('video')
  const archiveStep = find('archive')
  forms.prompt = String(
    generateStep?.input?.prompt || videoStep?.input?.prompt || promptStep?.input?.prompt || detail.value?.prompt || '',
  )
  forms.imageModel = String(generateStep?.input?.model || DEFAULT_IMAGE_MODEL)
  forms.imageSize = String(generateStep?.input?.size || imageSizeOptionsForModel(forms.imageModel)[0] || '1024x1024')
  forms.count = Number(generateStep?.input?.count || 1)
  forms.videoModel = String(videoStep?.input?.model || 'seedance2.5')
  forms.videoResolution = String(videoStep?.input?.resolution || videoSpec.value?.resolutions?.[0] || '720p')
  forms.videoSeconds = Number(videoStep?.input?.seconds || videoSpec.value?.default_seconds || 5)
  forms.archiveProject = String(archiveStep?.input?.project_id || detail.value?.project_id || 'default')
  titleDraft.value = String(detail.value?.title || '')
}

async function loadStepJobs(steps: FlowStep[]) {
  for (const step of steps) {
    const ids = step.job_ids || []
    if (!ids.length) {
      stepJobsMap[step.id] = []
      continue
    }
    const fetched: any[] = []
    for (const jobId of ids.slice(-6)) {
      try {
        fetched.push(await props.api(`/api/jobs/${encodeURIComponent(jobId)}`))
      } catch {
        fetched.push({ id: jobId, status: 'interrupted', status_label: '已中断' })
      }
    }
    stepJobsMap[step.id] = fetched
  }
  rebuildStepAssets()
}

function rebuildStepAssets() {
  const images: Array<{ id: string; url: string }> = []
  const videos: Array<{ id: string; url: string }> = []
  for (const job of stepJobsMap.generate || []) {
    for (const image of job?.result?.images || []) {
      if (image?.id && image?.url) images.push({ id: String(image.id), url: String(image.url) })
    }
  }
  for (const job of stepJobsMap.video || []) {
    for (const video of job?.result?.videos || []) {
      if (video?.id && video?.url) videos.push({ id: String(video.id), url: String(video.url) })
    }
  }
  stepAssets.images = images
  stepAssets.videos = videos
}

// -- 操作 -------------------------------------------------------------------------
async function post(path: string, body: Record<string, unknown> = {}) {
  return props.api(path, {
    method: 'POST',
    body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json' },
  })
}

async function createWorkflow() {
  if (busy.value) return
  busy.value = true
  errorMessage.value = ''
  try {
    const created = await post('/api/workflows', { prompt: '' })
    applyDetail(created)
    await loadSnapshot(String(created.id))
    props.notify?.('success', '已新建创作流程')
  } catch (error: any) {
    errorMessage.value = String(error?.message || error || '新建失败')
  } finally {
    busy.value = false
  }
}

async function createFromTemplate(templateId: string) {
  if (busy.value) return
  busy.value = true
  try {
    const created = await post('/api/workflows', { template_id: templateId })
    applyDetail(created)
    await loadSnapshot(String(created.id))
    props.notify?.('success', '已从模板新建流程')
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '模板应用失败'))
  } finally {
    busy.value = false
  }
}

async function deleteTemplate(templateId: string) {
  try {
    await post('/api/workflows/templates/delete', { id: templateId })
    await loadSnapshot()
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '删除模板失败'))
  }
}

function onTitleChange(event: Event) {
  const target = event.target as HTMLInputElement | null
  if (target) void saveTitle(String(target.value || '').trim())
}

async function saveTitle(next: string) {
  if (!detail.value || next === detail.value.title) return
  try {
    const updated = await post(`/api/workflows/${encodeURIComponent(detail.value.id)}/update`, { title: next })
    applyDetail(updated)
    await loadSnapshot(detail.value.id)
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '重命名失败'))
  }
}

async function runStep(stepId: string) {
  if (!detail.value || busy.value) return
  busy.value = true
  errorMessage.value = ''
  try {
    const body: Record<string, unknown> = { prompt: forms.prompt }
    if (stepId === 'generate') {
      Object.assign(body, {
        model: forms.imageModel,
        size: forms.imageSize,
        count: forms.count,
      })
    }
    if (stepId === 'video') {
      Object.assign(body, {
        model: forms.videoModel,
        resolution: forms.videoResolution,
        seconds: forms.videoSeconds,
        reference_asset_ids: activeStep.value.asset_ids,
      })
    }
    if (stepId === 'archive') {
      body.project_id = forms.archiveProject
    }
    const result = await post(
      `/api/workflows/${encodeURIComponent(detail.value.id)}/steps/${stepId}/run`,
      body,
    )
    applyDetail(result)
    await loadSnapshot(detail.value.id)
    const created = result?.created_job
    props.notify?.('success', created?.id ? `已提交任务 ${String(created.id).slice(0, 8)}` : '步骤已更新')
  } catch (error: any) {
    errorMessage.value = String(error?.message || error || '步骤执行失败')
  } finally {
    busy.value = false
  }
}

async function retryStep(stepId: string) {
  if (!detail.value || busy.value) return
  busy.value = true
  try {
    const body: Record<string, unknown> = { prompt: forms.prompt }
    if (stepId === 'generate') {
      Object.assign(body, { model: forms.imageModel, size: forms.imageSize, count: forms.count })
    }
    if (stepId === 'video') {
      Object.assign(body, {
        model: forms.videoModel,
        resolution: forms.videoResolution,
        seconds: forms.videoSeconds,
        reference_asset_ids: activeStep.value.asset_ids,
      })
    }
    const result = await post(
      `/api/workflows/${encodeURIComponent(detail.value.id)}/steps/${stepId}/retry`,
      body,
    )
    applyDetail(result)
    await loadSnapshot(detail.value.id)
    props.notify?.('success', '已只重试该步骤')
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '重试失败'))
  } finally {
    busy.value = false
  }
}

async function skipStep(stepId: string) {
  if (!detail.value || busy.value) return
  busy.value = true
  try {
    const result = await post(
      `/api/workflows/${encodeURIComponent(detail.value.id)}/steps/${stepId}/skip`,
    )
    applyDetail(result)
    await loadSnapshot(detail.value.id)
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '跳过失败'))
  } finally {
    busy.value = false
  }
}

async function toggleAsset(assetId: string) {
  if (!detail.value) return
  const current = activeStep.value.asset_ids || []
  const next = current.includes(assetId)
    ? current.filter((id) => id !== assetId)
    : [...current, assetId]
  try {
    const updated = await post(`/api/workflows/${encodeURIComponent(detail.value.id)}/update`, {
      asset_ids: next,
    })
    applyDetail(updated)
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '挑选失败'))
  }
}

async function duplicateWorkflow() {
  if (!detail.value || busy.value) return
  busy.value = true
  try {
    const copy = await post(`/api/workflows/${encodeURIComponent(detail.value.id)}/duplicate`)
    applyDetail(copy)
    await loadSnapshot(String(copy.id))
    props.notify?.('success', '已复制流程（参数保留，任务与作品已清空）')
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '复制失败'))
  } finally {
    busy.value = false
  }
}

async function saveAsTemplate() {
  if (!detail.value || busy.value) return
  busy.value = true
  try {
    await post(`/api/workflows/${encodeURIComponent(detail.value.id)}/template`, {
      title: detail.value.title,
    })
    await loadSnapshot()
    props.notify?.('success', '已存为模板')
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '保存模板失败'))
  } finally {
    busy.value = false
  }
}

async function deleteWorkflow() {
  if (!detail.value || busy.value) return
  busy.value = true
  try {
    await post(`/api/workflows/${encodeURIComponent(detail.value.id)}/delete`)
    detail.value = null
    currentId.value = ''
    activeStepId.value = ''
    await loadSnapshot()
    props.notify?.('success', '流程已删除')
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '删除失败'))
  } finally {
    busy.value = false
  }
}

function togglePromptPicker() {
  promptPickerOpen.value = !promptPickerOpen.value
  if (promptPickerOpen.value) void loadPromptOptions()
}

async function loadPromptOptions() {
  try {
    const query = promptKeyword.value.trim()
    const data = await props.api(`/api/prompts?limit=12${query ? `&keyword=${encodeURIComponent(query)}` : ''}`)
    promptOptions.value = Array.isArray(data?.items) ? data.items : []
  } catch {
    promptOptions.value = []
  }
}

function applyPromptOption(item: { prompt: string }) {
  forms.prompt = String(item.prompt || '')
  promptPickerOpen.value = false
}

watch(() => forms.imageModel, () => {
  const options = imageSizeOptionsForModel(forms.imageModel)
  if (options.length && !options.includes(forms.imageSize)) forms.imageSize = options[0]
})

watch(() => forms.videoModel, () => {
  const spec = videoModelSpec(forms.videoModel)
  const resolutions = spec?.resolutions || []
  if (resolutions.length && !resolutions.includes(forms.videoResolution)) {
    forms.videoResolution = resolutions[0]
  }
  if (spec) {
    const min = Number(spec.min_seconds || 1)
    const max = Number(spec.max_seconds || 45)
    forms.videoSeconds = Math.min(max, Math.max(min, Number(forms.videoSeconds) || min))
  }
})

onMounted(() => {
  void loadSnapshot()
})

defineExpose({ refresh: () => loadSnapshot() })
</script>

<style scoped>
.ka-flow-page {
  display: grid;
  grid-template-columns: 250px minmax(0, 1fr);
  gap: 14px;
  height: 100%;
  min-height: 0;
  padding: 14px 18px 18px;
}

.ka-flow-side {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
  padding: 12px;
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-lg);
  background: var(--st-sidebar);
}

.ka-flow-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
}

.ka-flow-side-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  overflow-y: auto;
  min-height: 0;
}

.ka-flow-side-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 9px;
  border-radius: var(--st-radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--st-text-2);
  text-align: left;
  cursor: pointer;
}

.ka-flow-side-item:hover { background: var(--st-active-soft); }
.ka-flow-side-item.active {
  background: var(--st-card-2);
  border-color: var(--st-border-strong);
  color: var(--st-text);
}

.ka-flow-side-title {
  font-size: 12.5px;
  font-weight: 560;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ka-flow-side-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 10.5px;
  color: var(--st-text-3);
}

.ka-flow-side-empty {
  margin: 8px 2px;
  font-size: 11.5px;
  color: var(--st-text-3);
  line-height: 1.6;
}

.ka-flow-side-templates {
  border-top: 1px solid var(--st-border);
  padding-top: 9px;
}

.ka-flow-side-sub {
  font-size: 11px;
  color: var(--st-text-3);
  margin-bottom: 6px;
}

.ka-flow-tpl-list { display: flex; flex-direction: column; gap: 4px; }

.ka-flow-tpl {
  display: flex;
  align-items: center;
  gap: 4px;
}

.ka-flow-tpl-use {
  flex: 1;
  min-width: 0;
  padding: 4px 7px;
  font-size: 11.5px;
  text-align: left;
  border-radius: 7px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ka-flow-tpl-use:hover { background: var(--st-active-soft); color: var(--st-text); }

.ka-flow-tpl-del {
  flex: none;
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-3);
  cursor: pointer;
}

.ka-flow-main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  overflow-y: auto;
  padding-right: 2px;
}

.ka-flow-placeholder {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--st-text-3);
  font-size: 12.5px;
  text-align: center;
  padding: 60px 20px;
}

.ka-flow-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.ka-flow-head-main {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.ka-flow-title-input {
  min-width: 180px;
  max-width: 340px;
  padding: 5px 9px;
  font-size: 15px;
  font-weight: 640;
  color: var(--st-text);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 8px;
  outline: none;
}

.ka-flow-title-input:hover { border-color: var(--st-border); }
.ka-flow-title-input:focus { border-color: var(--st-border-focus); background: var(--st-inset); }

.ka-flow-head-actions { display: flex; gap: 6px; flex-wrap: wrap; }

.ka-flow-mini-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  font-size: 11.5px;
  border-radius: 8px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
  white-space: nowrap;
}

.ka-flow-mini-btn:hover:not(:disabled) { background: var(--st-active-soft); color: var(--st-text); }
.ka-flow-mini-btn:disabled { opacity: 0.5; cursor: default; }
.ka-flow-mini-btn.wide { padding: 4px 10px; }
.ka-flow-mini-btn.danger { color: var(--st-danger); border-color: var(--st-danger-border); }

.ka-flow-state {
  padding: 1px 8px;
  font-size: 10.5px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  color: var(--st-text-3);
}

.ka-flow-state.in_progress { color: var(--st-warn); border-color: var(--st-warn-border); background: var(--st-warn-soft); }
.ka-flow-state.completed { color: var(--st-ok); border-color: var(--st-ok-border); background: var(--st-ok-soft); }
.ka-flow-state.blocked { color: var(--st-danger); border-color: var(--st-danger-border); background: var(--st-danger-soft); }

.ka-flow-rail {
  display: flex;
  align-items: stretch;
  gap: 0;
  margin: 0;
  padding: 0;
  list-style: none;
  overflow-x: auto;
}

.ka-flow-rail-item {
  position: relative;
  flex: 1;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 8px 10px;
  border-radius: var(--st-radius-sm);
  cursor: pointer;
  min-width: 120px;
}

.ka-flow-rail-item:hover { background: var(--st-active-soft); }
.ka-flow-rail-item.active { background: var(--st-card-2); box-shadow: inset 0 0 0 1px var(--st-border-strong); }
.ka-flow-rail-item.locked { opacity: 0.6; }

.ka-flow-rail-index {
  flex: none;
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  font-size: 11px;
  border: 1px solid var(--st-border);
  color: var(--st-text-3);
}

.ka-flow-rail-item.completed .ka-flow-rail-index { color: var(--st-ok); border-color: var(--st-ok-border); background: var(--st-ok-soft); }
.ka-flow-rail-item.running .ka-flow-rail-index,
.ka-flow-rail-item.queued .ka-flow-rail-index { color: var(--st-warn); border-color: var(--st-warn-border); background: var(--st-warn-soft); }
.ka-flow-rail-item.failed .ka-flow-rail-index { color: var(--st-danger); border-color: var(--st-danger-border); background: var(--st-danger-soft); }

.ka-flow-rail-text { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.ka-flow-rail-title { font-size: 12.5px; font-weight: 560; white-space: nowrap; }
.ka-flow-rail-status { font-size: 10.5px; color: var(--st-text-3); white-space: nowrap; }

.ka-flow-rail-line {
  position: absolute;
  right: 0;
  top: 50%;
  width: 1px;
  height: 60%;
  transform: translateY(-50%);
  background: var(--st-border);
}

.ka-flow-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-lg);
  background: var(--st-card);
}

.ka-flow-panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.ka-flow-panel-head strong { font-size: 13.5px; }
.ka-flow-panel-head p { margin: 2px 0 0; font-size: 11.5px; color: var(--st-text-3); }
.ka-flow-panel-actions { display: flex; align-items: center; gap: 6px; flex: none; }

.ka-flow-tag {
  padding: 1px 7px;
  font-size: 10.5px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  color: var(--st-text-3);
}

.ka-flow-tag.completed { color: var(--st-ok); border-color: var(--st-ok-border); }
.ka-flow-tag.running,
.ka-flow-tag.queued { color: var(--st-warn); border-color: var(--st-warn-border); }
.ka-flow-tag.failed { color: var(--st-danger); border-color: var(--st-danger-border); }

.ka-flow-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  font-size: 11.5px;
  border-radius: var(--st-radius-sm);
  border: 1px solid var(--st-border);
  color: var(--st-text-2);
}

.ka-flow-banner.subtle { color: var(--st-text-3); }
.ka-flow-banner.danger { color: var(--st-danger); border-color: var(--st-danger-border); background: var(--st-danger-soft); }

.ka-flow-link {
  background: none;
  border: none;
  padding: 0;
  color: var(--st-ok);
  font-size: 11.5px;
  cursor: pointer;
  text-decoration: underline;
}

.ka-flow-form { display: flex; flex-direction: column; gap: 9px; }

.ka-flow-label { font-size: 11.5px; color: var(--st-text-3); }

.ka-flow-textarea,
.ka-flow-input {
  width: 100%;
  padding: 8px 10px;
  font-size: 12.5px;
  font-family: inherit;
  color: var(--st-text);
  background: var(--st-inset);
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-sm);
  outline: none;
  resize: vertical;
}

.ka-flow-textarea:focus,
.ka-flow-input:focus { border-color: var(--st-border-focus); }

.ka-flow-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 9px;
}

.ka-flow-field { display: flex; flex-direction: column; gap: 4px; font-size: 11.5px; color: var(--st-text-3); }
.ka-flow-field select { appearance: none; }

.ka-flow-row { display: flex; align-items: center; gap: 8px; }
.ka-flow-row.end { justify-content: flex-end; }

.ka-flow-picker {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 9px;
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-sm);
  background: var(--st-inset);
}

.ka-flow-picker-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
  max-height: 220px;
  overflow-y: auto;
}

.ka-flow-picker-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  text-align: left;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}

.ka-flow-picker-item:hover { background: var(--st-active-soft); border-color: var(--st-border); }
.ka-flow-picker-title { font-size: 12px; font-weight: 550; color: var(--st-text); }
.ka-flow-picker-text { font-size: 11px; color: var(--st-text-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ka-flow-picker-empty { font-size: 11.5px; color: var(--st-text-3); margin: 4px 2px; }

.ka-flow-jobs { display: flex; flex-direction: column; gap: 4px; }
.ka-flow-job {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
  font-size: 11.5px;
  border-radius: 8px;
  background: var(--st-inset);
}
.ka-flow-job-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ka-flow-job-meta { color: var(--st-text-3); }

.ka-flow-hint { margin: 0; font-size: 11.5px; color: var(--st-text-3); line-height: 1.6; }
.ka-flow-hint.ok { color: var(--st-ok); }

.ka-flow-empty {
  padding: 30px;
  text-align: center;
  font-size: 12px;
  color: var(--st-text-3);
  border: 1px dashed var(--st-border);
  border-radius: var(--st-radius-md);
}

.ka-flow-gallery {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
  gap: 8px;
}

.ka-flow-asset {
  position: relative;
  padding: 0;
  border: 2px solid transparent;
  border-radius: var(--st-radius-sm);
  overflow: hidden;
  background: var(--st-inset);
  cursor: pointer;
  aspect-ratio: 1;
}

.ka-flow-asset img { width: 100%; height: 100%; object-fit: cover; display: block; }
.ka-flow-asset.selected { border-color: var(--st-ok); }

.ka-flow-asset-check {
  position: absolute;
  right: 5px;
  top: 5px;
  width: 18px;
  height: 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: var(--st-ok);
  color: #0b1a12;
}

.ka-flow-gallery.video { grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); }
.ka-flow-gallery.video video { width: 100%; border-radius: var(--st-radius-sm); background: #000; }

.spin { animation: ka-flow-spin 1s linear infinite; }

@keyframes ka-flow-spin {
  to { transform: rotate(360deg); }
}

@media (max-width: 900px) {
  .ka-flow-page {
    grid-template-columns: 1fr;
    grid-template-rows: auto minmax(0, 1fr);
    height: 100%;
    padding: 10px 12px 12px;
  }
  .ka-flow-side { max-height: 176px; }
  .ka-flow-rail { flex-direction: column; gap: 0; }
  .ka-flow-rail-line { display: none; }
  .ka-flow-head-actions { width: 100%; }
}
</style>
