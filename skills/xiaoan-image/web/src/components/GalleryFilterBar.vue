<template>
  <div class="ka-gf">
    <div class="ka-gf-row">
      <span class="ka-gf-label">标签</span>
      <button
        v-for="tag in tagOptions"
        :key="tag.name"
        type="button"
        class="ka-gf-chip"
        :class="{ active: filters.tags.includes(tag.name) }"
        :title="`${tag.name}：${tag.count} 件作品`"
        @click="toggleTag(tag.name)"
      >
        <span class="ka-gf-hash">#</span>{{ tag.name }}
        <span class="ka-gf-count">{{ tag.count }}</span>
      </button>
      <span v-if="!tagOptions.length" class="ka-gf-empty">还没有标签，选中作品后可在下方添加</span>
      <template v-if="tagOptions.length">
        <span class="ka-gf-sep"></span>
        <button
          type="button"
          class="ka-gf-mode"
          :title="filters.tagMode === 'all' ? '当前：必须同时包含所有已选标签' : '当前：包含任一已选标签即可'"
          @click="emit('patch', { tagMode: filters.tagMode === 'all' ? 'any' : 'all' })"
        >
          <Icon :icon="filters.tagMode === 'all' ? 'lucide:filter' : 'lucide:funnel'" width="12" height="12" />
          {{ filters.tagMode === 'all' ? '同时包含' : '任一标签' }}
        </button>
      </template>
    </div>

    <div v-if="modelOptions.length" class="ka-gf-row">
      <span class="ka-gf-label">模型</span>
      <button
        v-for="model in modelOptions"
        :key="model.name"
        type="button"
        class="ka-gf-chip subtle"
        :class="{ active: filters.models.includes(model.name) }"
        @click="toggleModel(model.name)"
      >
        {{ model.name }}
        <span class="ka-gf-count">{{ model.count }}</span>
      </button>
    </div>

    <div class="ka-gf-row">
      <span class="ka-gf-label">时间</span>
      <input
        :value="filters.createdAfter"
        type="date"
        class="ka-gf-date"
        title="起始日期"
        @change="onDateChange('createdAfter', $event)"
      />
      <span class="ka-gf-tilde">~</span>
      <input
        :value="filters.createdBefore"
        type="date"
        class="ka-gf-date"
        title="截止日期"
        @change="onDateChange('createdBefore', $event)"
      />
      <button
        v-if="hasFilters"
        type="button"
        class="ka-gf-reset"
        @click="emit('reset')"
      >
        <Icon icon="lucide:x" width="12" height="12" /> 清空筛选
      </button>
      <span v-if="explain" class="ka-gf-explain" :title="explain.notes?.join(' / ')">
        {{ explain.summary }}
        <b>匹配 {{ explain.matched }} / 扫描 {{ explain.scanned }}</b>
      </span>
    </div>

    <div class="ka-gf-row tags-editor">
      <span class="ka-gf-label">打标签</span>
      <template v-if="selectedIds.length">
        <span class="ka-gf-selected">已选 {{ selectedIds.length }} 件</span>
        <input
          v-model="tagDraft"
          class="ka-gf-input"
          maxlength="20"
          placeholder="输入标签后回车"
          @keyup.enter="applyAdd"
        />
        <button type="button" class="ka-gf-act" :disabled="busy || !tagDraft.trim()" @click="applyAdd">
          <Icon icon="lucide:tag" width="12" height="12" /> 添加
        </button>
        <button type="button" class="ka-gf-act subtle" :disabled="busy || !tagDraft.trim()" @click="applyRemove">
          <Icon icon="lucide:tag" width="12" height="12" /> 移除
        </button>
        <span class="ka-gf-hint">也可直接点上方标签进行筛选</span>
      </template>
      <span v-else class="ka-gf-empty">勾选作品后可批量添加或移除标签</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, ref } from 'vue'

export type GalleryFilters = {
  tags: string[]
  tagMode: 'any' | 'all'
  models: string[]
  createdAfter: string
  createdBefore: string
}

type FacetRow = { name: string; count: number }

const props = withDefaults(defineProps<{
  api: (path: string, options?: RequestInit) => Promise<any>
  filters: GalleryFilters
  facets?: { tags?: FacetRow[]; models?: FacetRow[] } | null
  explain?: { summary?: string; matched?: number; scanned?: number; notes?: string[] } | null
  selectedIds?: string[]
  notify?: (kind: 'success' | 'error' | 'info', message: string) => void
}>(), {
  facets: null,
  explain: null,
  selectedIds: () => [],
  notify: undefined,
})

const emit = defineEmits<{
  (e: 'patch', partial: Partial<GalleryFilters>): void
  (e: 'reset'): void
  (e: 'tagged'): void
}>()

const tagDraft = ref('')
const busy = ref(false)

const tagOptions = computed<FacetRow[]>(() => {
  const rows = props.facets?.tags
  if (!Array.isArray(rows)) return []
  return rows.slice(0, 24)
})

const modelOptions = computed<FacetRow[]>(() => {
  const rows = props.facets?.models
  if (!Array.isArray(rows)) return []
  return rows.slice(0, 10)
})

const hasFilters = computed(() => (
  props.filters.tags.length > 0
  || props.filters.models.length > 0
  || Boolean(props.filters.createdAfter)
  || Boolean(props.filters.createdBefore)
))

function toggleTag(name: string) {
  const current = props.filters.tags
  const next = current.includes(name)
    ? current.filter((tag) => tag !== name)
    : [...current, name]
  emit('patch', { tags: next })
}

function toggleModel(name: string) {
  const current = props.filters.models
  const next = current.includes(name)
    ? current.filter((model) => model !== name)
    : [...current, name]
  emit('patch', { models: next })
}

function onDateChange(key: 'createdAfter' | 'createdBefore', event: Event) {
  const target = event.target as HTMLInputElement | null
  const value = String(target?.value || '').trim()
  emit('patch', { [key]: value } as Partial<GalleryFilters>)
}

async function mutateTags(action: 'add' | 'remove') {
  const tag = tagDraft.value.trim()
  if (!tag || !props.selectedIds.length) return
  busy.value = true
  try {
    const result = await props.api('/api/gallery/tags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, ids: props.selectedIds, tags: [tag] }),
    })
    const affected = Number(result?.affected || 0)
    props.notify?.(
      affected > 0 ? 'success' : 'info',
      affected > 0
        ? `已为 ${affected} 件作品${action === 'add' ? '添加' : '移除'}标签「${tag}」`
        : `没有作品发生变化（可能已含该标签）`,
    )
    tagDraft.value = ''
    emit('tagged')
  } catch (error: any) {
    props.notify?.('error', String(error?.message || error || '标签操作失败'))
  } finally {
    busy.value = false
  }
}

function applyAdd() {
  void mutateTags('add')
}

function applyRemove() {
  void mutateTags('remove')
}
</script>

<style scoped>
.ka-gf {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-md);
  background: var(--st-card);
}

.ka-gf-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-height: 24px;
}

.ka-gf-label {
  flex: none;
  width: 46px;
  font-size: 11px;
  color: var(--st-text-3);
}

.ka-gf-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  font-size: 11.5px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ka-gf-chip:hover { background: var(--st-active-soft); color: var(--st-text); }
.ka-gf-chip.active {
  color: var(--st-text);
  background: var(--st-active-soft);
  border-color: var(--st-border-strong);
}
.ka-gf-chip.subtle { font-size: 11px; }

.ka-gf-hash { color: var(--st-text-3); }
.ka-gf-count {
  font-size: 10px;
  color: var(--st-text-3);
  font-variant-numeric: tabular-nums;
}

.ka-gf-sep { width: 1px; height: 14px; background: var(--st-border); margin: 0 3px; }

.ka-gf-mode,
.ka-gf-reset,
.ka-gf-act {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  font-size: 11.5px;
  border-radius: 8px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
  white-space: nowrap;
}

.ka-gf-mode:hover,
.ka-gf-reset:hover,
.ka-gf-act:hover:not(:disabled) { background: var(--st-active-soft); color: var(--st-text); }
.ka-gf-act:disabled { opacity: 0.5; cursor: default; }
.ka-gf-act.subtle { color: var(--st-text-3); }

.ka-gf-date {
  padding: 3px 8px;
  font-size: 11.5px;
  font-family: inherit;
  color: var(--st-text);
  background: var(--st-inset);
  border: 1px solid var(--st-border);
  border-radius: 8px;
  outline: none;
}

.ka-gf-date:focus { border-color: var(--st-border-focus); }
.ka-gf-tilde { color: var(--st-text-3); font-size: 11px; }

.ka-gf-explain {
  font-size: 11px;
  color: var(--st-text-3);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ka-gf-explain b { color: var(--st-text-2); font-weight: 560; }

.ka-gf-selected {
  padding: 2px 8px;
  font-size: 11px;
  border-radius: 999px;
  background: var(--st-ok-soft);
  color: var(--st-ok);
  border: 1px solid var(--st-ok-border);
}

.ka-gf-input {
  flex: 1;
  min-width: 130px;
  max-width: 240px;
  padding: 4px 9px;
  font-size: 11.5px;
  font-family: inherit;
  color: var(--st-text);
  background: var(--st-inset);
  border: 1px solid var(--st-border);
  border-radius: 8px;
  outline: none;
}

.ka-gf-input:focus { border-color: var(--st-border-focus); }

.ka-gf-empty { font-size: 11px; color: var(--st-text-3); }
.ka-gf-hint { font-size: 10.5px; color: var(--st-text-3); opacity: 0.85; }

.ka-gf-row.tags-editor {
  border-top: 1px dashed var(--st-border);
  padding-top: 7px;
}

@media (max-width: 768px) {
  .ka-gf-label { width: auto; }
  .ka-gf-input { max-width: none; }
}
</style>
