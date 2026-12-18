<script lang="ts">
import { GEMINI_OMNI, KLING_PREVIEW, supportsVideoDraft, usesFixedVideoSpecs } from '../imageModels'
import {
  createVideoLocalFile,
  formatVideoMediaSize,
  placeholderMediaUrl,
  splitUrlLines,
  VIDEO_MEDIA_ACCEPT,
  type VideoLocalFile,
  type VideoMediaCategory,
} from '../videoMediaRefs'

export type SdjVideoInputs = ReturnType<typeof sdjVideoInputs>

export function sdjVideoInputs(source: Record<string, any> = {}) {
  const list = (value: unknown) => Array.isArray(value) ? value.join('\n') : ''
  const flag = (value: unknown) => typeof value === 'boolean' ? String(value) : ''
  const rawRes = String(source.resolution || '').trim()
  const pixelRes = /^\d+[xX×]\d+$/.test(rawRes) ? rawRes : ''
  return {
    first_frame: String(source.first_frame || ''),
    last_frame: String(source.last_frame || ''),
    local_first_frame: null as VideoLocalFile | null,
    local_last_frame: null as VideoLocalFile | null,
    reference_images: list(source.reference_images),
    reference_videos: list(source.reference_videos),
    reference_audios: list(source.reference_audios),
    local_images: [] as VideoLocalFile[],
    local_videos: [] as VideoLocalFile[],
    local_audios: [] as VideoLocalFile[],
    generate_audio: flag(source.generate_audio),
    return_last_frame: flag(source.return_last_frame),
    watermark: flag(source.watermark),
    camera_fixed: flag(source.camera_fixed),
    prompt_extend: flag(source.prompt_extend),
    negative_prompt: String(source.negative_prompt || ''),
    seed: String(source.seed ?? ''),
    frames: String(source.frames ?? ''),
    fps: String(source.fps ?? ''),
    custom_resolution: String(source.custom_resolution || pixelRes),
    service_tier: String(source.service_tier || ''),
    execution_expires_after: String(source.execution_expires_after ?? ''),
    priority: String(source.priority ?? ''),
    output_format: String(source.output_format || ''),
    draft: Boolean(source.draft),
    draft_task_id: String(source.draft_task_id || ''),
  }
}

export function sdjVideoParameters(fields: SdjVideoInputs, model: string) {
  const canDraft = supportsVideoDraft(model)
  if (canDraft && fields.draft_task_id.trim()) {
    return {
      draft_task_id: fields.draft_task_id.trim(),
    }
  }
  return {
    first_frame: fields.local_first_frame ? placeholderMediaUrl(fields.local_first_frame) : fields.first_frame.trim(),
    last_frame: fields.local_last_frame ? placeholderMediaUrl(fields.local_last_frame) : fields.last_frame.trim(),
    reference_images: [...splitUrlLines(fields.reference_images), ...fields.local_images.map(placeholderMediaUrl)],
    reference_videos: [...splitUrlLines(fields.reference_videos), ...fields.local_videos.map(placeholderMediaUrl)],
    reference_audios: [...splitUrlLines(fields.reference_audios), ...fields.local_audios.map(placeholderMediaUrl)],
    ...(fields.seed.trim() ? { seed: Number(fields.seed) } : {}),
    ...(fields.frames.trim() ? { frames: Number(fields.frames) } : {}),
    ...(fields.fps.trim() ? { fps: Number(fields.fps) } : {}),
    ...(fields.service_tier.trim() ? { service_tier: fields.service_tier.trim() } : {}),
    ...(fields.execution_expires_after.trim() ? { execution_expires_after: Number(fields.execution_expires_after) } : {}),
    ...(fields.priority.trim() ? { priority: Number(fields.priority) } : {}),
    ...(fields.output_format.trim() ? { output_format: fields.output_format.trim() } : {}),
    ...(fields.negative_prompt.trim() ? { negative_prompt: fields.negative_prompt.trim() } : {}),
    ...(fields.generate_audio ? { generate_audio: fields.generate_audio === 'true' } : {}),
    ...(fields.return_last_frame ? { return_last_frame: fields.return_last_frame === 'true' } : {}),
    ...(fields.watermark ? { watermark: fields.watermark === 'true' } : {}),
    ...(fields.camera_fixed ? { camera_fixed: fields.camera_fixed === 'true' } : {}),
    ...(fields.prompt_extend ? { prompt_extend: fields.prompt_extend === 'true' } : {}),
    ...(canDraft && fields.draft ? { draft: true } : {}),
  }
}

export async function encodeSdjVideoParameters(
  fields: SdjVideoInputs,
  model: string,
  encodeFile: (file: File) => Promise<string>,
) {
  const canDraft = supportsVideoDraft(model)
  if (canDraft && fields.draft_task_id.trim()) {
    return {
      draft_task_id: fields.draft_task_id.trim(),
    }
  }
  return {
    first_frame: fields.local_first_frame ? await encodeFile(fields.local_first_frame.file) : fields.first_frame.trim(),
    last_frame: fields.local_last_frame ? await encodeFile(fields.local_last_frame.file) : fields.last_frame.trim(),
    reference_images: [
      ...splitUrlLines(fields.reference_images),
      ...(await Promise.all(fields.local_images.map((item) => encodeFile(item.file)))),
    ],
    reference_videos: [
      ...splitUrlLines(fields.reference_videos),
      ...(await Promise.all(fields.local_videos.map((item) => encodeFile(item.file)))),
    ],
    reference_audios: [
      ...splitUrlLines(fields.reference_audios),
      ...(await Promise.all(fields.local_audios.map((item) => encodeFile(item.file)))),
    ],
    ...(fields.seed.trim() ? { seed: Number(fields.seed) } : {}),
    ...(fields.frames.trim() ? { frames: Number(fields.frames) } : {}),
    ...(fields.fps.trim() ? { fps: Number(fields.fps) } : {}),
    ...(fields.service_tier.trim() ? { service_tier: fields.service_tier.trim() } : {}),
    ...(fields.execution_expires_after.trim() ? { execution_expires_after: Number(fields.execution_expires_after) } : {}),
    ...(fields.priority.trim() ? { priority: Number(fields.priority) } : {}),
    ...(fields.output_format.trim() ? { output_format: fields.output_format.trim() } : {}),
    ...(fields.negative_prompt.trim() ? { negative_prompt: fields.negative_prompt.trim() } : {}),
    ...(fields.generate_audio ? { generate_audio: fields.generate_audio === 'true' } : {}),
    ...(fields.return_last_frame ? { return_last_frame: fields.return_last_frame === 'true' } : {}),
    ...(fields.watermark ? { watermark: fields.watermark === 'true' } : {}),
    ...(fields.camera_fixed ? { camera_fixed: fields.camera_fixed === 'true' } : {}),
    ...(fields.prompt_extend ? { prompt_extend: fields.prompt_extend === 'true' } : {}),
    ...(canDraft && fields.draft ? { draft: true } : {}),
  }
}
</script>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import { videoModelSpec } from '../imageModels'
import SegmentedTabs from './SegmentedTabs.vue'

const props = withDefaults(defineProps<{ model: string; taskMode?: string }>(), { taskMode: 'generate' })
const fields = defineModel<SdjVideoInputs>({ required: true })

const localError = ref('')
const firstFrameInputEl = ref<HTMLInputElement | null>(null)
const lastFrameInputEl = ref<HTMLInputElement | null>(null)
const imgFileInputEl = ref<HTMLInputElement | null>(null)
const vidFileInputEl = ref<HTMLInputElement | null>(null)
const audFileInputEl = ref<HTMLInputElement | null>(null)

const lowerModel = computed(() => String(props.model || '').toLowerCase())
const canDraft = computed(() => supportsVideoDraft(lowerModel.value))
const kling = computed(() => lowerModel.value === KLING_PREVIEW)
const omni = computed(() => lowerModel.value === GEMINI_OMNI)
const advanced = computed(() => !usesFixedVideoSpecs(lowerModel.value))
function checkImageSize(file: File) {
  if (omni.value && file.size > 30 * 1024 * 1024) throw new Error('Gemini Omni 单张图片不能超过 30 MB')
}
const isUpgrade = computed(() => canDraft.value && Boolean(fields.value.draft_task_id.trim()))
const isEditOrExtend = computed(() => (props.taskMode === 'edit' || props.taskMode === 'extend'))

type InputMode = 'text' | 'frames' | 'refs'
const inputModeOptions = computed(() => [
  { value: 'text', label: '纯文生' },
  { value: 'frames', label: omni.value ? '首帧' : '首尾帧' },
  ...(!kling.value ? [{ value: 'refs', label: omni.value ? '参考图' : '多模态参考' }] : []),
])

const hasFrames = computed(() => Boolean(
  fields.value.first_frame.trim()
  || fields.value.last_frame.trim()
  || fields.value.local_first_frame
  || fields.value.local_last_frame,
))
const hasRefs = computed(() => Boolean(
  fields.value.reference_images.trim()
  || fields.value.reference_videos.trim()
  || fields.value.reference_audios.trim()
  || fields.value.local_images.length
  || fields.value.local_videos.length
  || fields.value.local_audios.length,
))

function inferMode(): InputMode {
  if (hasFrames.value && !hasRefs.value) return 'frames'
  if (hasRefs.value) return 'refs'
  return 'text'
}

const inputMode = ref<InputMode>(inferMode())

watch(() => fields.value, () => {
  localError.value = ''
  inputMode.value = inferMode()
})
watch([hasFrames, hasRefs], ([frames, refs]) => {
  if (frames && !refs) inputMode.value = 'frames'
  else if (refs && !frames) inputMode.value = 'refs'
})

function switchInputMode(next: string | number) {
  const mode = String(next) as InputMode
  inputMode.value = mode
  localError.value = ''
  if (mode === 'text') {
    fields.value.first_frame = ''
    fields.value.last_frame = ''
    fields.value.local_first_frame = null
    fields.value.local_last_frame = null
    fields.value.reference_images = ''
    fields.value.reference_videos = ''
    fields.value.reference_audios = ''
    fields.value.local_images = []
    fields.value.local_videos = []
    fields.value.local_audios = []
  } else if (mode === 'frames') {
    fields.value.reference_images = ''
    fields.value.reference_videos = ''
    fields.value.reference_audios = ''
    fields.value.local_images = []
    fields.value.local_videos = []
    fields.value.local_audios = []
  } else if (mode === 'refs') {
    fields.value.first_frame = ''
    fields.value.last_frame = ''
    fields.value.local_first_frame = null
    fields.value.local_last_frame = null
  }
}

const showFramesSection = computed(() => props.taskMode === 'generate' && inputMode.value === 'frames')
const showRefsSection = computed(() => (props.taskMode !== 'generate') || inputMode.value === 'refs')
const hasRefVideos = computed(() => Boolean(fields.value.reference_videos.trim() || fields.value.local_videos.length))

const limits = computed(() => {
  if (lowerModel.value === 'sdj-2.5-flash') {
    return { images: 10, videos: 5, audios: 5 }
  }
  const spec = videoModelSpec(props.model)
  return {
    images: spec.max_reference_images || 9,
    videos: spec.max_reference_videos || 3,
    audios: spec.max_reference_audios || 3,
  }
})

function onPickFrameFile(slot: 'first' | 'last', event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  localError.value = ''
  try {
    checkImageSize(file)
    const entry = createVideoLocalFile(file, 'image')
    if (slot === 'first') {
      fields.value.local_first_frame = entry
      fields.value.first_frame = ''
    } else {
      fields.value.local_last_frame = entry
      fields.value.last_frame = ''
    }
  } catch (err: any) {
    localError.value = String(err?.message || err)
  }
}

function onPickRefFiles(category: VideoMediaCategory, event: Event) {
  const input = event.target as HTMLInputElement
  const chosen = Array.from(input.files || [])
  input.value = ''
  if (!chosen.length) return
  localError.value = ''
  const localKey = category === 'image' ? 'local_images' : category === 'video' ? 'local_videos' : 'local_audios'
  const urlKey = category === 'image' ? 'reference_images' : category === 'video' ? 'reference_videos' : 'reference_audios'
  const limit = category === 'image'
    ? (lowerModel.value === 'sdj-2.5-flash' && !hasRefVideos.value ? 30 : limits.value.images)
    : (category === 'video'
      ? limits.value.videos
      : (lowerModel.value === 'sdj-2.5-flash' && !hasRefVideos.value ? 10 : limits.value.audios))
  const existingUrls = splitUrlLines(fields.value[urlKey]).length
  const nextList = [...fields.value[localKey]]
  try {
    for (const file of chosen) {
      if (category === 'image') checkImageSize(file)
      if (existingUrls + nextList.length >= limit) break
      nextList.push(createVideoLocalFile(file, category))
    }
    fields.value[localKey] = nextList
  } catch (err: any) {
    localError.value = String(err?.message || err)
  }
}

function removeLocalRef(category: VideoMediaCategory, id: string) {
  const key = category === 'image' ? 'local_images' : category === 'video' ? 'local_videos' : 'local_audios'
  fields.value[key] = fields.value[key].filter((item) => item.id !== id)
}

function triggerRefUpload(category: VideoMediaCategory) {
  if (category === 'image') imgFileInputEl.value?.click()
  else if (category === 'video') vidFileInputEl.value?.click()
  else audFileInputEl.value?.click()
}

const media = computed(() => {
  const list = [
    {
      key: 'reference_images' as const,
      localKey: 'local_images' as const,
      category: 'image' as const,
      label: '参考图片',
      limit: lowerModel.value === 'sdj-2.5-flash' && !hasRefVideos.value ? 30 : limits.value.images,
      hint: lowerModel.value === 'sdj-2.5-flash' ? '无视频最多 30 图，含视频限 10 图' : '链接或本地上传',
    },
    {
      key: 'reference_videos' as const,
      localKey: 'local_videos' as const,
      category: 'video' as const,
      label: isEditOrExtend.value ? '参考视频（必填）' : '参考视频',
      limit: limits.value.videos,
      hint: lowerModel.value === 'sdj-2.5-flash'
        ? '填写后限 10 图 / 5 视频 / 5 音频'
        : (lowerModel.value === 'sdj-2.0-mini' ? '带参考视频时时长须 5–15s' : '链接或本地上传'),
    },
    {
      key: 'reference_audios' as const,
      localKey: 'local_audios' as const,
      category: 'audio' as const,
      label: '参考音频',
      limit: lowerModel.value === 'sdj-2.5-flash' && !hasRefVideos.value ? 10 : limits.value.audios,
      hint: lowerModel.value === 'sdj-2.5-flash' ? '无视频最多 10 音频，含视频限 5 音频' : '链接或本地上传',
    },
  ]
  if (omni.value) return [list[0]!]
  return isEditOrExtend.value ? [list[1]!, list[0]!, list[2]!] : list
})

const flags = computed(() => [
  { key: 'generate_audio' as const, label: '同步音频' },
  { key: 'return_last_frame' as const, label: '返回尾帧' },
  { key: 'watermark' as const, label: '视频水印' },
  { key: 'camera_fixed' as const, label: '固定镜头' },
  { key: 'prompt_extend' as const, label: '提示词扩展' },
].slice(0, advanced.value ? 5 : kling.value ? 3 : 0))
</script>

<template>
  <div v-if="canDraft" class="ka-field" style="padding: 10px 12px; border-radius: 12px; background: var(--st-inset); border: 1px solid var(--st-border); gap: 8px">
    <div class="ka-label">
      <span>样片与升级正片</span>
      <label style="display: inline-flex; align-items: center; gap: 5px; font-weight: 500; cursor: pointer">
        <input type="checkbox" v-model="fields.draft" :disabled="isUpgrade" />
        <span>480p 样片模式</span>
      </label>
    </div>
    <input
      v-model="fields.draft_task_id"
      class="ka-input"
      :placeholder="kling ? '填入已完成的样片 ID，升级为 1080p' : '填入样片 ID，升级为 1080p / 4k'"
    />
    <small v-if="kling">样片完成后 7 天内可用原账号和密钥转正一次。样片和正片分别计费。</small>
    <small v-else-if="isUpgrade" style="color: var(--st-text-3)">
      当前处于样片升级模式：仅需选择 1080p 或 4k 分辨率，其余参数自动继承原样片（7 天内有效）。
    </small>
  </div>

  <template v-if="!isUpgrade">
    <div v-if="props.taskMode === 'generate'" class="ka-field">
      <span class="ka-label">{{ videoModelSpec(model).modes.length > 1 ? '素材模式' : '创作模式' }}</span>
      <SegmentedTabs
        :model-value="inputMode"
        :options="inputModeOptions"
        variant="capsule"
        size="sm"
        block
        aria-label="视频素材模式"
        @update:model-value="switchInputMode"
      />
    </div>

    <small v-if="omni">自动生成同步音轨。可使用 1 张首帧或最多 7 张参考图，每张不超过 30 MB。</small>
    <small v-if="lowerModel === 'sdj-2.6-flash' && props.taskMode === 'extend'">时长只填写新增秒数，成片仅包含新增片段。</small>
    <div v-if="showFramesSection" class="ka-field">
      <span class="ka-label">{{ omni ? '首帧' : '首尾帧' }}（链接或本地上传）</span>
      <small v-if="!omni">尾帧需要搭配首帧使用。</small>
      <input ref="firstFrameInputEl" type="file" :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickFrameFile('first', $event)" />
      <input v-if="!omni" ref="lastFrameInputEl" type="file" :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickFrameFile('last', $event)" />
      <div v-if="fields.local_first_frame" style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11.5px">
        <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">首帧 · 本地：{{ fields.local_first_frame.name }} ({{ formatVideoMediaSize(fields.local_first_frame.size) }})</span>
        <button type="button" class="ka-link" aria-label="清除本地首帧" @click="fields.local_first_frame = null">
          <Icon icon="lucide:x" width="12" height="12" />
        </button>
      </div>
      <div v-else style="display: flex; gap: 6px">
        <input v-model="fields.first_frame" aria-label="首帧图地址" class="ka-input" placeholder="首帧图 https://... URL（可选）" />
        <button type="button" class="ka-btn sm" style="flex-shrink: 0" @click="firstFrameInputEl?.click()">本地上传</button>
      </div>
      <template v-if="!omni">
      <div v-if="fields.local_last_frame" style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11.5px">
        <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">尾帧 · 本地：{{ fields.local_last_frame.name }} ({{ formatVideoMediaSize(fields.local_last_frame.size) }})</span>
        <button type="button" class="ka-link" aria-label="清除本地尾帧" @click="fields.local_last_frame = null">
          <Icon icon="lucide:x" width="12" height="12" />
        </button>
      </div>
      <div v-else style="display: flex; gap: 6px">
        <input v-model="fields.last_frame" aria-label="尾帧图地址" class="ka-input" placeholder="尾帧图 https://... URL（需配首帧）" />
        <button type="button" class="ka-btn sm" style="flex-shrink: 0" @click="lastFrameInputEl?.click()">本地上传</button>
      </div>
      </template>
    </div>

    <template v-if="showRefsSection">
      <input ref="imgFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickRefFiles('image', $event)" />
      <input ref="vidFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.video" style="display: none" @change="onPickRefFiles('video', $event)" />
      <input ref="audFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.audio" style="display: none" @change="onPickRefFiles('audio', $event)" />
      <div class="ka-field" v-for="item in media" :key="item.key">
        <label class="ka-label">
          <span>{{ item.label }}</span>
          <div style="display: inline-flex; align-items: center; gap: 8px">
            <small>最多 {{ item.limit }} · {{ item.hint }}</small>
            <button type="button" class="ka-link" style="font-size: 11.5px" @click="triggerRefUpload(item.category)">本地上传</button>
          </div>
        </label>
        <textarea
          v-model="fields[item.key]"
          rows="2"
          class="ka-input"
          :aria-label="item.label + '地址'"
          placeholder="粘贴公网 http(s):// 链接（每行一个），或点击右上角本地上传"
        />
        <div v-if="fields[item.localKey].length" style="display: grid; gap: 4px">
          <div
            v-for="loc in fields[item.localKey]"
            :key="loc.id"
            style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
          >
            <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">本地 · {{ loc.name }} ({{ formatVideoMediaSize(loc.size) }})</span>
            <button type="button" class="ka-link" aria-label="删除本地素材" @click="removeLocalRef(item.category, loc.id)">
              <Icon icon="lucide:x" width="12" height="12" />
            </button>
          </div>
        </div>
      </div>
    </template>
    <small v-if="localError" role="alert" style="color: var(--st-danger)">{{ localError }}</small>

    <div v-if="flags.length" class="ka-field-row" style="flex-wrap: wrap; gap: 8px">
      <label v-for="option in flags" :key="option.key" class="ka-field" style="flex: 1 1 30%; min-width: 96px">
        <span class="ka-label">{{ option.label }}</span>
        <select class="ka-input" v-model="fields[option.key]">
          <option value="">默认</option>
          <option value="true">开启</option>
          <option value="false">关闭</option>
        </select>
      </label>
    </div>

    <div v-if="advanced || omni" class="ka-field">
      <label class="ka-label">
        <span>反向提示词</span>
        <small>可选，最多 2000 字符</small>
      </label>
      <input v-model="fields.negative_prompt" class="ka-input" placeholder="例如：模糊、低清晰度、文字水印" />
    </div>

    <div v-if="advanced" class="ka-field-row" style="gap: 8px">
      <label class="ka-field" style="flex: 1">
        <span class="ka-label">随机种子 Seed</span>
        <input v-model="fields.seed" class="ka-input" type="text" inputmode="numeric" placeholder="可选整数" />
      </label>
      <label class="ka-field" style="flex: 1">
        <span class="ka-label">帧数 Frames</span>
        <input v-model="fields.frames" class="ka-input" type="number" min="1" placeholder="24fps 折算" />
      </label>
      <label class="ka-field" style="flex: 1">
        <span class="ka-label">帧率 FPS</span>
        <input v-model="fields.fps" class="ka-input" type="number" min="1" max="120" placeholder="1–120" />
      </label>
    </div>

    <details v-if="advanced" class="ka-field" style="padding: 8px 10px; border-radius: 10px; background: var(--st-inset); border: 1px solid var(--st-border)">
      <summary class="ka-label" style="cursor: pointer; margin: 0">高级控制参数（像素分辨率 / 档位 / 超时 / 优先级 / 格式）</summary>
      <div style="display: grid; gap: 8px; margin-top: 8px">
        <label class="ka-field">
          <span class="ka-label">自定义像素分辨率</span>
          <input v-model="fields.custom_resolution" class="ka-input" placeholder="可选，如 1280x720（留空按上方清晰度）" />
        </label>
        <div class="ka-field-row" style="gap: 8px">
          <label class="ka-field" style="flex: 1">
            <span class="ka-label">服务档位</span>
            <input v-model="fields.service_tier" class="ka-input" maxlength="32" placeholder="可选，如 standard" />
          </label>
          <label class="ka-field" style="flex: 1">
            <span class="ka-label">执行超时（秒）</span>
            <input v-model="fields.execution_expires_after" class="ka-input" type="number" min="1" max="86400" placeholder="1–86400" />
          </label>
        </div>
        <div class="ka-field-row" style="gap: 8px">
          <label class="ka-field" style="flex: 1">
            <span class="ka-label">优先级</span>
            <input v-model="fields.priority" class="ka-input" type="number" min="0" max="1000" placeholder="0–1000" />
          </label>
          <label class="ka-field" style="flex: 1">
            <span class="ka-label">输出格式</span>
            <select v-model="fields.output_format" class="ka-input">
              <option value="">默认</option>
              <option value="mp4">mp4</option>
            </select>
          </label>
        </div>
      </div>
    </details>
  </template>
</template>
