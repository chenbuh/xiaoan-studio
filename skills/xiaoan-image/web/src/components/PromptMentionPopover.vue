<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'

export type MentionAssetItem = {
  key: string
  modality: 'image' | 'video' | 'audio'
  index: number
  tag: string
  shortBadge: string
  name: string
  previewUrl?: string
  roleHint?: string
}

type QuickActionRow = {
  id: string
  label: string
  subLabel: string
  icon: string
  action: 'upload-image' | 'pick-image' | 'upload-video' | 'pick-video' | 'upload-audio'
}

const props = withDefaults(defineProps<{
  modelValue: string
  placeholder?: string
  items: MentionAssetItem[]
  imageCount?: number
  videoCount?: number
  audioCount?: number
  canUploadImage?: boolean
  canPickGalleryImage?: boolean
  canUploadVideo?: boolean
  canPickGalleryVideo?: boolean
  canUploadAudio?: boolean
  syntaxMode?: 'at' | 'minimax'
}>(), {
  placeholder: '',
  imageCount: 0,
  videoCount: 0,
  audioCount: 0,
  canUploadImage: true,
  canPickGalleryImage: false,
  canUploadVideo: false,
  canPickGalleryVideo: false,
  canUploadAudio: false,
  syntaxMode: 'at',
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
  (e: 'submit'): void
  (e: 'request-upload-image', insertAtOffset: number): void
  (e: 'request-pick-gallery-image', insertAtOffset: number): void
  (e: 'request-upload-video', insertAtOffset: number): void
  (e: 'request-pick-gallery-video', insertAtOffset: number): void
  (e: 'request-upload-audio', insertAtOffset: number): void
  (e: 'highlight-asset', key: string): void
}>()

const rootEl = ref<HTMLElement | null>(null)
const textareaEl = ref<HTMLTextAreaElement | null>(null)
const menuOpen = ref(false)
const activeQuery = ref('')
const mentionRange = ref<{ start: number; end: number } | null>(null)
const activeRowIdx = ref(0)

const nextImageTag = computed(() => {
  const n = (props.imageCount || 0) + 1
  return props.syntaxMode === 'minimax' ? `<Picture ${n}>` : `@图${n}`
})

const nextVideoTag = computed(() => `@视频${(props.videoCount || 0) + 1}`)
const nextAudioTag = computed(() => {
  const n = (props.audioCount || 0) + 1
  return props.syntaxMode === 'minimax' ? `<Audio ${n}>` : `@音频${n}`
})

const filteredAssets = computed<MentionAssetItem[]>(() => {
  const q = activeQuery.value.trim().toLowerCase()
  if (!q) return props.items
  return props.items.filter((item) => (
    item.tag.toLowerCase().includes(q)
    || item.shortBadge.toLowerCase().includes(q)
    || item.name.toLowerCase().includes(q)
    || String(item.index) === q
  ))
})

const quickActions = computed<QuickActionRow[]>(() => {
  const rows: QuickActionRow[] = []
  const q = activeQuery.value.trim().toLowerCase()
  const matchImg = !q || '图片'.includes(q) || 'picture'.includes(q)
  const matchVid = !q || '视频'.includes(q) || 'video'.includes(q)
  const matchAud = !q || '音频'.includes(q) || 'audio'.includes(q)

  if (props.canUploadImage && matchImg) {
    rows.push({
      id: 'act-up-img',
      label: `上传本地图片并插入 ${nextImageTag.value}`,
      subLabel: '多选文件严格按列表顺序编号',
      icon: 'lucide:upload',
      action: 'upload-image',
    })
  }
  if (props.canPickGalleryImage && matchImg) {
    rows.push({
      id: 'act-pick-img',
      label: `从作品库选图并插入 ${nextImageTag.value}`,
      subLabel: '支持当前夹 / 星标 / 全部文件夹',
      icon: 'lucide:image-plus',
      action: 'pick-image',
    })
  }
  if (props.canUploadVideo && matchVid) {
    rows.push({
      id: 'act-up-vid',
      label: `上传参考视频并插入 ${nextVideoTag.value}`,
      subLabel: '支持 MP4 / MOV / WebM',
      icon: 'lucide:video',
      action: 'upload-video',
    })
  }
  if (props.canPickGalleryVideo && matchVid) {
    rows.push({
      id: 'act-pick-vid',
      label: `从作品库选视频并插入 ${nextVideoTag.value}`,
      subLabel: '引用已生成样片作为参考',
      icon: 'lucide:film',
      action: 'pick-video',
    })
  }
  if (props.canUploadAudio && matchAud) {
    rows.push({
      id: 'act-up-aud',
      label: `上传参考音频并插入 ${nextAudioTag.value}`,
      subLabel: '支持 MP3 / WAV / M4A',
      icon: 'lucide:music',
      action: 'upload-audio',
    })
  }
  return rows
})

const totalRows = computed(() => filteredAssets.value.length + quickActions.value.length)

watch(totalRows, (cnt) => {
  if (activeRowIdx.value >= cnt) activeRowIdx.value = Math.max(0, cnt - 1)
})

export type ParsedPromptBinding = {
  token: string
  modality: 'image' | 'video' | 'audio'
  index: number
  matched?: MentionAssetItem
}

const detectedBindings = computed<ParsedPromptBinding[]>(() => {
  const text = String(props.modelValue || '')
  if (!text) return []
  const seen = new Set<string>()
  const out: ParsedPromptBinding[] = []

  const pushHit = (token: string, modality: 'image' | 'video' | 'audio', index: number) => {
    if (!Number.isInteger(index) || index < 1 || index > 50) return
    const dedupKey = `${modality}:${index}`
    if (seen.has(dedupKey)) return
    seen.add(dedupKey)
    const matched = props.items.find((it) => it.modality === modality && it.index === index)
    out.push({ token, modality, index, matched })
  }

  for (const m of text.matchAll(/@图(\d+)/g)) {
    pushHit(m[0], 'image', Number(m[1]))
  }
  for (const m of text.matchAll(/<Picture\s+(\d+)>/gi)) {
    pushHit(m[0], 'image', Number(m[1]))
  }
  for (const m of text.matchAll(/@视频(\d+)/g)) {
    pushHit(m[0], 'video', Number(m[1]))
  }
  for (const m of text.matchAll(/@音频(\d+)/g)) {
    pushHit(m[0], 'audio', Number(m[1]))
  }
  for (const m of text.matchAll(/<Audio\s+(\d+)>/gi)) {
    pushHit(m[0], 'audio', Number(m[1]))
  }
  return out
})

function detectMentionAtCursor(val: string, cursor: number) {
  const before = val.slice(0, cursor)
  const match = before.match(/@([图视音频A-Za-z0-9_-]{0,12})$/)
  if (!match) {
    menuOpen.value = false
    mentionRange.value = null
    activeQuery.value = ''
    return
  }
  const token = match[0]
  const start = cursor - token.length
  // Avoid triggering inside email-like ASCII tokens e.g. foo@bar
  if (start > 0 && /[A-Za-z0-9_]/.test(val[start - 1])) {
    menuOpen.value = false
    mentionRange.value = null
    return
  }
  mentionRange.value = { start, end: cursor }
  activeQuery.value = match[1] || ''
  activeRowIdx.value = 0
  menuOpen.value = true
}

function onInput(ev: Event) {
  const el = ev.target as HTMLTextAreaElement
  const val = el.value
  emit('update:modelValue', val)
  detectMentionAtCursor(val, el.selectionStart ?? val.length)
}

function onClickOrKeyup() {
  const el = textareaEl.value
  if (!el) return
  if (menuOpen.value) {
    detectMentionAtCursor(el.value, el.selectionStart ?? el.value.length)
  }
}

function insertTagText(tag: string) {
  const el = textareaEl.value
  const current = String(props.modelValue || '')
  const range = mentionRange.value || {
    start: el?.selectionStart ?? current.length,
    end: el?.selectionEnd ?? current.length,
  }
  const before = current.slice(0, range.start)
  const after = current.slice(range.end)
  const needsTrailingSpace = tag.startsWith('<') && (!after || !/^\s/.test(after))
  const inserted = `${tag}${needsTrailingSpace ? ' ' : ''}`
  const nextVal = `${before}${inserted}${after}`
  const nextCursor = before.length + inserted.length
  menuOpen.value = false
  mentionRange.value = null
  activeQuery.value = ''
  emit('update:modelValue', nextVal)
  void nextTick(() => {
    if (textareaEl.value) {
      textareaEl.value.focus()
      textareaEl.value.setSelectionRange(nextCursor, nextCursor)
    }
  })
}

function triggerQuickAction(act: QuickActionRow['action']) {
  const el = textareaEl.value
  let current = String(props.modelValue || '')
  let insertOffset = el?.selectionStart ?? current.length
  // Strip trailing '@' query if triggered via typing '@'
  if (mentionRange.value) {
    const before = current.slice(0, mentionRange.value.start)
    const after = current.slice(mentionRange.value.end)
    current = `${before}${after}`
    insertOffset = before.length
    emit('update:modelValue', current)
  }
  menuOpen.value = false
  mentionRange.value = null
  activeQuery.value = ''
  if (act === 'upload-image') emit('request-upload-image', insertOffset)
  else if (act === 'pick-image') emit('request-pick-gallery-image', insertOffset)
  else if (act === 'upload-video') emit('request-upload-video', insertOffset)
  else if (act === 'pick-video') emit('request-pick-gallery-video', insertOffset)
  else if (act === 'upload-audio') emit('request-upload-audio', insertOffset)
}

function selectRowByIndex(idx: number) {
  const assets = filteredAssets.value
  if (idx >= 0 && idx < assets.length) {
    insertTagText(assets[idx].tag)
    return
  }
  const actIdx = idx - assets.length
  const acts = quickActions.value
  if (actIdx >= 0 && actIdx < acts.length) {
    triggerQuickAction(acts[actIdx].action)
  }
}

function onKeydown(ev: KeyboardEvent) {
  if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') {
    ev.preventDefault()
    menuOpen.value = false
    emit('submit')
    return
  }
  if (!menuOpen.value || totalRows.value === 0) return

  if (ev.key === 'ArrowDown') {
    ev.preventDefault()
    activeRowIdx.value = (activeRowIdx.value + 1) % totalRows.value
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault()
    activeRowIdx.value = (activeRowIdx.value - 1 + totalRows.value) % totalRows.value
  } else if (ev.key === 'Enter' || ev.key === 'Tab') {
    ev.preventDefault()
    selectRowByIndex(activeRowIdx.value)
  } else if (ev.key === 'Escape') {
    ev.preventDefault()
    menuOpen.value = false
  }
}

function openMenuAtCursor() {
  const el = textareaEl.value
  const current = String(props.modelValue || '')
  const pos = el?.selectionStart ?? current.length
  mentionRange.value = { start: pos, end: pos }
  activeQuery.value = ''
  activeRowIdx.value = 0
  menuOpen.value = true
  void nextTick(() => el?.focus())
}

function insertExternalTagAtCursor(tag: string, explicitOffset?: number | null) {
  const el = textareaEl.value
  const current = String(props.modelValue || '')
  const pos = (typeof explicitOffset === 'number' && explicitOffset >= 0 && explicitOffset <= current.length)
    ? explicitOffset
    : (el?.selectionStart ?? current.length)
  mentionRange.value = { start: pos, end: pos }
  insertTagText(tag)
}

function onMissingBindingClick(b: ParsedPromptBinding) {
  const offset = String(props.modelValue || '').length
  if (b.modality === 'video') emit('request-upload-video', offset)
  else if (b.modality === 'audio') emit('request-upload-audio', offset)
  else emit('request-upload-image', offset)
}

function onDocPointerDown(ev: MouseEvent) {
  if (!menuOpen.value) return
  if (rootEl.value && !rootEl.value.contains(ev.target as Node)) {
    menuOpen.value = false
  }
}

onMounted(() => {
  document.addEventListener('mousedown', onDocPointerDown)
})

onBeforeUnmount(() => {
  document.removeEventListener('mousedown', onDocPointerDown)
})

defineExpose({
  openMenuAtCursor,
  insertExternalTagAtCursor,
  focus: () => textareaEl.value?.focus(),
})
</script>

<template>
  <div ref="rootEl" class="ka-mention-wrap">
    <div style="position: relative; display: flex; flex-direction: column">
      <textarea
        ref="textareaEl"
        :value="modelValue"
        class="ka-textarea"
        :placeholder="placeholder"
        @input="onInput"
        @keydown="onKeydown"
        @keyup="onClickOrKeyup"
        @click="onClickOrKeyup"
      ></textarea>

      <!-- Floating @ Mention Autocomplete Popover -->
      <div v-if="menuOpen && totalRows > 0" class="ka-mention-popover" role="listbox" aria-label="引用参考素材">
      <div class="ka-mention-head">
        <span>选择或上传要引用的参考素材</span>
        <small>↑↓ 切换 / Enter 插入</small>
      </div>

      <div class="ka-mention-list">
        <button
          v-for="(item, idx) in filteredAssets"
          :key="item.key"
          type="button"
          class="ka-mention-row"
          :class="{ active: activeRowIdx === idx }"
          @mouseenter="activeRowIdx = idx; emit('highlight-asset', item.key)"
          @mousedown.prevent="insertTagText(item.tag)"
        >
          <span class="ka-mention-thumb">
            <img v-if="item.modality === 'image' && item.previewUrl" :src="item.previewUrl" alt="" />
            <video
              v-else-if="item.modality === 'video' && item.previewUrl"
              :src="item.previewUrl"
              muted
              playsinline
              preload="metadata"
            ></video>
            <Icon
              v-else
              :icon="item.modality === 'video' ? 'lucide:film' : item.modality === 'audio' ? 'lucide:music' : 'lucide:image'"
              width="15"
              height="15"
            />
          </span>
          <span class="ka-mention-meta">
            <span class="ka-mention-title-line">
              <strong class="ka-mention-tag">{{ item.tag }}</strong>
              <span v-if="item.roleHint" class="ka-mention-role">{{ item.roleHint }}</span>
            </span>
            <span class="ka-mention-filename">{{ item.name }}</span>
          </span>
          <span class="ka-mention-order">顺位 #{{ item.index }}</span>
        </button>

        <div v-if="filteredAssets.length && quickActions.length" class="ka-mention-divider"></div>

        <button
          v-for="(act, aIdx) in quickActions"
          :key="act.id"
          type="button"
          class="ka-mention-row is-action"
          :class="{ active: activeRowIdx === filteredAssets.length + aIdx }"
          @mouseenter="activeRowIdx = filteredAssets.length + aIdx"
          @mousedown.prevent="triggerQuickAction(act.action)"
        >
          <span class="ka-mention-thumb is-icon">
            <Icon :icon="act.icon" width="15" height="15" />
          </span>
          <span class="ka-mention-meta">
            <strong class="ka-mention-action-title">{{ act.label }}</strong>
            <span class="ka-mention-filename">{{ act.subLabel }}</span>
          </span>
        </button>
      </div>
    </div>
    </div>

    <!-- Live Prompt-to-Asset Verification Strip (Prevents Wrong Order / Missing Ref!) -->
    <div v-if="detectedBindings.length" class="ka-mention-bindings" aria-label="提示词已绑定的素材顺位核对">
      <template v-for="b in detectedBindings" :key="`${b.modality}-${b.index}`">
        <button
          v-if="b.matched"
          type="button"
          class="ka-binding-chip is-matched"
          :title="`已绑定第 ${b.index} 个素材：${b.matched.name}（点击在下方高亮定位）`"
          @mouseenter="emit('highlight-asset', b.matched.key)"
          @click="emit('highlight-asset', b.matched.key)"
        >
          <span class="ka-binding-mini">
            <img v-if="b.modality === 'image' && b.matched.previewUrl" :src="b.matched.previewUrl" alt="" />
            <video
              v-else-if="b.modality === 'video' && b.matched.previewUrl"
              :src="b.matched.previewUrl"
              muted
              playsinline
              preload="metadata"
            ></video>
            <Icon v-else :icon="b.modality === 'video' ? 'lucide:film' : 'lucide:music'" width="11" height="11" />
          </span>
          <strong>{{ b.token }}</strong>
          <span class="ka-binding-name">{{ b.matched.name }}</span>
        </button>

        <button
          v-else
          type="button"
          class="ka-binding-chip is-missing"
          :title="`提示词引用了 ${b.token}，但尚未上传第 ${b.index} 个素材，点击立即补传`"
          @click="onMissingBindingClick(b)"
        >
          <Icon icon="lucide:triangle-alert" width="12" height="12" />
          <strong>{{ b.token }} 未上传</strong>
          <span>点此补传</span>
        </button>
      </template>
    </div>
  </div>
</template>
