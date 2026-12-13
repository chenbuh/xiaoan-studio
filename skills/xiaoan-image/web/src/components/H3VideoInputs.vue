<script lang="ts">
import {
  createVideoLocalFile,
  formatVideoMediaSize,
  placeholderMediaUrl,
  VIDEO_MEDIA_ACCEPT,
  type VideoLocalFile,
  type VideoMediaCategory,
} from '../videoMediaRefs'

export type H3Draft = {
  firstFrame: string
  lastFrame: string
  localFirstFrame: VideoLocalFile | null
  localLastFrame: VideoLocalFile | null
  referenceImages: string[]
  referenceVideos: string[]
  referenceAudios: string[]
  localImages: VideoLocalFile[]
  localVideos: VideoLocalFile[]
  localAudios: VideoLocalFile[]
  useContextIr: boolean
  skillId: string
  muteAudio: boolean
  aigcWatermark: boolean
}

export function emptyH3Draft(): H3Draft {
  return {
    firstFrame: '',
    lastFrame: '',
    localFirstFrame: null,
    localLastFrame: null,
    referenceImages: [],
    referenceVideos: [],
    referenceAudios: [],
    localImages: [],
    localVideos: [],
    localAudios: [],
    useContextIr: false,
    skillId: '',
    muteAudio: false,
    aigcWatermark: false,
  }
}

export function h3DraftFromSource(source?: Record<string, any>): H3Draft {
  if (!source) return emptyH3Draft()
  const listOf = (val: unknown) => (Array.isArray(val) ? val.map((x) => String(x || '').trim()).filter(Boolean) : [])
  return {
    ...emptyH3Draft(),
    firstFrame: String(source.first_frame || '').trim(),
    lastFrame: String(source.last_frame || '').trim(),
    referenceImages: listOf(source.reference_images),
    referenceVideos: listOf(source.reference_videos),
    referenceAudios: listOf(source.reference_audios),
    useContextIr: Boolean(source.use_context_ir),
    skillId: String(source.skill_id || '').trim(),
    muteAudio: Boolean(source.mute_audio),
    aigcWatermark: Boolean(source.aigc_watermark),
  }
}

export function h3VideoInputs(draft: H3Draft) {
  return {
    first_frame: draft.localFirstFrame ? placeholderMediaUrl(draft.localFirstFrame) : draft.firstFrame.trim(),
    last_frame: draft.localLastFrame ? placeholderMediaUrl(draft.localLastFrame) : draft.lastFrame.trim(),
    reference_images: [
      ...draft.referenceImages.map((u) => u.trim()).filter(Boolean),
      ...draft.localImages.map(placeholderMediaUrl),
    ],
    reference_videos: [
      ...draft.referenceVideos.map((u) => u.trim()).filter(Boolean),
      ...draft.localVideos.map(placeholderMediaUrl),
    ],
    reference_audios: [
      ...draft.referenceAudios.map((u) => u.trim()).filter(Boolean),
      ...draft.localAudios.map(placeholderMediaUrl),
    ],
    use_context_ir: Boolean(draft.useContextIr),
    skill_id: draft.useContextIr ? draft.skillId.trim() : '',
    mute_audio: Boolean(draft.muteAudio),
    aigc_watermark: Boolean(draft.aigcWatermark),
  }
}

export function h3VideoParameters(draft: H3Draft) {
  return h3VideoInputs(draft)
}

export async function encodeH3VideoParameters(
  draft: H3Draft,
  encodeFile: (file: File) => Promise<string>,
) {
  const firstFrame = draft.localFirstFrame ? await encodeFile(draft.localFirstFrame.file) : draft.firstFrame.trim()
  const lastFrame = draft.localLastFrame ? await encodeFile(draft.localLastFrame.file) : draft.lastFrame.trim()
  const refImages = [
    ...draft.referenceImages.map((u) => u.trim()).filter(Boolean),
    ...(await Promise.all(draft.localImages.map((item) => encodeFile(item.file)))),
  ]
  const refVideos = [
    ...draft.referenceVideos.map((u) => u.trim()).filter(Boolean),
    ...(await Promise.all(draft.localVideos.map((item) => encodeFile(item.file)))),
  ]
  const refAudios = [
    ...draft.referenceAudios.map((u) => u.trim()).filter(Boolean),
    ...(await Promise.all(draft.localAudios.map((item) => encodeFile(item.file)))),
  ]
  return {
    first_frame: firstFrame,
    last_frame: lastFrame,
    reference_images: refImages,
    reference_videos: refVideos,
    reference_audios: refAudios,
    use_context_ir: Boolean(draft.useContextIr),
    skill_id: draft.useContextIr ? draft.skillId.trim() : '',
    mute_audio: Boolean(draft.muteAudio),
    aigc_watermark: Boolean(draft.aigcWatermark),
  }
}
</script>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import SegmentedTabs from './SegmentedTabs.vue'

const draft = defineModel<H3Draft>({ required: true })

const imgInput = ref('')
const vidInput = ref('')
const audInput = ref('')
const localError = ref('')

const firstFrameInputEl = ref<HTMLInputElement | null>(null)
const lastFrameInputEl = ref<HTMLInputElement | null>(null)
const imgFileInputEl = ref<HTMLInputElement | null>(null)
const vidFileInputEl = ref<HTMLInputElement | null>(null)
const audFileInputEl = ref<HTMLInputElement | null>(null)

const hasFrames = computed(() => Boolean(
  draft.value.firstFrame.trim()
  || draft.value.lastFrame.trim()
  || draft.value.localFirstFrame
  || draft.value.localLastFrame,
))
const imgCount = computed(() => draft.value.referenceImages.length + draft.value.localImages.length)
const vidCount = computed(() => draft.value.referenceVideos.length + draft.value.localVideos.length)
const audCount = computed(() => draft.value.referenceAudios.length + draft.value.localAudios.length)
const totalRefs = computed(() => imgCount.value + vidCount.value + audCount.value)
const hasRefs = computed(() => totalRefs.value > 0)
const canAddAudio = computed(() => imgCount.value > 0 || vidCount.value > 0)

type H3InputMode = 'text' | 'frames' | 'refs'
const h3ModeOptions = [
  { value: 'text', label: '纯文生' },
  { value: 'frames', label: '首尾帧' },
  { value: 'refs', label: '多模态参考' },
]
function inferMode(): H3InputMode {
  if (hasFrames.value && !hasRefs.value) return 'frames'
  if (hasRefs.value) return 'refs'
  return 'text'
}
const inputMode = ref<H3InputMode>(inferMode())

watch(() => draft.value, () => {
  localError.value = ''
  inputMode.value = inferMode()
})
watch([hasFrames, hasRefs], ([frames, refs]) => {
  if (frames && !refs) inputMode.value = 'frames'
  else if (refs && !frames) inputMode.value = 'refs'
})

function switchInputMode(next: string | number) {
  const mode = String(next) as H3InputMode
  inputMode.value = mode
  localError.value = ''
  if (mode === 'text') {
    draft.value.firstFrame = ''
    draft.value.lastFrame = ''
    draft.value.localFirstFrame = null
    draft.value.localLastFrame = null
    draft.value.referenceImages = []
    draft.value.referenceVideos = []
    draft.value.referenceAudios = []
    draft.value.localImages = []
    draft.value.localVideos = []
    draft.value.localAudios = []
  } else if (mode === 'frames') {
    draft.value.referenceImages = []
    draft.value.referenceVideos = []
    draft.value.referenceAudios = []
    draft.value.localImages = []
    draft.value.localVideos = []
    draft.value.localAudios = []
  } else if (mode === 'refs') {
    draft.value.firstFrame = ''
    draft.value.lastFrame = ''
    draft.value.localFirstFrame = null
    draft.value.localLastFrame = null
  }
}

function addUrl(kind: VideoMediaCategory) {
  localError.value = ''
  const source = kind === 'image' ? imgInput : kind === 'video' ? vidInput : audInput
  const val = source.value.trim()
  if (!val) return
  const key = kind === 'image' ? 'referenceImages' : kind === 'video' ? 'referenceVideos' : 'referenceAudios'
  const count = kind === 'image' ? imgCount.value : kind === 'video' ? vidCount.value : audCount.value
  const max = kind === 'image' ? 9 : 3
  if (count >= max || totalRefs.value >= 12) return
  draft.value[key] = [...draft.value[key], val]
  source.value = ''
}

function removeUrl(kind: VideoMediaCategory, idx: number) {
  const key = kind === 'image' ? 'referenceImages' : kind === 'video' ? 'referenceVideos' : 'referenceAudios'
  draft.value[key] = draft.value[key].filter((_, i) => i !== idx)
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
      draft.value.localFirstFrame = entry
      draft.value.firstFrame = ''
    } else {
      draft.value.localLastFrame = entry
      draft.value.lastFrame = ''
    }
  } catch (err: any) {
    localError.value = String(err?.message || err)
  }
}

function onPickRefFiles(kind: VideoMediaCategory, event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  localError.value = ''
  const key = kind === 'image' ? 'localImages' : kind === 'video' ? 'localVideos' : 'localAudios'
  const max = kind === 'image' ? 9 : 3
  const nextList = [...draft.value[key]]
  let curKindCount = kind === 'image' ? imgCount.value : kind === 'video' ? vidCount.value : audCount.value
  let curTotal = totalRefs.value
  try {
    for (const file of files) {
      if (curKindCount >= max || curTotal >= 12) break
      nextList.push(createVideoLocalFile(file, kind))
      curKindCount += 1
      curTotal += 1
    }
    draft.value[key] = nextList
  } catch (err: any) {
    localError.value = String(err?.message || err)
  }
}

function removeLocalRef(kind: VideoMediaCategory, id: string) {
  const key = kind === 'image' ? 'localImages' : kind === 'video' ? 'localVideos' : 'localAudios'
  draft.value[key] = draft.value[key].filter((item) => item.id !== id)
}
</script>

<template>
  <div class="ka-field">
    <div class="ka-label"><span>创作模式</span></div>
    <SegmentedTabs
      :model-value="inputMode"
      :options="h3ModeOptions"
      variant="capsule"
      size="sm"
      block
      aria-label="MiniMax-H3 创作模式"
      @update:model-value="switchInputMode"
    />
  </div>

  <div v-if="inputMode === 'frames'" class="ka-field">
    <div class="ka-label">
      <span>首尾帧控制</span>
      <small style="font-weight: 400; color: var(--st-text-3)">支持公网链接或本地上传</small>
    </div>
    <input ref="firstFrameInputEl" type="file" :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickFrameFile('first', $event)" />
    <input ref="lastFrameInputEl" type="file" :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickFrameFile('last', $event)" />

    <div style="display: grid; gap: 6px">
      <div v-if="draft.localFirstFrame" style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11.5px">
        <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">首帧 · 本地：{{ draft.localFirstFrame.name }} ({{ formatVideoMediaSize(draft.localFirstFrame.size) }})</span>
        <button type="button" class="ka-link" aria-label="清除本地首帧" @click="draft.localFirstFrame = null">
          <Icon icon="lucide:x" width="12" height="12" />
        </button>
      </div>
      <div v-else style="display: flex; gap: 6px">
        <input
          v-model="draft.firstFrame"
          type="url"
          class="ka-input"
          style="height: 30px; font-size: 12px"
          :disabled="hasRefs"
          placeholder="首帧图片 URL (https://...)"
        />
        <button type="button" class="ka-btn" style="height: 30px; padding: 0 10px; font-size: 12px; flex-shrink: 0" :disabled="hasRefs" @click="firstFrameInputEl?.click()">
          本地上传
        </button>
      </div>

      <div v-if="draft.localLastFrame" style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11.5px">
        <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">尾帧 · 本地：{{ draft.localLastFrame.name }} ({{ formatVideoMediaSize(draft.localLastFrame.size) }})</span>
        <button type="button" class="ka-link" aria-label="清除本地尾帧" @click="draft.localLastFrame = null">
          <Icon icon="lucide:x" width="12" height="12" />
        </button>
      </div>
      <div v-else style="display: flex; gap: 6px">
        <input
          v-model="draft.lastFrame"
          type="url"
          class="ka-input"
          style="height: 30px; font-size: 12px"
          :disabled="hasRefs"
          placeholder="尾帧图片 URL (https://...)"
        />
        <button type="button" class="ka-btn" style="height: 30px; padding: 0 10px; font-size: 12px; flex-shrink: 0" :disabled="hasRefs" @click="lastFrameInputEl?.click()">
          本地上传
        </button>
      </div>
    </div>
  </div>

  <div v-if="inputMode === 'refs'" class="ka-field">
    <div class="ka-label">
      <span>多模态参考素材</span>
      <small style="font-weight: 400; color: var(--st-text-3)">总计 {{ totalRefs }}/12 · 链接或本地上传</small>
    </div>
    <input ref="imgFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.image" style="display: none" @change="onPickRefFiles('image', $event)" />
    <input ref="vidFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.video" style="display: none" @change="onPickRefFiles('video', $event)" />
    <input ref="audFileInputEl" type="file" multiple :accept="VIDEO_MEDIA_ACCEPT.audio" style="display: none" @change="onPickRefFiles('audio', $event)" />

    <div style="display: grid; gap: 6px">
      <div style="display: flex; gap: 6px">
        <input
          v-model="imgInput"
          type="url"
          class="ka-input"
          style="height: 30px; font-size: 12px"
          :disabled="hasFrames || imgCount >= 9 || totalRefs >= 12"
          placeholder="参考图片 URL（最多 9 张）"
          @keydown.enter.prevent="addUrl('image')"
        />
        <button
          type="button"
          class="ka-btn"
          style="height: 30px; padding: 0 9px; font-size: 12px; flex-shrink: 0"
          :disabled="hasFrames || !imgInput.trim() || imgCount >= 9 || totalRefs >= 12"
          @click="addUrl('image')"
        >
          添加
        </button>
        <button
          type="button"
          class="ka-btn"
          style="height: 30px; padding: 0 9px; font-size: 12px; flex-shrink: 0"
          :disabled="hasFrames || imgCount >= 9 || totalRefs >= 12"
          @click="imgFileInputEl?.click()"
        >
          本地 ({{ imgCount }}/9)
        </button>
      </div>
      <div v-if="draft.referenceImages.length || draft.localImages.length" style="display: grid; gap: 4px">
        <div
          v-for="(u, i) in draft.referenceImages"
          :key="`h3-img-${i}`"
          style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
        >
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">图{{ i + 1 }}: {{ u }}</span>
          <button type="button" class="ka-link" aria-label="删除参考图" @click="removeUrl('image', i)">
            <Icon icon="lucide:x" width="12" height="12" />
          </button>
        </div>
        <div
          v-for="item in draft.localImages"
          :key="item.id"
          style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
        >
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">本地图 · {{ item.name }} ({{ formatVideoMediaSize(item.size) }})</span>
          <button type="button" class="ka-link" aria-label="删除本地参考图" @click="removeLocalRef('image', item.id)">
            <Icon icon="lucide:x" width="12" height="12" />
          </button>
        </div>
      </div>

      <div style="display: flex; gap: 6px">
        <input
          v-model="vidInput"
          type="url"
          class="ka-input"
          style="height: 30px; font-size: 12px"
          :disabled="hasFrames || vidCount >= 3 || totalRefs >= 12"
          placeholder="参考视频 URL（最多 3 段）"
          @keydown.enter.prevent="addUrl('video')"
        />
        <button
          type="button"
          class="ka-btn"
          style="height: 30px; padding: 0 9px; font-size: 12px; flex-shrink: 0"
          :disabled="hasFrames || !vidInput.trim() || vidCount >= 3 || totalRefs >= 12"
          @click="addUrl('video')"
        >
          添加
        </button>
        <button
          type="button"
          class="ka-btn"
          style="height: 30px; padding: 0 9px; font-size: 12px; flex-shrink: 0"
          :disabled="hasFrames || vidCount >= 3 || totalRefs >= 12"
          @click="vidFileInputEl?.click()"
        >
          本地 ({{ vidCount }}/3)
        </button>
      </div>
      <div v-if="draft.referenceVideos.length || draft.localVideos.length" style="display: grid; gap: 4px">
        <div
          v-for="(u, i) in draft.referenceVideos"
          :key="`h3-vid-${i}`"
          style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
        >
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">视频{{ i + 1 }}: {{ u }}</span>
          <button type="button" class="ka-link" aria-label="删除参考视频" @click="removeUrl('video', i)">
            <Icon icon="lucide:x" width="12" height="12" />
          </button>
        </div>
        <div
          v-for="item in draft.localVideos"
          :key="item.id"
          style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
        >
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">本地视频 · {{ item.name }} ({{ formatVideoMediaSize(item.size) }})</span>
          <button type="button" class="ka-link" aria-label="删除本地参考视频" @click="removeLocalRef('video', item.id)">
            <Icon icon="lucide:x" width="12" height="12" />
          </button>
        </div>
      </div>

      <div style="display: flex; gap: 6px">
        <input
          v-model="audInput"
          type="url"
          class="ka-input"
          style="height: 30px; font-size: 12px"
          :disabled="hasFrames || !canAddAudio || audCount >= 3 || totalRefs >= 12"
          :placeholder="canAddAudio ? '参考音频 URL（最多 3 段）' : '需先添加至少 1 张图或 1 段视频'"
          @keydown.enter.prevent="addUrl('audio')"
        />
        <button
          type="button"
          class="ka-btn"
          style="height: 30px; padding: 0 9px; font-size: 12px; flex-shrink: 0"
          :disabled="hasFrames || !canAddAudio || !audInput.trim() || audCount >= 3 || totalRefs >= 12"
          @click="addUrl('audio')"
        >
          添加
        </button>
        <button
          type="button"
          class="ka-btn"
          style="height: 30px; padding: 0 9px; font-size: 12px; flex-shrink: 0"
          :disabled="hasFrames || !canAddAudio || audCount >= 3 || totalRefs >= 12"
          @click="audFileInputEl?.click()"
        >
          本地 ({{ audCount }}/3)
        </button>
      </div>
      <div v-if="draft.referenceAudios.length || draft.localAudios.length" style="display: grid; gap: 4px">
        <div
          v-for="(u, i) in draft.referenceAudios"
          :key="`h3-aud-${i}`"
          style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
        >
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">音频{{ i + 1 }}: {{ u }}</span>
          <button type="button" class="ka-link" aria-label="删除参考音频" @click="removeUrl('audio', i)">
            <Icon icon="lucide:x" width="12" height="12" />
          </button>
        </div>
        <div
          v-for="item in draft.localAudios"
          :key="item.id"
          style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; border-radius: 7px; background: var(--st-bg); font-size: 11px"
        >
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">本地音频 · {{ item.name }} ({{ formatVideoMediaSize(item.size) }})</span>
          <button type="button" class="ka-link" aria-label="删除本地参考音频" @click="removeLocalRef('audio', item.id)">
            <Icon icon="lucide:x" width="12" height="12" />
          </button>
        </div>
      </div>
    </div>
    <small v-if="localError" role="alert" style="color: var(--st-danger)">{{ localError }}</small>
  </div>

  <div class="ka-field">
    <div class="ka-label">
      <span>高级控制选项</span>
    </div>
    <div style="display: flex; flex-wrap: wrap; gap: 10px; font-size: 12px">
      <label style="display: inline-flex; align-items: center; gap: 5px; cursor: pointer">
        <input v-model="draft.useContextIr" type="checkbox" />
        <span>use_context_ir（限 4–15s）</span>
      </label>
      <label style="display: inline-flex; align-items: center; gap: 5px; cursor: pointer">
        <input v-model="draft.muteAudio" type="checkbox" />
        <span>静音 (mute_audio)</span>
      </label>
      <label style="display: inline-flex; align-items: center; gap: 5px; cursor: pointer">
        <input v-model="draft.aigcWatermark" type="checkbox" />
        <span>AIGC 水印</span>
      </label>
    </div>
    <input
      v-if="draft.useContextIr"
      v-model="draft.skillId"
      type="text"
      class="ka-input"
      style="margin-top: 6px; height: 30px; font-size: 12px"
      placeholder="可选 skill_id（需开启 use_context_ir）"
    />
  </div>
</template>
