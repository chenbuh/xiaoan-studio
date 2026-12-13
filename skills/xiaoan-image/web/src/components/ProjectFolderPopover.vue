<template>
  <div ref="rootEl" class="ka-hist-pop-wrap ka-folder-pop-wrap">
    <button
      type="button"
      class="ka-hist-trigger ka-folder-trigger"
      :class="{ open: isOpen }"
      title="手动切换或新建当前创作项目文件夹（所有新生成的图片与视频将自动归入此文件夹）"
      @click="toggleOpen"
    >
      <Icon icon="lucide:folder-open" width="13.5" height="13.5" class="ka-hist-trigger-icon" style="color: var(--st-accent, var(--st-text))" />
      <span class="ka-hist-trigger-label">{{ activeFolder?.name || '默认项目' }}</span>
      <span class="ka-hist-count-pill">{{ activeCount }}</span>
      <Icon icon="lucide:chevron-down" width="13" height="13" class="ka-hist-chevron" :class="{ open: isOpen }" />
    </button>

    <Transition name="ka-pop">
      <div
        v-if="isOpen"
        class="ka-hist-panel ka-folder-panel"
        :class="{ 'align-left': align === 'left' }"
        role="dialog"
        aria-label="项目文件夹切换"
      >
        <header class="ka-hist-head">
          <div class="ka-hist-head-left">
            <strong>项目文件夹</strong>
            <span>{{ folders.length }} 个</span>
          </div>
          <div class="ka-hist-head-actions">
            <button
              type="button"
              class="ka-hist-head-btn"
              style="display: inline-flex; align-items: center; gap: 4px; color: var(--st-text)"
              @click="openCreateRow"
            >
              <Icon icon="lucide:folder-plus" width="12.5" height="12.5" />
              <span>新建文件夹</span>
            </button>
          </div>
        </header>

        <div v-if="creating" style="padding: 8px 10px; border-bottom: 1px solid var(--st-border); display: flex; gap: 6px; align-items: center">
          <input
            ref="createInputEl"
            v-model="newNameDraft"
            type="text"
            maxlength="36"
            class="ka-input"
            style="height: 30px; font-size: 12px; flex: 1"
            placeholder="输入项目名称（回车创建）…"
            @keydown.enter.prevent="submitCreate"
            @keydown.esc.prevent="creating = false"
          />
          <button type="button" class="ka-btn sm primary" style="height: 30px; flex-shrink: 0" :disabled="!newNameDraft.trim()" @click="submitCreate">
            创建
          </button>
        </div>

        <div class="ka-hist-list" style="max-height: 300px">
          <div
            v-for="folder in folders"
            :key="folder.id"
            class="ka-hist-row"
            :class="{ active: folder.id === activeProjectId }"
            style="padding: 8px 10px"
            @click="onSelectFolder(folder.id)"
          >
            <span class="ka-hist-wall-icon" style="width: 28px; height: 28px; flex-shrink: 0">
              <Icon :icon="folder.id === activeProjectId ? 'lucide:folder-open' : 'lucide:folder'" width="14" height="14" />
            </span>

            <div class="ka-hist-meta" style="min-width: 0; flex: 1">
              <template v-if="renamingId === folder.id">
                <div style="display: flex; gap: 5px; align-items: center" @click.stop>
                  <input
                    v-model="renameDraft"
                    type="text"
                    maxlength="36"
                    class="ka-input"
                    style="height: 26px; font-size: 12px; padding: 0 8px"
                    @keydown.enter.prevent="submitRename(folder.id)"
                    @keydown.esc.prevent="renamingId = ''"
                  />
                  <button type="button" class="ka-btn sm primary" style="height: 26px; padding: 0 8px; font-size: 11px" @click="submitRename(folder.id)">保存</button>
                </div>
              </template>
              <template v-else>
                <div class="ka-hist-title-row">
                  <span class="ka-hist-item-title">{{ folder.name }}</span>
                  <span v-if="folder.id === activeProjectId" class="ka-hist-tag running">当前</span>
                </div>
                <div class="ka-hist-sub-row">
                  <span>{{ folder.image_count || 0 }} 张图 / {{ folder.video_count || 0 }} 段视频</span>
                </div>
              </template>
            </div>

            <div v-if="renamingId !== folder.id" class="ka-hist-actions" @click.stop>
              <button
                v-if="folder.id !== 'default'"
                type="button"
                class="ka-hist-icon-btn"
                title="重命名文件夹"
                @click="startRename(folder)"
              >
                <Icon icon="lucide:pencil" width="12.5" height="12.5" />
              </button>
              <button
                v-if="folder.id !== 'default'"
                type="button"
                class="ka-hist-icon-btn danger"
                title="移除文件夹（内部作品将自动归回默认项目，不会丢失）"
                @click="$emit('delete', folder)"
              >
                <Icon icon="lucide:trash-2" width="12.5" height="12.5" />
              </button>
              <Icon
                v-if="folder.id === activeProjectId && folder.id === 'default'"
                icon="lucide:check"
                width="13.5"
                height="13.5"
                style="color: var(--st-text); margin-right: 4px"
              />
            </div>
          </div>
        </div>

        <footer style="padding: 7px 12px; border-top: 1px solid var(--st-border); font-size: 11px; color: var(--st-text-3); display: flex; align-items: center; justify-content: space-between; gap: 8px">
          <span>不切换文件夹时，连续生成会自动沉淀在同一文件夹内</span>
        </footer>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

export interface ProjectFolderItem {
  id: string
  name: string
  created_at?: string
  updated_at?: string
  image_count?: number
  video_count?: number
}

const props = withDefaults(defineProps<{
  folders: ProjectFolderItem[]
  activeProjectId: string
  align?: 'left' | 'right'
}>(), {
  align: 'left',
})

const emit = defineEmits<{
  (e: 'select', projectId: string): void
  (e: 'create', name: string): void
  (e: 'rename', payload: { id: string; name: string }): void
  (e: 'delete', folder: ProjectFolderItem): void
}>()

const rootEl = ref<HTMLElement | null>(null)
const createInputEl = ref<HTMLInputElement | null>(null)
const isOpen = ref(false)
const creating = ref(false)
const newNameDraft = ref('')
const renamingId = ref('')
const renameDraft = ref('')

const activeFolder = computed(() => (
  props.folders.find((f) => f.id === props.activeProjectId)
  || props.folders[0]
  || { id: 'default', name: '默认项目', image_count: 0, video_count: 0 }
))

const activeCount = computed(() => (
  (activeFolder.value?.image_count || 0) + (activeFolder.value?.video_count || 0)
))

function toggleOpen() {
  isOpen.value = !isOpen.value
  if (!isOpen.value) {
    creating.value = false
    renamingId.value = ''
  }
}

function openCreateRow() {
  creating.value = !creating.value
  renamingId.value = ''
  if (creating.value) {
    newNameDraft.value = ''
    void nextTick(() => createInputEl.value?.focus())
  }
}

function submitCreate() {
  const name = newNameDraft.value.trim()
  if (!name) return
  emit('create', name)
  newNameDraft.value = ''
  creating.value = false
  isOpen.value = false
}

function onSelectFolder(id: string) {
  if (renamingId.value) return
  emit('select', id)
  isOpen.value = false
}

function startRename(folder: ProjectFolderItem) {
  creating.value = false
  renamingId.value = folder.id
  renameDraft.value = folder.name
}

function submitRename(id: string) {
  const name = renameDraft.value.trim()
  if (name) emit('rename', { id, name })
  renamingId.value = ''
}

function onDocPointerDown(ev: PointerEvent) {
  if (!isOpen.value) return
  const target = ev.target as Node | null
  if (rootEl.value && target && !rootEl.value.contains(target)) {
    isOpen.value = false
    creating.value = false
    renamingId.value = ''
  }
}

onMounted(() => document.addEventListener('pointerdown', onDocPointerDown))
onBeforeUnmount(() => document.removeEventListener('pointerdown', onDocPointerDown))
</script>
