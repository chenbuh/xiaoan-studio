<template>
  <Transition name="ka-dialog">
    <div v-if="open" class="ka-backdrop" @mousedown.self="$emit('close')">
      <section class="ka-modal" style="width: min(620px, 94vw); max-height: 90vh; overflow-y: auto" role="dialog" aria-modal="true" :aria-label="editingId ? '编辑提示词模板' : '新建提示词模板'">
        <div class="ka-modal-head" style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px">
          <div>
            <strong style="font-size: 16px">{{ editingId ? '编辑提示词模板' : '新建提示词模板' }}</strong>
            <p style="margin: 3px 0 0; font-size: 12px; color: var(--st-text-3)">保存后可在「提示词模板」中编辑、做同款或导出 JSON。</p>
          </div>
          <button type="button" class="ka-icon-btn" style="width: 30px; height: 30px" @click="$emit('close')">
            <Icon icon="lucide:x" width="15" height="15" />
          </button>
        </div>

        <div style="display: grid; gap: 14px">
          <div class="ka-field">
            <label class="ka-label" for="prompt-edit-title">标题</label>
            <input id="prompt-edit-title" v-model.trim="draft.title" type="text" class="ka-input" maxlength="120" placeholder="例如：电影感胶片人像写真" />
          </div>

          <div class="ka-field-row">
            <div class="ka-field" style="flex: 1; min-width: 0">
              <span class="ka-label">适用类型</span>
              <SegmentedTabs
                :model-value="draft.media_type"
                :options="mediaOptions"
                variant="capsule"
                size="sm"
                block
                @update:model-value="draft.media_type = ($event === 'video' ? 'video' : 'image')"
              />
            </div>
            <div class="ka-field" style="flex: 1; min-width: 0">
              <label class="ka-label" for="prompt-edit-category">分类</label>
              <input id="prompt-edit-category" v-model.trim="draft.category" type="text" class="ka-input" maxlength="60" placeholder="如：人像摄影 / 商业海报" />
            </div>
          </div>

          <div class="ka-picker-scope-bar" style="flex-wrap: wrap">
            <button
              v-for="cat in quickCategories"
              :key="cat"
              type="button"
              class="ka-scope-pill"
              :class="{ active: draft.category === cat }"
              @click="draft.category = cat"
            >
              {{ cat }}
            </button>
          </div>

          <div class="ka-field">
            <label class="ka-label" for="prompt-edit-tags">标签（逗号分隔，可选）</label>
            <input id="prompt-edit-tags" v-model.trim="draft.tagsText" type="text" class="ka-input" placeholder="例如：人像, 胶片风, 黄昏光影" />
          </div>

          <div class="ka-field">
            <div class="ka-label">
              <label for="prompt-edit-body">提示词正文</label>
              <small style="color: var(--st-text-3); font-weight: 400">{{ draft.prompt.length }} 字符</small>
            </div>
            <textarea
              id="prompt-edit-body"
              v-model="draft.prompt"
              class="ka-input"
              rows="6"
              style="min-height: 120px; resize: vertical; line-height: 1.55"
              placeholder="输入完整的中文或英文生图/视频提示词…"
            />
          </div>

          <div class="ka-field">
            <div class="ka-label">
              <span>封面预览图（可选）</span>
              <div style="display: inline-flex; gap: 8px; align-items: center">
                <input ref="fileInputEl" type="file" accept="image/png,image/jpeg,image/webp,image/gif" style="display: none" @change="onCoverPicked" />
                <button type="button" class="ka-link" @click="fileInputEl?.click()">上传本地图片</button>
                <button v-if="previewDisplay" type="button" class="ka-link" @click="clearCover">清除封面</button>
              </div>
            </div>
            <div style="display: flex; gap: 10px; align-items: center">
              <img
                v-if="previewDisplay"
                :src="previewDisplay"
                alt="封面预览"
                style="width: 54px; height: 54px; border-radius: 8px; object-fit: cover; border: 1px solid var(--st-border); flex-shrink: 0"
              />
              <input
                v-model.trim="draft.preview"
                type="text"
                class="ka-input"
                style="flex: 1"
                placeholder="可留空，或粘贴图片直链（也可点右上角上传本地图片）"
                @input="draft.cover_data_url = ''; draft.clear_cover = false"
              />
            </div>
          </div>

          <div class="ka-field-row">
            <div class="ka-field" style="flex: 1; min-width: 0">
              <label class="ka-label" for="prompt-edit-model">推荐模型（可选）</label>
              <input id="prompt-edit-model" v-model.trim="draft.image_model" type="text" class="ka-input" placeholder="如：seedream-5.5 或 sdj-2.5" />
            </div>
            <div class="ka-field" style="flex: 1; min-width: 0">
              <label class="ka-label" for="prompt-edit-ratio">推荐画幅（可选）</label>
              <input id="prompt-edit-ratio" v-model.trim="draft.aspect_ratio" type="text" class="ka-input" placeholder="如：3:4 或 16:9" />
            </div>
          </div>
        </div>

        <div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 18px">
          <button type="button" class="ka-btn" @click="$emit('close')">取消</button>
          <button
            type="button"
            class="ka-btn primary"
            :disabled="saving || !draft.title.trim() || !draft.prompt.trim()"
            @click="submit"
          >
            {{ saving ? '正在保存…' : (editingId ? '保存修改' : '保存为模板') }}
          </button>
        </div>
      </section>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import SegmentedTabs, { type TabOption } from './SegmentedTabs.vue'
import { compressImageFileToDataUrl } from '../utils/imageCompress'

export type PromptEditorInitial = {
  id?: string
  title?: string
  prompt?: string
  media_type?: 'image' | 'video'
  category?: string
  tags?: string[]
  preview?: string
  image_model?: string
  aspect_ratio?: string
}

const props = defineProps<{
  open: boolean
  saving: boolean
  initial: PromptEditorInitial | null
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'save', payload: Record<string, any>): void
}>()

const fileInputEl = ref<HTMLInputElement | null>(null)
const quickCategories = ['人像摄影', '3D 设计', '商业海报', '场景概念', '插画二次元', '平面标志', '视频运镜']
const mediaOptions: TabOption[] = [
  { value: 'image', label: '生图提示词' },
  { value: 'video', label: '视频运镜词' },
]

const draft = reactive({
  id: '',
  title: '',
  prompt: '',
  media_type: 'image' as 'image' | 'video',
  category: '',
  tagsText: '',
  preview: '',
  cover_data_url: '',
  clear_cover: false,
  image_model: '',
  aspect_ratio: '',
})

const editingId = computed(() => Boolean(draft.id))
const previewDisplay = computed(() => draft.cover_data_url || draft.preview)

watch(
  () => [props.open, props.initial] as const,
  ([isOpen, init]) => {
    if (!isOpen) return
    draft.id = String(init?.id || '')
    draft.title = String(init?.title || '')
    draft.prompt = String(init?.prompt || '')
    draft.media_type = init?.media_type === 'video' ? 'video' : 'image'
    draft.category = String(init?.category || '')
    draft.tagsText = Array.isArray(init?.tags) ? init.tags.join(', ') : ''
    draft.preview = String(init?.preview || '')
    draft.cover_data_url = ''
    draft.clear_cover = false
    draft.image_model = String(init?.image_model || '')
    draft.aspect_ratio = String(init?.aspect_ratio || '')
  },
  { immediate: true },
)

async function onCoverPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const result = await compressImageFileToDataUrl(file)
    if (result.startsWith('data:image/')) {
      draft.cover_data_url = result
      draft.clear_cover = false
    }
  } catch {
    // Ignore oversized/invalid file silently or keep previous cover
  }
}

function clearCover() {
  draft.preview = ''
  draft.cover_data_url = ''
  draft.clear_cover = true
}

function submit() {
  if (!draft.title.trim() || !draft.prompt.trim()) return
  emit('save', {
    ...(draft.id ? { id: draft.id } : {}),
    title: draft.title.trim(),
    prompt: draft.prompt.trim(),
    media_type: draft.media_type,
    category: draft.category.trim(),
    tags: draft.tagsText.split(/[,，、]+/).map((s) => s.trim()).filter(Boolean),
    preview: draft.preview.trim(),
    ...(draft.cover_data_url ? { cover_data_url: draft.cover_data_url } : {}),
    ...(draft.clear_cover ? { clear_cover: true } : {}),
    image_model: draft.image_model.trim(),
    aspect_ratio: draft.aspect_ratio.trim(),
  })
}
</script>
