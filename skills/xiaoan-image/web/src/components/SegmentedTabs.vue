<template>
  <div
    ref="trackEl"
    class="ka-tabs-root"
    :class="[`variant-${variant}`, `size-${size}`, { 'is-block': block, ready: animated }]"
    role="tablist"
    :aria-label="ariaLabel"
  >
    <span
      v-if="glider.visible"
      aria-hidden="true"
      class="ka-tabs-glider"
      :style="gliderStyle"
    ></span>

    <button
      v-for="opt in options"
      :key="String(opt.value)"
      :ref="(el) => setItemRef(String(opt.value), el as HTMLButtonElement | null)"
      type="button"
      role="tab"
      class="ka-tabs-btn"
      :class="{ active: opt.value === modelValue }"
      :aria-selected="opt.value === modelValue"
      @click="$emit('update:modelValue', opt.value)"
    >
      <Icon v-if="opt.icon" :icon="opt.icon" :width="size === 'sm' ? 13 : 14" :height="size === 'sm' ? 13 : 14" class="ka-tabs-icon" />
      <span class="ka-tabs-label">{{ opt.label }}</span>
      <span v-if="opt.badge !== undefined && opt.badge !== ''" class="ka-tabs-badge">{{ opt.badge }}</span>
      <span v-if="opt.dot" class="ka-status-dot"></span>
    </button>
  </div>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'

export interface TabOption<T = any> {
  value: T
  label: string
  icon?: string
  badge?: string | number
  dot?: boolean
}

const props = withDefaults(defineProps<{
  modelValue: any
  options: TabOption[]
  variant?: 'capsule' | 'seg' | 'line'
  size?: 'sm' | 'md'
  block?: boolean
  ariaLabel?: string
}>(), {
  variant: 'capsule',
  size: 'md',
  block: false,
  ariaLabel: '',
})

defineEmits<{
  (e: 'update:modelValue', value: any): void
}>()

const trackEl = ref<HTMLElement | null>(null)
const itemMap = new Map<string, HTMLButtonElement>()
const animated = ref(false)
const glider = reactive({ left: 0, top: 0, width: 0, height: 0, visible: false })
let resizeObserver: ResizeObserver | null = null

function setItemRef(key: string, el: HTMLButtonElement | null) {
  if (el) itemMap.set(key, el)
  else itemMap.delete(key)
}

function measure() {
  const activeEl = itemMap.get(String(props.modelValue))
  if (!activeEl || !trackEl.value) {
    glider.visible = false
    return
  }
  if (props.variant === 'line') {
    const pad = props.options.length > 3 ? 6 : 0
    glider.left = activeEl.offsetLeft + pad
    glider.top = activeEl.offsetTop + activeEl.offsetHeight - 2
    glider.width = Math.max(12, activeEl.offsetWidth - pad * 2)
    glider.height = 2
  } else {
    glider.left = activeEl.offsetLeft
    glider.top = activeEl.offsetTop
    glider.width = activeEl.offsetWidth
    glider.height = activeEl.offsetHeight
  }
  glider.visible = true
}

const gliderStyle = computed(() => ({
  transform: `translate3d(${glider.left}px, ${glider.top}px, 0)`,
  width: `${glider.width}px`,
  height: `${glider.height}px`,
}))

watch(
  () => [props.modelValue, props.options.length, props.options.map((o) => `${o.value}:${o.label}:${o.badge ?? ''}`).join('|')],
  async () => {
    await nextTick()
    measure()
  },
)

onMounted(async () => {
  await nextTick()
  measure()
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      animated.value = true
    })
  })
  if (typeof ResizeObserver !== 'undefined' && trackEl.value) {
    resizeObserver = new ResizeObserver(() => measure())
    resizeObserver.observe(trackEl.value)
  }
})

onUnmounted(() => {
  resizeObserver?.disconnect()
})
</script>
