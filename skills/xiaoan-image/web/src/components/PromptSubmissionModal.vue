<template>
  <Transition name="ka-dialog">
    <div v-if="open" class="ka-backdrop" @mousedown.self="$emit('close')">
      <section class="ka-modal" style="max-width: 640px" role="dialog" aria-modal="true" aria-label="提示词模板投稿">
        <header class="ka-modal-head">
          <strong style="font-size: 15px">模板投稿与审核进度</strong>
          <button type="button" class="ka-icon-btn" title="关闭" @click="$emit('close')">
            <Icon icon="lucide:x" width="15" height="15" />
          </button>
        </header>

        <div class="ka-modal-tabs-wrap">
          <SegmentedTabs
            :model-value="tab"
            :options="[
              { value: 'submit', label: '投稿模板' },
              { value: 'mine', label: `我的投稿 (${mySubmissions.length})` },
            ]"
            variant="capsule"
            block
            aria-label="投稿功能切换"
            @update:model-value="switchTab(String($event) as 'submit' | 'mine')"
          />
        </div>

        <form v-if="tab === 'submit'" class="ka-modal-main" style="display: grid; gap: 12px" @submit.prevent="submitForm">
          <div style="font-size: 12px; color: var(--st-text-3); padding: 8px 10px; border-radius: 9px; background: var(--st-inset)">
            管理员审核通过后，全站用户可在「提示词模板」中查看并使用你的投稿。投稿封面会独立保存至审核区，不受个人作品到期自动清理影响。
          </div>

          <div class="ka-field-row" style="gap: 10px">
            <label class="ka-field" style="flex: 2">
              <span class="ka-label">标题 *</span>
              <input v-model.trim="draft.title" class="ka-input" required maxlength="80" placeholder="例如：赛博雨夜机甲少女" />
            </label>
            <label class="ka-field" style="flex: 1">
              <span class="ka-label">分类</span>
              <input v-model.trim="draft.category" class="ka-input" maxlength="40" placeholder="如：人像摄影 / 插画" />
            </label>
          </div>

          <label class="ka-field">
            <span class="ka-label">提示词正文 *</span>
            <textarea v-model="draft.prompt" class="ka-input" rows="5" required maxlength="20000" placeholder="填写完整提示词内容…" />
          </label>

          <div class="ka-field-row" style="gap: 10px">
            <label class="ka-field" style="flex: 1">
              <span class="ka-label">推荐模型</span>
              <input v-model.trim="draft.image_model" class="ka-input" placeholder="如：seedream-5.5" />
            </label>
            <label class="ka-field" style="flex: 1">
              <span class="ka-label">推荐画幅</span>
              <input v-model.trim="draft.aspect_ratio" class="ka-input" placeholder="如：16:9 / 3:4" />
            </label>
          </div>

          <label class="ka-field">
            <span class="ka-label">标签（逗号分隔，最多 8 个）</span>
            <input v-model.trim="draft.tagsText" class="ka-input" placeholder="如：写实, 光影, 夜景" />
          </label>

          <div class="ka-field">
            <div class="ka-label">
              <span>示例封面图（可选）</span>
              <div style="display: flex; gap: 8px">
                <button type="button" class="ka-link" @click="coverInputEl?.click()">上传本地图片</button>
                <button v-if="coverPreview || draft.source_asset_id" type="button" class="ka-link" @click="clearCover">清除封面</button>
              </div>
            </div>
            <input ref="coverInputEl" type="file" accept="image/png,image/jpeg,image/webp,image/gif" style="display: none" @change="onPickCover" />
            <div v-if="coverPreview" style="display: flex; align-items: center; gap: 10px; padding: 8px; border-radius: 10px; background: var(--st-inset)">
              <img :src="coverPreview" alt="封面预览" style="width: 64px; height: 64px; object-fit: cover; border-radius: 8px" />
              <span style="font-size: 12px; color: var(--st-text-3)">{{ draft.source_asset_id ? '来自您的图库作品（提交时将独立拷贝至审核暂存区）' : '已选择本地封面图片' }}</span>
            </div>
          </div>

          <p v-if="errorMsg" role="alert" style="margin: 0; font-size: 12px; color: var(--st-danger)">{{ errorMsg }}</p>

          <div class="ka-modal-foot" style="justify-content: flex-end">
            <button type="button" class="ka-btn" @click="$emit('close')">取消</button>
            <button type="submit" class="ka-btn primary" :disabled="submitting">
              <Icon v-if="submitting" icon="lucide:loader-circle" class="spin" width="14" height="14" />
              <span>{{ submitting ? '提交中…' : '提交审核' }}</span>
            </button>
          </div>
        </form>

        <div v-else class="ka-modal-main" style="display: grid; gap: 10px; max-height: 64vh; overflow-y: auto">
          <div v-if="loadingList" style="padding: 20px; text-align: center; font-size: 12.5px; color: var(--st-text-3)">加载中…</div>
          <div v-else-if="!mySubmissions.length" style="padding: 24px; text-align: center; font-size: 12.5px; color: var(--st-text-3)">暂无投稿记录</div>
          <article
            v-for="item in mySubmissions"
            :key="item.id"
            style="display: grid; grid-template-columns: auto 1fr; gap: 12px; padding: 10px; border-radius: 12px; background: var(--st-inset); border: 1px solid var(--st-border)"
          >
            <img
              v-if="item.cover_url"
              :src="item.cover_url"
              alt=""
              style="width: 68px; height: 68px; object-fit: cover; border-radius: 8px; background: var(--st-bg)"
            />
            <div v-else style="width: 68px; height: 68px; border-radius: 8px; background: var(--st-bg); display: grid; place-items: center; color: var(--st-text-3); font-size: 11px">无封面</div>
            <div style="min-width: 0; display: grid; gap: 4px">
              <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
                <strong style="font-size: 13.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ item.title }}</strong>
                <span class="ka-pill" :class="{ ok: item.status === 'approved' }" :style="statusStyle(item.status)">{{ statusLabel(item.status) }}</span>
              </div>
              <p style="margin: 0; font-size: 12px; color: var(--st-text-2); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden">{{ item.prompt }}</p>
              <div v-if="item.review_note" style="font-size: 11.5px; color: var(--st-text-3)">审核备注：{{ item.review_note }}</div>
              <div style="display: flex; align-items: center; justify-content: space-between; font-size: 11px; color: var(--st-text-3); margin-top: 2px">
                <span>{{ formatDate(item.created_at) }}</span>
                <div style="display: flex; gap: 6px">
                  <button v-if="item.status === 'pending'" type="button" class="ka-btn sm danger" @click="withdraw(item.id)">撤回申请</button>
                  <button v-if="item.status === 'rejected'" type="button" class="ka-btn sm" @click="resubmitRejected(item)">修改重提</button>
                </div>
              </div>
            </div>
          </article>
        </div>
      </section>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { reactive, ref, watch } from 'vue'
import SegmentedTabs from './SegmentedTabs.vue'
import { compressImageFileToDataUrl } from '../utils/imageCompress'

export type SubmissionPrefill = {
  title?: string
  prompt?: string
  category?: string
  image_model?: string
  aspect_ratio?: string
  source_asset_id?: string
  preview_url?: string
}

const props = defineProps<{
  open: boolean
  api: (path: string, opts?: RequestInit) => Promise<any>
  initialTab?: 'submit' | 'mine'
  prefill?: SubmissionPrefill | null
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'submitted'): void
}>()

const tab = ref<'submit' | 'mine'>(props.initialTab || 'submit')
const submitting = ref(false)
const loadingList = ref(false)
const errorMsg = ref('')
const coverInputEl = ref<HTMLInputElement | null>(null)
const coverPreview = ref('')
const mySubmissions = ref<any[]>([])

const draft = reactive({
  title: '',
  category: '',
  prompt: '',
  image_model: '',
  aspect_ratio: '',
  tagsText: '',
  cover_data_url: '',
  source_asset_id: '',
})

function applyPrefill() {
  const p = props.prefill || {}
  draft.title = p.title || ''
  draft.category = p.category || ''
  draft.prompt = p.prompt || ''
  draft.image_model = p.image_model || ''
  draft.aspect_ratio = p.aspect_ratio || ''
  draft.tagsText = ''
  draft.cover_data_url = ''
  draft.source_asset_id = p.source_asset_id || ''
  coverPreview.value = p.preview_url || ''
  errorMsg.value = ''
}

watch(() => props.open, (isOpen) => {
  if (!isOpen) return
  tab.value = props.initialTab || 'submit'
  applyPrefill()
  void loadMySubmissions()
}, { immediate: true })

async function loadMySubmissions() {
  loadingList.value = true
  try {
    const res = await props.api('/api/prompts/submissions?mine=1')
    mySubmissions.value = Array.isArray(res?.items) ? res.items : []
  } catch {
    mySubmissions.value = []
  } finally {
    loadingList.value = false
  }
}

function switchTab(next: 'submit' | 'mine') {
  tab.value = next
  if (next === 'mine') void loadMySubmissions()
}

function clearCover() {
  draft.cover_data_url = ''
  draft.source_asset_id = ''
  coverPreview.value = ''
}

async function onPickCover(ev: Event) {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const res = await compressImageFileToDataUrl(file)
    draft.cover_data_url = res
    draft.source_asset_id = ''
    coverPreview.value = res
    errorMsg.value = ''
  } catch (err: any) {
    errorMsg.value = String(err?.message || '封面图片处理失败')
  }
}

async function submitForm() {
  errorMsg.value = ''
  submitting.value = true
  try {
    const tags = draft.tagsText.split(/[,，、]+/).map((s) => s.trim()).filter(Boolean).slice(0, 8)
    await props.api('/api/prompts/submissions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: draft.title,
        category: draft.category,
        prompt: draft.prompt,
        image_model: draft.image_model,
        aspect_ratio: draft.aspect_ratio,
        tags,
        ...(draft.source_asset_id ? { source_asset_id: draft.source_asset_id } : {}),
        ...(draft.cover_data_url ? { cover_data_url: draft.cover_data_url } : {}),
      }),
    })
    emit('submitted')
    tab.value = 'mine'
    await loadMySubmissions()
  } catch (err: any) {
    errorMsg.value = String(err?.message || err)
  } finally {
    submitting.value = false
  }
}

async function withdraw(id: string) {
  try {
    await props.api('/api/prompts/submissions/withdraw', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    })
    await loadMySubmissions()
  } catch (err: any) {
    errorMsg.value = String(err?.message || err)
  }
}

function resubmitRejected(item: any) {
  draft.title = item.title || ''
  draft.category = item.category || ''
  draft.prompt = item.prompt || ''
  draft.image_model = item.image_model || ''
  draft.aspect_ratio = item.aspect_ratio || ''
  draft.tagsText = Array.isArray(item.tags) ? item.tags.join(', ') : ''
  draft.source_asset_id = item.source_asset_id || ''
  draft.cover_data_url = ''
  coverPreview.value = ''
  tab.value = 'submit'
}

function statusLabel(st: string) {
  return ({ pending: '待审核', approved: '已通过', rejected: '已拒绝', withdrawn: '已撤回' } as Record<string, string>)[st] || st
}

function statusStyle(st: string) {
  if (st === 'rejected') return 'background: rgba(239, 68, 68, 0.14); color: var(--st-danger)'
  if (st === 'pending') return 'background: rgba(245, 158, 11, 0.16); color: var(--st-warn)'
  return ''
}

function formatDate(iso: string) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}
</script>
