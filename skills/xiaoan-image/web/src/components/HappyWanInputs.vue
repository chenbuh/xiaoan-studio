<script lang="ts">
import {
  createVideoLocalFile,
  formatVideoMediaSize,
  placeholderMediaUrl,
  splitUrlLines,
  VIDEO_MEDIA_ACCEPT,
  type VideoLocalFile,
  type VideoMediaCategory,
} from '../videoMediaRefs'

export type HappyWanInputs = ReturnType<typeof happyWanInputs>

export function happyWanInputs(source: Record<string, any> = {}) {
  const list = (value: unknown) => Array.isArray(value) ? value.join('\n') : ''
  const flag = (value: unknown) => typeof value === 'boolean' ? String(value) : ''
  return {
    first_frame: String(source.first_frame || ''), last_frame: String(source.last_frame || ''),
    local_first_frame: null as VideoLocalFile | null,
    local_last_frame: null as VideoLocalFile | null,
    reference_images: list(source.reference_images), reference_videos: list(source.reference_videos), reference_audios: list(source.reference_audios),
    local_images: [] as VideoLocalFile[],
    local_videos: [] as VideoLocalFile[],
    local_audios: [] as VideoLocalFile[],
    generate_audio: flag(source.generate_audio), watermark: flag(source.watermark), seed: String(source.seed ?? ''),
  }
}

export function happyWanParameters(fields: HappyWanInputs) {
  return {
    first_frame: fields.local_first_frame ? placeholderMediaUrl(fields.local_first_frame) : fields.first_frame.trim(),
    last_frame: fields.local_last_frame ? placeholderMediaUrl(fields.local_last_frame) : fields.last_frame.trim(),
    reference_images: [...splitUrlLines(fields.reference_images), ...fields.local_images.map(placeholderMediaUrl)],
    reference_videos: [...splitUrlLines(fields.reference_videos), ...fields.local_videos.map(placeholderMediaUrl)],
    reference_audios: [...splitUrlLines(fields.reference_audios), ...fields.local_audios.map(placeholderMediaUrl)],
    ...(fields.seed.trim() ? { seed: Number(fields.seed) } : {}),
    ...(fields.generate_audio ? { generate_audio: fields.generate_audio === 'true' } : {}),
    ...(fields.watermark ? { watermark: fields.watermark === 'true' } : {}),
  }
}

export async function encodeHappyWanParameters(
  fields: HappyWanInputs,
  encodeFile: (file: File) => Promise<string>,
) {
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
    ...(fields.generate_audio ? { generate_audio: fields.generate_audio === 'true' } : {}),
    ...(fields.watermark ? { watermark: fields.watermark === 'true' } : {}),
  }
}
</script>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import SegmentedTabs from './SegmentedTabs.vue'

const props = withDefaults(defineProps<{ taskMode?: string }>(), { taskMode: 'generate' })
const fields = defineModel<HappyWanInputs>({ required: true })

const localError = ref('')
const firstFrameInputEl = ref<HTMLInputElement | null>(null)
const lastFrameInputEl = ref<HTMLInputElement | null>(null)
const imgFileInputEl = ref<HTMLInputElement | null>(null)
const vidFileInputEl = ref<HTMLInputElement | null>(null)
const audFileInputEl = ref<HTMLInputElement | null>(null)

type InputMode = 'text' | 'frames' | 'refs'
const inputModeOptions = [
  { value: 'text', label: '纯文生' },
  { value: 'frames', label: '首尾帧' },
  { value: 'refs', label: '参考素材' },
]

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

function onPickFrameFile(slot: 'first' | 'last', event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  localError.value = ''
  try {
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
  const limit = category === 'image' ? 50 : 10
  const existingUrls = splitUrlLines(fields.value[urlKey]).length
  const nextList = [...fields.value[localKey]]
  try {
    for (const file of chosen) {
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

const isEditOrExtend = computed(() => props.taskMode === 'edit' || props.taskMode === 'extend')
const showFramesSection = computed(() => props.taskMode === 'generate' && inputMode.value === 'frames')
const showRefsSection = computed(() => (props.taskMode !== 'generate') || inputMode.value === 'refs')

const media = computed(() => {
  const items = [
    { key: 'reference_images' as const, localKey: 'local_images' as const, category: 'image' as const, label: '参考图', limit: 50 },
    { key: 'reference_videos' as const, localKey: 'local_videos' as const, category: 'video' as const, label: isEditOrExtend.value ? '参考视频（必填）' : '参考视频', limit: 10 },
    { key: 'reference_audios' as const, localKey: 'local_audios' as const, category: 'audio' as const, label: '参考音频', limit: 10 },
  ]
  return isEditOrExtend.value ? [items[1]!, items[0]!, items[2]!] : items
})
const flags = [{ key: 'generate_audio', label: '同步音频' }, { key: 'watermark', label: '视频水印' }] as const
</script>

<template>
  <div v-if="props.taskMode === 'generate'" class="ka-field">
    <span class="ka-label">素材模式</span>
    <SegmentedTabs
      :model-value="inputMode"
      :options="inputModeOptions"
      variant="capsule"
      size="sm"
      block
      aria-label="HappyWan 素材模式"
      @update:model-value="switchInputMode"
    />
  </div>
  <div v-if="showFramesSection" class="ka-field">
    <span class="ka-label">首尾帧</span>
    <small>支持公网链接或本地上传。首尾帧单独使用，须选择固定画幅。</small>
    <input ref="firstFrameInputEl" type="file" :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickFrameFile('first', $event)" />
    <input ref="lastFrameInputEl" type="file" :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickFrameFile('last', $event)" />
    <div v-if="fields.local_first_frame" style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11.5px">
      <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">首帧 · 本地：{{ fields.local_first_frame.name }} ({{ formatVideoMediaSize(fields.local_first_frame.size) }})</span>
      <button type="button" class="ka-link" aria-label="清除本地首帧" @click="fields.local_first_frame = null">
        <Icon icon="lucide:x" width="12" height="12" />
      </button>
    </div>
    <div v-else style="display: flex; gap: 6px">
      <input v-model="fields.first_frame" aria-label="首帧图地址" class="ka-input" placeholder="首帧图地址（可选）" />
      <button type="button" class="ka-btn sm" style="flex-shrink: 0" @click="firstFrameInputEl?.click()">本地上传</button>
    </div>
    <div v-if="fields.local_last_frame" style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11.5px">
      <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">尾帧 · 本地：{{ fields.local_last_frame.name }} ({{ formatVideoMediaSize(fields.local_last_frame.size) }})</span>
      <button type="button" class="ka-link" aria-label="清除本地尾帧" @click="fields.local_last_frame = null">
        <Icon icon="lucide:x" width="12" height="12" />
      </button>
    </div>
    <div v-else style="display: flex; gap: 6px">
      <input v-model="fields.last_frame" aria-label="尾帧图地址" class="ka-input" placeholder="尾帧图地址（需同时提供首帧）" />
      <button type="button" class="ka-btn sm" style="flex-shrink: 0" @click="lastFrameInputEl?.click()">本地上传</button>
    </div>
  </div>
  <template v-if="showRefsSection">
    <input ref="imgFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickRefFiles('image', $event)" />
    <input ref="vidFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.video" style="display: none" @change="onPickRefFiles('video', $event)" />
    <input ref="audFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.audio" style="display: none" @change="onPickRefFiles('audio', $event)" />
    <div class="ka-field" v-for="item in media" :key="item.key">
      <label class="ka-label">
        <span>{{ item.label }}</span>
        <div style="display: inline-flex; align-items: center; gap: 8px">
          <small>最多 {{ item.limit }} 个</small>
          <button type="button" class="ka-link" style="font-size: 11.5px" @click="triggerRefUpload(item.category)">本地上传</button>
        </div>
      </label>
      <textarea v-model="fields[item.key]" rows="2" class="ka-input" :aria-label="item.label + '地址'" placeholder="粘贴公网链接（每行一个），或点击右上角本地上传" />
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
  <div class="ka-field-row">
    <label v-for="option in flags" :key="option.key" class="ka-field" style="flex: 1">
      <span class="ka-label">{{ option.label }}</span>
      <select class="ka-input" v-model="fields[option.key]">
        <option value="">服务端默认</option><option value="true">开启</option><option value="false">关闭</option>
      </select>
    </label>
  </div>
  <label class="ka-field">
    <span class="ka-label">随机种子</span>
    <input v-model="fields.seed" class="ka-input" type="text" inputmode="numeric" placeholder="可选整数" />
  </label>
</template>
