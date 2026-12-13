<template>
  <div ref="rootEl" class="ka-select-root" :class="[`variant-${variant}`, { open: isOpen, disabled }]">
    <button
      ref="triggerEl"
      type="button"
      class="ka-select-trigger"
      :class="{ active: isOpen, unconfigured }"
      :disabled="disabled"
      :aria-expanded="isOpen"
      aria-haspopup="listbox"
      @click="toggleOpen"
    >
      <span v-if="unconfigured" class="ka-status-dot" style="background: var(--st-warn)"></span>
      <Icon v-else-if="icon" :icon="icon" width="13" height="13" class="ka-select-lead-icon" />
      <span class="ka-select-text">{{ displayLabel }}</span>
      <span v-if="triggerGroupBadge" class="ka-select-trigger-group">{{ triggerGroupBadge }}</span>
      <Icon
        icon="lucide:chevron-down"
        width="13"
        height="13"
        class="ka-select-chevron"
        :class="{ rotated: isOpen }"
      />
    </button>

    <Teleport to="body">
      <Transition name="ka-fade">
        <div
          v-if="isOpen && isMobileSheet"
          class="ka-sheet-backdrop"
          aria-hidden="true"
          @click="close"
        ></div>
      </Transition>

      <Transition :name="isMobileSheet ? 'ka-sheet' : 'ka-pop'">
        <div
          v-if="isOpen"
          ref="menuEl"
          class="ka-select-popover"
          :class="{ 'is-mobile-sheet': isMobileSheet, 'is-split-menu': useSplitColumns, 'is-dragging': sheetDragging }"
          :style="sheetInlineStyle"
          role="listbox"
          @keydown.esc.stop="close"
          @keydown.down.prevent="moveHighlight(1)"
          @keydown.up.prevent="moveHighlight(-1)"
        >
          <!-- Native Mobile Bottom Sheet Handle & Header (Swipe-Down to Dismiss) -->
          <div
            v-if="isMobileSheet"
            class="ka-sheet-top"
            @touchstart.passive="onSheetTouchStart"
            @touchmove="onSheetTouchMove"
            @touchend="onSheetTouchEnd"
            @touchcancel="onSheetTouchEnd"
          >
            <span class="ka-sheet-handle" aria-hidden="true"></span>
            <div class="ka-sheet-head-row">
              <strong>{{ sheetTitle || placeholder }}</strong>
              <button type="button" class="ka-icon-btn" aria-label="关闭" @click="close">
                <Icon icon="lucide:x" width="16" height="16" />
              </button>
            </div>
          </div>

          <div v-if="showSearch" class="ka-select-search">
            <Icon icon="lucide:search" width="14" height="14" style="color: var(--st-text-3); flex-shrink: 0" />
            <input
              ref="searchInputEl"
              v-model="query"
              type="search"
              :placeholder="searchPlaceholder"
              @keydown.enter.prevent="onEnterSearch"
            />
            <button v-if="query" type="button" class="ka-link" @click.stop="query = ''">清除</button>
          </div>

          <!-- Two-Column Split Body (Left Vertical Group Rail + Right Model List) -->
          <div class="ka-select-body" :class="{ split: useSplitColumns }">
            <aside
              v-if="useSplitColumns"
              ref="railEl"
              class="ka-select-rail"
              role="tablist"
              aria-label="密钥分组列表"
            >
              <button
                type="button"
                role="tab"
                class="ka-select-rail-item"
                :class="{ active: activeGroup === 'all' }"
                :aria-selected="activeGroup === 'all'"
                @click.stop="pickGroupFilter('all')"
              >
                <span class="ka-select-rail-label">全部模型</span>
                <span class="ka-select-rail-cnt">{{ options.length }}</span>
              </button>

              <button
                v-for="g in distinctGroups"
                :key="g.key"
                type="button"
                role="tab"
                class="ka-select-rail-item"
                :class="{ active: activeGroup === g.key }"
                :aria-selected="activeGroup === g.key"
                @click.stop="pickGroupFilter(g.key)"
              >
                <span class="ka-select-group-dot"></span>
                <span class="ka-select-rail-label" :title="g.label">{{ g.label }}</span>
                <span class="ka-select-rail-cnt">{{ g.count }}</span>
              </button>
            </aside>

            <div ref="listEl" class="ka-select-list">
              <div v-if="!filteredOptions.length && !customCandidate" class="ka-select-empty">
                <span>{{ emptyText }}</span>
                <button
                  v-if="showEmptyAction"
                  type="button"
                  class="ka-btn sm primary"
                  @click="close(); $emit('empty-action')"
                >
                  {{ emptyActionLabel }}
                </button>
              </div>

              <!-- Grouped Sections (when showing All Groups or Searching across Groups) -->
              <template v-if="hasGroups && (isSearching || activeGroup === 'all' || !useSplitColumns)">
                <div v-for="sec in groupedSections" :key="sec.key" class="ka-select-section">
                  <div v-if="sec.label" class="ka-select-group-head">
                    <span class="ka-select-group-dot"></span>
                    <span class="ka-select-group-name">{{ sec.label }}</span>
                    <span class="ka-select-group-cnt">{{ sec.items.length }}</span>
                  </div>

                  <button
                    v-for="opt in sec.items"
                    :key="String(opt.value)"
                    type="button"
                    role="option"
                    class="ka-select-option"
                    :class="{
                      selected: String(opt.value) === String(modelValue),
                      highlighted: highlightedValue !== null && String(opt.value) === String(highlightedValue),
                    }"
                    :aria-selected="String(opt.value) === String(modelValue)"
                    @mouseenter="highlightedValue = opt.value"
                    @click="selectValue(opt.value)"
                  >
                    <div class="ka-select-opt-main">
                      <span class="ka-select-opt-label">{{ opt.label }}</span>
                      <small v-if="opt.sublabel" class="ka-select-opt-sub">{{ opt.sublabel }}</small>
                    </div>
                    <div class="ka-select-opt-right">
                      <span v-if="opt.badge" class="ka-select-opt-badge">{{ opt.badge }}</span>
                      <Icon
                        v-if="String(opt.value) === String(modelValue)"
                        icon="lucide:check"
                        width="14"
                        height="14"
                        class="ka-select-check"
                      />
                    </div>
                  </button>
                </div>
              </template>

              <!-- Single Selected Group or Flat Options Mode -->
              <template v-else>
                <button
                  v-for="opt in filteredOptions"
                  :key="String(opt.value)"
                  type="button"
                  role="option"
                  class="ka-select-option"
                  :class="{
                    selected: String(opt.value) === String(modelValue),
                    highlighted: highlightedValue !== null && String(opt.value) === String(highlightedValue),
                  }"
                  :aria-selected="String(opt.value) === String(modelValue)"
                  @mouseenter="highlightedValue = opt.value"
                  @click="selectValue(opt.value)"
                >
                  <div class="ka-select-opt-main">
                    <span class="ka-select-opt-label">{{ opt.label }}</span>
                    <small v-if="opt.sublabel" class="ka-select-opt-sub">{{ opt.sublabel }}</small>
                  </div>
                  <div class="ka-select-opt-right">
                    <span v-if="opt.badge" class="ka-select-opt-badge">{{ opt.badge }}</span>
                    <Icon
                      v-if="String(opt.value) === String(modelValue)"
                      icon="lucide:check"
                      width="14"
                      height="14"
                      class="ka-select-check"
                    />
                  </div>
                </button>
              </template>

              <button
                v-if="customCandidate"
                type="button"
                class="ka-select-option"
                @click="selectValue(customCandidate.value)"
              >
                <span class="ka-select-opt-label">{{ customCandidate.display }}</span>
                <Icon icon="lucide:plus" width="14" height="14" />
              </button>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'

export interface SelectOption {
  value: string | number
  label: string
  sublabel?: string
  badge?: string
  group?: string
  groupId?: string
}

interface GroupMeta {
  key: string
  label: string
  count: number
}

interface GroupSection {
  key: string
  label: string
  items: SelectOption[]
}

const props = withDefaults(defineProps<{
  modelValue: string | number
  options: SelectOption[]
  placeholder?: string
  sheetTitle?: string
  variant?: 'field' | 'pill' | 'compact'
  icon?: string
  searchable?: boolean
  allowCustom?: boolean
  unconfigured?: boolean
  disabled?: boolean
  searchPlaceholder?: string
  emptyText?: string
  showEmptyAction?: boolean
  emptyActionLabel?: string
  minMenuWidth?: number
}>(), {
  placeholder: '请选择',
  sheetTitle: '',
  variant: 'field',
  icon: '',
  searchable: undefined,
  allowCustom: false,
  unconfigured: false,
  disabled: false,
  searchPlaceholder: '搜索选项…',
  emptyText: '暂无匹配项',
  showEmptyAction: false,
  emptyActionLabel: '去配置',
  minMenuWidth: 210,
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: any): void
  (e: 'intercept'): void
  (e: 'empty-action'): void
}>()

const rootEl = ref<HTMLElement | null>(null)
const triggerEl = ref<HTMLButtonElement | null>(null)
const menuEl = ref<HTMLElement | null>(null)
const railEl = ref<HTMLElement | null>(null)
const listEl = ref<HTMLElement | null>(null)
const searchInputEl = ref<HTMLInputElement | null>(null)
const isOpen = ref(false)
const isMobileSheet = ref(false)
const query = ref('')
const activeGroup = ref<string>('all')
const highlightedValue = ref<string | number | null>(null)
const sheetDragY = ref(0)
const sheetDragging = ref(false)
let touchStartY = 0
const pos = reactive({ top: 0, left: 0, width: 220, maxHeight: 320, upward: false })

const selectedOption = computed<SelectOption | undefined>(() => {
  const target = String(props.modelValue ?? '')
  const exact = props.options.find((o) => String(o.value) === target)
  if (exact) return exact
  const rawModel = target.includes('::') ? target.slice(target.indexOf('::') + 2) : target
  return rawModel ? props.options.find((o) => o.label === rawModel) : undefined
})

const distinctGroups = computed<GroupMeta[]>(() => {
  const map = new Map<string, GroupMeta>()
  for (const opt of props.options) {
    if (!opt.group) continue
    const key = opt.groupId || opt.group
    const existing = map.get(key)
    if (existing) {
      existing.count += 1
    } else {
      map.set(key, { key, label: opt.group, count: 1 })
    }
  }
  return Array.from(map.values())
})

const hasGroups = computed(() => distinctGroups.value.length > 0)
const showGroupFilter = computed(() => distinctGroups.value.length > 1)
const isSearching = computed(() => query.value.trim().length > 0)
const useSplitColumns = computed(() => showGroupFilter.value && !isSearching.value)

const displayLabel = computed(() => {
  if (props.unconfigured) return props.placeholder || '配置密钥'
  if (selectedOption.value) return selectedOption.value.label
  const raw = String(props.modelValue ?? '')
  if (raw) {
    return raw.includes('::') ? raw.slice(raw.indexOf('::') + 2) : raw
  }
  return props.placeholder
})

const triggerGroupBadge = computed(() => {
  if (props.unconfigured || !selectedOption.value?.group) return ''
  if (props.variant === 'field') return selectedOption.value.group
  if (props.variant === 'pill' && distinctGroups.value.length > 1) return selectedOption.value.group
  return ''
})

const showSearch = computed(() => {
  if (props.searchable !== undefined) return props.searchable
  return props.options.length > 7 || props.allowCustom || showGroupFilter.value
})

const filteredOptions = computed(() => {
  const kw = query.value.trim().toLowerCase()
  const gf = activeGroup.value
  return props.options.filter((o) => {
    // When typing a search query, search across ALL groups globally so nothing is hidden!
    if (!kw && gf !== 'all') {
      const gKey = o.groupId || o.group || ''
      if (gKey !== gf) return false
    }
    if (!kw) return true
    return (
      o.label.toLowerCase().includes(kw)
      || String(o.value).toLowerCase().includes(kw)
      || (o.group && o.group.toLowerCase().includes(kw))
      || (o.sublabel && o.sublabel.toLowerCase().includes(kw))
    )
  })
})

const groupedSections = computed<GroupSection[]>(() => {
  if (!hasGroups.value) return []
  const map = new Map<string, GroupSection>()
  for (const opt of filteredOptions.value) {
    const key = opt.groupId || opt.group || '_ungrouped'
    const label = opt.group || ''
    const sec = map.get(key)
    if (sec) {
      sec.items.push(opt)
    } else {
      map.set(key, { key, label, items: [opt] })
    }
  }
  return Array.from(map.values())
})

const customCandidate = computed<{ value: string; display: string } | null>(() => {
  if (!props.allowCustom) return null
  const trimmed = query.value.trim()
  if (!trimmed) return null
  const lower = trimmed.toLowerCase()
  const activeGroupMeta = activeGroup.value !== 'all'
    ? distinctGroups.value.find((g) => g.key === activeGroup.value)
    : (distinctGroups.value.length === 1 ? distinctGroups.value[0] : undefined)

  if (activeGroupMeta) {
    const existsInGroup = props.options.some((o) => (
      (o.groupId || o.group) === activeGroupMeta.key && o.label.toLowerCase() === lower
    ))
    if (existsInGroup) return null
    return {
      value: `${activeGroupMeta.key}::${trimmed}`,
      display: distinctGroups.value.length > 1
        ? `在「${activeGroupMeta.label}」中使用「${trimmed}」`
        : `使用「${trimmed}」`,
    }
  }

  const existsAny = props.options.some((o) => (
    o.label.toLowerCase() === lower || String(o.value).toLowerCase() === lower
  ))
  if (existsAny) return null
  return { value: trimmed, display: `使用「${trimmed}」` }
})

const popoverStyle = computed(() => ({
  top: `${pos.top}px`,
  left: `${pos.left}px`,
  width: `${pos.width}px`,
  '--ka-menu-max-h': `${pos.maxHeight}px`,
  transformOrigin: pos.upward ? 'bottom center' : 'top center',
}))

const sheetInlineStyle = computed(() => {
  if (!isMobileSheet.value) return popoverStyle.value
  if (sheetDragY.value > 0) {
    return {
      transform: `translateY(${sheetDragY.value}px)`,
      transition: sheetDragging.value ? 'none' : undefined,
    }
  }
  return undefined
})

function onSheetTouchStart(ev: TouchEvent) {
  if (!ev.touches.length) return
  touchStartY = ev.touches[0].clientY
  sheetDragging.value = true
  sheetDragY.value = 0
}

function onSheetTouchMove(ev: TouchEvent) {
  if (!sheetDragging.value || !ev.touches.length) return
  const dy = ev.touches[0].clientY - touchStartY
  if (dy > 0) {
    ev.preventDefault()
    sheetDragY.value = dy
  } else {
    sheetDragY.value = 0
  }
}

function onSheetTouchEnd() {
  if (!sheetDragging.value) return
  const finalDy = sheetDragY.value
  sheetDragging.value = false
  sheetDragY.value = 0
  if (finalDy > 68) close()
}

function moveHighlight(delta: number) {
  const opts = filteredOptions.value
  if (!opts.length) return
  const curIdx = highlightedValue.value !== null
    ? opts.findIndex((o) => String(o.value) === String(highlightedValue.value))
    : opts.findIndex((o) => String(o.value) === String(props.modelValue))
  const nextIdx = curIdx < 0
    ? (delta > 0 ? 0 : opts.length - 1)
    : (curIdx + delta + opts.length) % opts.length
  highlightedValue.value = opts[nextIdx].value
  void nextTick(() => {
    const el = listEl.value?.querySelector<HTMLElement>('.ka-select-option.highlighted')
    el?.scrollIntoView({ block: 'nearest' })
  })
}

function checkMobileViewport() {
  isMobileSheet.value = typeof window !== 'undefined' && window.innerWidth <= 768
}

function updatePosition() {
  checkMobileViewport()
  if (isMobileSheet.value) return
  const btn = triggerEl.value
  if (!btn) return
  const rect = btn.getBoundingClientRect()
  const vw = window.innerWidth
  const vh = window.innerHeight
  const effectiveMinW = showGroupFilter.value ? Math.max(props.minMenuWidth, 444) : props.minMenuWidth
  const menuW = Math.min(vw - 24, Math.max(rect.width, effectiveMinW))
  let left = rect.left
  if (left + menuW > vw - 12) left = Math.max(12, vw - menuW - 12)

  const spaceBelow = vh - rect.bottom - 16
  const spaceAbove = rect.top - 16
  const wantUpward = spaceBelow < 240 && spaceAbove > spaceBelow
  pos.upward = wantUpward
  pos.width = menuW
  pos.left = left

  if (wantUpward) {
    const maxH = Math.min(350, Math.max(160, spaceAbove - 52))
    pos.maxHeight = maxH
    const actualH = menuEl.value?.offsetHeight || Math.min(maxH + 52, 290)
    pos.top = Math.max(12, rect.top - actualH - 6)
  } else {
    pos.maxHeight = Math.min(350, Math.max(170, spaceBelow - 56))
    pos.top = rect.bottom + 6
  }
}

function pickGroupFilter(groupKey: string) {
  activeGroup.value = groupKey
  if (listEl.value) listEl.value.scrollTop = 0
  void nextTick(() => updatePosition())
}

async function toggleOpen() {
  if (props.disabled) return
  if (props.unconfigured) {
    emit('intercept')
    return
  }
  if (isOpen.value) {
    close()
    return
  }
  checkMobileViewport()
  query.value = ''
  highlightedValue.value = null
  sheetDragY.value = 0
  sheetDragging.value = false
  // Default left rail to the currently selected model's group when 2+ groups exist so its models show immediately!
  const selGroupKey = selectedOption.value?.groupId || selectedOption.value?.group || ''
  if (showGroupFilter.value && selGroupKey && distinctGroups.value.some((g) => g.key === selGroupKey)) {
    activeGroup.value = selGroupKey
  } else {
    activeGroup.value = 'all'
  }
  isOpen.value = true
  await nextTick()
  updatePosition()
  requestAnimationFrame(() => {
    updatePosition()
    const activeRailEl = railEl.value?.querySelector<HTMLElement>('.ka-select-rail-item.active')
    activeRailEl?.scrollIntoView({ block: 'nearest' })
    const selectedEl = listEl.value?.querySelector<HTMLElement>('.ka-select-option.selected')
    selectedEl?.scrollIntoView({ block: 'nearest' })
  })
  // Only auto-focus search on desktop so mobile virtual keyboard doesn't jump up uninvited
  if (showSearch.value && !isMobileSheet.value) {
    searchInputEl.value?.focus()
  }
}

function close() {
  isOpen.value = false
  query.value = ''
}

function selectValue(val: string | number) {
  emit('update:modelValue', val)
  close()
}

function onEnterSearch() {
  if (highlightedValue.value !== null) {
    const hit = filteredOptions.value.find((o) => String(o.value) === String(highlightedValue.value))
    if (hit) {
      selectValue(hit.value)
      return
    }
  }
  if (filteredOptions.value.length) {
    selectValue(filteredOptions.value[0].value)
  } else if (customCandidate.value) {
    selectValue(customCandidate.value.value)
  }
}

function onPointerDownOutside(ev: MouseEvent) {
  if (!isOpen.value || isMobileSheet.value) return
  const target = ev.target as Node | null
  if (!target) return
  if (rootEl.value?.contains(target) || menuEl.value?.contains(target)) return
  close()
}

function onWindowChange() {
  if (isOpen.value) updatePosition()
}

onMounted(() => {
  checkMobileViewport()
  window.addEventListener('mousedown', onPointerDownOutside)
  window.addEventListener('resize', onWindowChange)
  window.addEventListener('scroll', onWindowChange, true)
})

onUnmounted(() => {
  window.removeEventListener('mousedown', onPointerDownOutside)
  window.removeEventListener('resize', onWindowChange)
  window.removeEventListener('scroll', onWindowChange, true)
})
</script>
