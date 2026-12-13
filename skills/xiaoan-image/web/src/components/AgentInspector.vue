<template>
  <aside
    class="ka-agent-inspector"
    :class="{ collapsed: !open }"
    :style="inspectorSheetStyle"
    aria-label="工具执行台"
  >
    <div class="ka-inspector-inner">
      <div
        class="ka-inspector-sheet-grab"
        aria-hidden="true"
        @touchstart.passive="onInspectorTouchStart"
        @touchmove="onInspectorTouchMove"
        @touchend="onInspectorTouchEnd"
        @touchcancel="onInspectorTouchEnd"
      >
        <span class="ka-sheet-handle"></span>
      </div>

      <!-- Header -->
      <header
        class="ka-inspector-head"
        @touchstart.passive="onInspectorTouchStart"
        @touchmove="onInspectorTouchMove"
        @touchend="onInspectorTouchEnd"
        @touchcancel="onInspectorTouchEnd"
      >
        <div class="ka-inspector-title-wrap">
          <span class="ka-inspector-dot" :class="overallState"></span>
          <strong class="ka-inspector-title">工具执行台</strong>
          <span v-if="entries.length" class="ka-pill">{{ entries.length }} 项调度</span>
        </div>

        <div style="display: inline-flex; align-items: center; gap: 6px">
          <button
            type="button"
            class="ka-inspector-mode-btn"
            :class="{ auto: approvalMode === 'auto' }"
            :title="approvalMode === 'manual' ? '当前：手动审批（点击切换为自动执行）' : '当前：自动执行（点击切换为手动审批）'"
            @click="$emit('toggle-approval-mode')"
          >
            <Icon :icon="approvalMode === 'manual' ? 'lucide:shield-check' : 'lucide:zap'" width="12" height="12" />
            <span>{{ approvalMode === 'manual' ? '手动审批' : '自动执行' }}</span>
          </button>

          <button type="button" class="ka-icon-btn" title="收起执行台" @click="$emit('close')">
            <Icon icon="lucide:panel-right-close" width="15" height="15" />
          </button>
        </div>
      </header>

      <!-- Multi-Invocation Switcher Strip -->
      <div v-if="entries.length > 1" class="ka-inspector-tabs">
        <button
          v-for="(item, idx) in entries"
          :key="item.key"
          type="button"
          class="ka-inspector-tab"
          :class="{ active: idx === selectedIndex }"
          @click="$emit('select', idx)"
        >
          <Icon :icon="toolIcon(item.toolName)" width="12" height="12" />
          <span>#{{ idx + 1 }} {{ toolShortLabel(item.toolName) }}</span>
          <span class="ka-inspector-mini-dot" :class="entryState(item)"></span>
        </button>
      </div>

      <!-- Main Stepper Body -->
      <div v-if="current" class="ka-inspector-scroll">
        <div class="ka-trace-timeline">
          <!-- STEP 1: INTENT & AGENT MODEL -->
          <section class="ka-trace-step done">
            <div class="ka-trace-rail">
              <span class="ka-trace-node">
                <Icon icon="lucide:sparkles" width="11" height="11" />
              </span>
              <span class="ka-trace-line"></span>
            </div>
            <div class="ka-trace-card">
              <div class="ka-trace-row">
                <span class="ka-trace-step-title">意图理解与编排</span>
                <span v-if="current.agentModel" class="ka-trace-mono">{{ current.agentModel }}</span>
              </div>
              <p v-if="current.userPrompt" class="ka-trace-quote">{{ current.userPrompt }}</p>
              <div v-if="current.thinkingSeconds" class="ka-trace-sub">
                深度思考耗时 {{ current.thinkingSeconds }}s
              </div>
            </div>
          </section>

          <!-- STEP 2: TOOL DISPATCH OR INTERACTIVE APPROVAL CARD -->
          <section
            class="ka-trace-step"
            :class="
              isAwaitingApproval || current.toolStatus === 'running'
                ? 'active'
                : current.toolStatus === 'error'
                  ? 'error'
                  : current.toolStatus === 'rejected'
                    ? 'pending'
                    : 'done'
            "
          >
            <div class="ka-trace-rail">
              <span class="ka-trace-node">
                <Icon
                  :icon="
                    isAwaitingApproval
                      ? 'lucide:shield-check'
                      : current.toolStatus === 'running'
                        ? 'lucide:loader-circle'
                        : toolIcon(current.toolName)
                  "
                  :class="{ spin: current.toolStatus === 'running' }"
                  width="11"
                  height="11"
                />
              </span>
              <span class="ka-trace-line"></span>
            </div>

            <!-- 2A. INTERACTIVE HUMAN-IN-THE-LOOP APPROVAL FORM -->
            <div v-if="isAwaitingApproval" class="ka-trace-card elevated approval-highlight">
              <div class="ka-trace-row">
                <span class="ka-trace-step-title">{{ toolFullLabel(current.toolName) }}</span>
                <span class="ka-pill warn-pill">待确认审批</span>
              </div>

              <!-- Image Approval Controls -->
              <template v-if="current.toolName === 'generate_image'">
                <div class="ka-field">
                  <div class="ka-label"><span>选择调用的生图模型</span></div>
                  <CustomSelect
                    :model-value="resolveScoped(approvalDraft.connection_id, approvalDraft.model, imageModelOptions)"
                    :options="imageModelOptions"
                    variant="field"
                    placeholder="选择图像模型"
                    search-placeholder="搜索图像模型或分组…"
                    :min-menu-width="316"
                    @update:model-value="onPickApprovalImageModel($event)"
                  />
                </div>

                <div class="ka-field">
                  <label class="ka-label" for="approval-image-size">画面尺寸</label>
                  <SegmentedTabs v-model="approvalDraft.resolution" :options="approvalImageResOptions" variant="capsule" size="sm" block />
                  <input v-if="approvalProtocol === 'seedream' && !(approvalLayer && approvalDraft.model === 'seedream-5.5')" id="approval-image-size" v-model.trim="approvalDraft.resolution" class="ka-input" placeholder="尺寸档位或宽x高" />
                </div>
                <div class="ka-field" v-if="!approvalLayer && approvalProtocol !== 'gemini'">
                  <label class="ka-label" for="approval-image-count">生成张数</label>
                  <input id="approval-image-count" v-model.number="approvalDraft.count" type="number" min="1" :max="approvalProtocol === 'openai' ? 10 : 16" class="ka-input" />
                </div>
                <div v-if="approvalLayer" class="ka-field"><span class="ka-label">图片拆层</span></div>
                <small v-if="approvalImageError" role="alert">{{ approvalImageError }}</small>
              </template>

              <!-- Video Approval Controls -->
              <template v-else-if="current.toolName === 'generate_video'">
                <div class="ka-field">
                  <div class="ka-label"><span>选择调用的视频模型</span></div>
                  <CustomSelect
                    :model-value="resolveScoped(approvalDraft.connection_id, approvalDraft.model, videoModelOptions)"
                    :options="videoModelOptions"
                    variant="field"
                    placeholder="选择视频模型"
                    search-placeholder="搜索视频模型或分组…"
                    allow-custom
                    :min-menu-width="316"
                    @update:model-value="onPickApprovalVideoModel($event)"
                  />
                </div>

                <template v-if="approvalDraft.model === 'happywan'">
                  <div class="ka-field">
                    <span class="ka-label">创作模式</span>
                    <SegmentedTabs v-model="approvalDraft.task_mode" :options="happyWanModeOptions" variant="capsule" size="sm" block />
                  </div>
                  <HappyWanInputs v-model="approvalHappyWanDraft" :task-mode="approvalDraft.task_mode" />
                </template>
                <div class="ka-field-row">
                  <div class="ka-field" style="flex: 1; min-width: 0">
                    <div class="ka-label"><span>画幅比例</span></div>
                    <CustomSelect
                      v-model="approvalDraft.aspect_ratio"
                      :options="approvalVideoRatioOptions"
                      variant="field"
                      :searchable="false"
                      :min-menu-width="140"
                    />
                  </div>
                  <div class="ka-field" style="flex: 1; min-width: 0">
                    <div class="ka-label"><span>镜头时长</span></div>
                    <input v-if="approvalDraft.model === 'happywan'" v-model.number="approvalDraft.seconds" type="number" min="4" max="45" class="ka-input" aria-label="镜头时长（秒）" />
                    <SegmentedTabs v-else
                      v-model="approvalDraft.seconds"
                      :options="approvalVideoSecOptions"
                      variant="capsule"
                      size="sm"
                      block
                    />
                  </div>
                </div>

                <div class="ka-field">
                  <div class="ka-label"><span>视频清晰度</span></div>
                  <SegmentedTabs
                    v-model="approvalDraft.resolution"
                    :options="approvalVideoResOptions"
                    variant="capsule"
                    size="sm"
                    block
                  />
                </div>
                <small v-if="approvalHappyWanError" role="alert">{{ approvalHappyWanError }}</small>
              </template>

              <!-- Editable Refined Prompt -->
              <div class="ka-field">
                <div class="ka-label">
                  <span>确认提示词</span>
                  <small style="font-weight: 400; color: var(--st-text-3)">可直接微调</small>
                </div>
                <textarea
                  v-model="approvalDraft.prompt"
                  class="ka-approval-textarea"
                  rows="4"
                ></textarea>
              </div>

              <label class="ka-approval-auto-check">
                <input v-model="approvalDraft.switchToAuto" type="checkbox" />
                <span>切换为「自动执行」，后续调用免询问</span>
              </label>

              <div class="ka-approval-actions">
                <button
                  type="button"
                  class="ka-btn"
                  :disabled="approving"
                  @click="submitDecision('reject')"
                >
                  取消调用
                </button>
                <button
                  type="button"
                  class="ka-btn primary"
                  style="flex: 1"
                  :disabled="approving || !approvalDraft.model || (current.toolName === 'generate_image' ? !!approvalImageError : !!approvalHappyWanError || !approvalDraft.prompt.trim())"
                  @click="submitDecision('approve')"
                >
                  <Icon :icon="approving ? 'lucide:loader-circle' : 'lucide:check'" :class="{ spin: approving }" width="14" height="14" />
                  <span>{{ approving ? '正在下发…' : '批准并执行' }}</span>
                </button>
              </div>
            </div>

            <!-- 2B. READ-ONLY / ALREADY DISPATCHED SPEC CARD -->
            <div v-else class="ka-trace-card elevated">
              <div class="ka-trace-row">
                <span class="ka-trace-step-title" style="white-space: nowrap">{{ toolFullLabel(current.toolName) }}</span>
                <span v-if="current.toolStatus === 'rejected'" class="ka-pill">已取消</span>
                <div v-else style="display: inline-flex; align-items: center; gap: 5px; min-width: 0; overflow: hidden">
                  <span v-if="executedGroupName" class="ka-pill">{{ executedGroupName }}</span>
                  <span v-else class="ka-trace-fn-badge">{{ current.toolName }}</span>
                </div>
              </div>

              <!-- Structured Spec Grid -->
              <div v-if="specCells.length" class="ka-spec-grid">
                <div v-for="cell in specCells" :key="cell.label" class="ka-spec-cell">
                  <small>{{ cell.label }}</small>
                  <strong>{{ cell.value }}</strong>
                </div>
              </div>

              <!-- Refined Prompt Box -->
              <div v-if="refinedPrompt" class="ka-trace-prompt-wrap">
                <div class="ka-trace-row" style="margin-bottom: 4px">
                  <span style="font-size: 11px; color: var(--st-text-3); font-weight: 560">润色提示词</span>
                  <button type="button" class="ka-link" @click="$emit('copy', refinedPrompt)">复制</button>
                </div>
                <div class="ka-trace-prompt-box">{{ refinedPrompt }}</div>
              </div>

              <!-- Web Search Results Output -->
              <div v-if="current.toolName === 'web_search'" class="ka-inspector-web-list">
                <div v-if="current.toolArgs?.query" class="ka-trace-sub">
                  检索词：<strong style="color: var(--st-text)">{{ current.toolArgs.query }}</strong>
                </div>
                <template v-if="current.toolOutput?.results?.length">
                  <a
                    v-for="(hit, hIdx) in current.toolOutput.results"
                    :key="hIdx"
                    :href="hit.url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="ka-web-hit-card"
                  >
                    <div class="ka-web-hit-top">
                      <span class="ka-web-hit-title">{{ hit.title }}</span>
                      <span v-if="hit.source" class="ka-pill" style="height: 20px; font-size: 10px; padding: 0 7px">{{ hit.source }}</span>
                    </div>
                    <p v-if="hit.snippet" class="ka-web-hit-snip">{{ hit.snippet }}</p>
                  </a>
                </template>
                <div v-else-if="current.toolStatus === 'running'" class="ka-trace-sub">
                  正在并发检索实时网页与百科结果…
                </div>
                <div v-else-if="current.toolOutput?.error" class="ka-inspector-err-msg">
                  {{ current.toolOutput.error }}
                </div>
              </div>

              <!-- Fetch Webpage Output -->
              <div v-else-if="current.toolName === 'fetch_webpage'" style="display: flex; flex-direction: column; gap: 8px">
                <a
                  v-if="current.toolArgs?.url"
                  :href="current.toolArgs.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="ka-link"
                  style="word-break: break-all; color: var(--st-text-2)"
                >
                  {{ current.toolOutput?.title || current.toolArgs.url }} ↗
                </a>
                <div v-if="current.toolOutput?.content" class="ka-trace-prompt-box">{{ current.toolOutput.content }}</div>
                <div v-else-if="current.toolOutput?.error" class="ka-inspector-err-msg">{{ current.toolOutput.error }}</div>
              </div>

              <!-- Search Prompt Library Output -->
              <div v-else-if="current.toolName === 'search_prompt_library'" class="ka-inspector-web-list">
                <div v-if="current.toolArgs?.keyword" class="ka-trace-sub">
                  检索词：<strong style="color: var(--st-text)">{{ current.toolArgs.keyword }}</strong>
                </div>
                <div
                  v-for="(pItem, pIdx) in (current.toolOutput?.prompts || [])"
                  :key="pIdx"
                  class="ka-web-hit-card"
                  style="cursor: default"
                >
                  <div class="ka-web-hit-top">
                    <span class="ka-web-hit-title">{{ pItem.title }}</span>
                    <span v-if="pItem.image_model || pItem.category" class="ka-pill" style="height: 20px; font-size: 10px; padding: 0 7px">
                      {{ pItem.image_model || pItem.category }}
                    </span>
                  </div>
                  <p v-if="pItem.prompt" class="ka-web-hit-snip">{{ String(pItem.prompt).slice(0, 140) }}</p>
                </div>
              </div>

              <!-- External CLI / Generic Tool Output -->
              <div v-else-if="!isMediaTool && current.toolName !== 'list_studio_assets'" style="display: flex; flex-direction: column; gap: 8px">
                <div v-if="current.toolArgs?.command" class="ka-trace-prompt-box" style="font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px">
                  $ {{ current.toolArgs.command }}
                </div>
                <div v-if="current.toolOutput?.log" class="ka-inspector-console">
                  <span class="ka-console-text">{{ current.toolOutput.log }}</span>
                </div>
                <div v-else-if="current.toolOutput?.error" class="ka-inspector-err-msg">
                  {{ current.toolOutput.error }}
                </div>
              </div>

              <!-- Assets List Output (for list_studio_assets) -->
              <div v-if="current.toolName === 'list_studio_assets' && current.toolOutput?.assets?.length" class="ka-trace-sub">
                已检索到 {{ current.toolOutput.count || current.toolOutput.assets.length }} 件近期作品
              </div>
            </div>
          </section>

          <!-- STEP 3: CLOUD EXECUTION PIPELINE & LIVE CONSOLE (Media Tools Only) -->
          <section v-if="isMediaTool" class="ka-trace-step" :class="pipelineStepClass">
            <div class="ka-trace-rail">
              <span class="ka-trace-node">
                <Icon
                  :icon="isJobRunning ? 'lucide:loader-circle' : isJobFailed ? 'lucide:circle-x' : isJobDone ? 'lucide:check' : 'lucide:activity'"
                  :class="{ spin: isJobRunning }"
                  width="11"
                  height="11"
                />
              </span>
              <span class="ka-trace-line"></span>
            </div>
            <div class="ka-trace-card elevated">
              <div class="ka-trace-row">
                <span class="ka-trace-step-title">云端渲染流水线</span>
                <span class="ka-pill" :class="{ ok: isJobDone, err: isJobFailed }">
                  {{ pipelineStatusText }}
                </span>
              </div>

              <!-- Determinate Progress Bar (when % reported) or Indeterminate Shimmer Bar -->
              <div v-if="isJobRunning" class="ka-shimmer-track">
                <div
                  v-if="jobProgressPercent > 0"
                  class="ka-progress-fill"
                  :style="{ width: `${Math.max(5, jobProgressPercent)}%` }"
                ></div>
                <div v-else class="ka-shimmer-bar"></div>
              </div>

              <!-- Live Progress Telemetry Console -->
              <div v-if="progressLines.length" ref="consoleEl" class="ka-inspector-console">
                <div v-for="(line, lIdx) in progressLines" :key="lIdx" class="ka-console-line">
                  <span class="ka-console-idx">{{ String(lIdx + 1).padStart(2, '0') }}</span>
                  <span class="ka-console-text">{{ line }}</span>
                </div>
              </div>
              <div v-else-if="isAwaitingApproval" class="ka-trace-sub">
                确认上方模型与参数后将立即启动云端渲染
              </div>
              <div v-else-if="current.toolStatus === 'rejected'" class="ka-trace-sub">
                本次调用已取消，未消耗任何模型额度
              </div>
              <div v-else-if="isJobRunning" class="ka-trace-sub">
                正在建立上游通道并分配算力节点…
              </div>

              <!-- Error Diagnostic + One-Click Re-dispatch -->
              <div v-if="isJobFailed" class="ka-inspector-err-box">
                <div class="ka-inspector-err-msg">{{ cleanErrorMessage }}</div>
                <div style="display: flex; gap: 8px; flex-wrap: wrap">
                  <button
                    v-if="refinedPrompt"
                    type="button"
                    class="ka-btn sm primary"
                    :disabled="rerunning"
                    @click="$emit('rerun', current)"
                  >
                    <Icon
                      :icon="rerunning ? 'lucide:loader-circle' : (canResumeRemoteTask ? 'lucide:cloud-download' : 'lucide:refresh-cw')"
                      :class="{ spin: rerunning }"
                      width="12"
                      height="12"
                    />
                    <span>{{ rerunning ? '提交中…' : (canResumeRemoteTask ? '续取云端成片（免重复扣费）' : '自动修复并重新执行') }}</span>
                  </button>
                  <button
                    v-if="refinedPrompt"
                    type="button"
                    class="ka-btn sm"
                    @click="$emit('open-workbench', current)"
                  >
                    带入工作台微调
                  </button>
                </div>
              </div>
            </div>
          </section>

          <!-- STEP 4: LIVE OUTPUT CANVAS (Media Tools Only) -->
          <section v-if="isMediaTool" class="ka-trace-step last" :class="isJobDone ? 'done' : 'pending'">
            <div class="ka-trace-rail">
              <span class="ka-trace-node">
                <Icon :icon="isJobDone ? 'lucide:circle-check' : 'lucide:layers'" width="11" height="11" />
              </span>
            </div>
            <div class="ka-trace-card elevated">
              <div class="ka-trace-row">
                <span class="ka-trace-step-title">产物交付预览</span>
                <span v-if="jobDuration" class="ka-trace-mono">{{ jobDuration }}s</span>
              </div>

              <div v-if="liveJob?.result?.videos?.length" class="ka-inspector-media">
                <video
                  :src="liveJob.result.videos[0].url"
                  controls
                  autoplay
                  loop
                  muted
                  playsinline
                ></video>
              </div>

              <div
                v-else-if="liveJob?.result?.images?.length"
                class="ka-inspector-img-grid"
                :class="{ single: liveJob.result.images.length === 1 }"
              >
                <button
                  v-for="img in liveJob.result.images"
                  :key="img.index"
                  type="button"
                  class="ka-inspector-img-shot"
                  @click="$emit('preview-image', img)"
                >
                  <img :src="img.url" alt="" />
                </button>
              </div>

              <div v-else class="ka-inspector-stage-wait">
                <span>
                  {{
                    isAwaitingApproval
                      ? '待批准后生成成片'
                      : isJobRunning
                        ? '渲染完成后将在此自动呈现成片'
                        : current.toolStatus === 'rejected'
                          ? '已取消生成'
                          : isJobFailed
                            ? '等待重新提交渲染'
                            : '等待任务交付'
                  }}
                </span>
              </div>

              <div v-if="isJobDone && liveJob" class="ka-inspector-actions">
                <template v-if="liveJob.result?.images?.length">
                  <button type="button" class="ka-btn sm" @click="$emit('edit-image', liveJob)">
                    <Icon icon="lucide:pencil" width="12" height="12" />改图
                  </button>
                  <button type="button" class="ka-btn sm" @click="$emit('to-video', liveJob)">
                    <Icon icon="lucide:video" width="12" height="12" />转视频
                  </button>
                  <a
                    :href="downloadUrlFn(liveJob.result.images[0].url)"
                    download
                    class="ka-btn sm primary"
                    style="margin-left: auto"
                    @click.prevent.stop="emit('download-media', { url: liveJob.result.images[0].url, name: liveJob.result.images[0].output || `agent-image-${liveJob.id}.png` })"
                  >
                    <Icon icon="lucide:download" width="12" height="12" />下载
                  </a>
                </template>
                <template v-else-if="liveJob.result?.videos?.length">
                  <a
                    :href="downloadUrlFn(liveJob.result.videos[0].url)"
                    download
                    class="ka-btn sm primary"
                    style="width: 100%"
                    @click.prevent.stop="emit('download-media', { url: liveJob.result.videos[0].url, name: liveJob.result.videos[0].output || `agent-video-${liveJob.id}.mp4` })"
                  >
                    <Icon icon="lucide:download" width="12" height="12" />下载 MP4 视频
                  </a>
                </template>
              </div>
            </div>
          </section>
        </div>
      </div>

      <!-- Empty State -->
      <div v-else class="ka-inspector-empty">
        <Icon icon="lucide:activity" width="22" height="22" />
        <strong>暂无工具调用</strong>
        <p>当小安 Agent 调度生图、视频或作品检索工具时，此处将实时展示完整执行链路。</p>
      </div>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { imageJobBody } from '../asyncImages'
import { happywanBody } from '../happywan'
import HappyWanInputs, { happyWanInputs, happyWanParameters } from './HappyWanInputs.vue'
import { DEFAULT_IMAGE_MODEL, isImageModel, imageModelProtocol, imageSizeOptionsForModel, imageSize, videoModelSpec } from '../imageModels'
import CustomSelect, { type SelectOption } from './CustomSelect.vue'
import SegmentedTabs, { type TabOption } from './SegmentedTabs.vue'

export interface InspectorEntry {
  key: string
  callId: string
  msgId: string
  userPrompt: string
  agentModel: string
  thinkingSeconds: number
  toolName: string
  toolStatus: string
  toolArgs: Record<string, any>
  toolOutput: Record<string, any> | null
  jobRef: Record<string, any> | null
}

const props = defineProps<{
  open: boolean
  entries: InspectorEntry[]
  selectedIndex: number
  jobsById: Record<string, Record<string, any>>
  imageModelOptions: SelectOption[]
  videoModelOptions: SelectOption[]
  approvalMode: 'manual' | 'auto'
  approving: boolean
  rerunning: boolean
  downloadUrlFn: (url: string) => string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'select', idx: number): void
  (e: 'copy', text: string): void
  (e: 'toggle-approval-mode'): void
  (e: 'approve-tool', payload: { callId: string; decision: 'approve' | 'reject'; arguments: Record<string, any>; switchToAuto: boolean }): void
  (e: 'rerun', entry: InspectorEntry): void
  (e: 'open-workbench', entry: InspectorEntry): void
  (e: 'preview-image', img: any): void
  (e: 'edit-image', job: Record<string, any>): void
  (e: 'to-video', job: Record<string, any>): void
  (e: 'download-media', payload: { url: string; name?: string }): void
}>()

const approvalDraft = reactive({
  connection_id: '',
  model: '',
  aspect_ratio: '1:1',
  resolution: '1K',
  count: 1,
  seconds: 5,
  task_mode: 'generate',
  prompt: '',
  switchToAuto: false,
})

function decodeScoped(raw: string | number): { connectionId: string; model: string } {
  const text = String(raw || '').trim()
  const idx = text.indexOf('::')
  if (idx > 0) {
    return { connectionId: text.slice(0, idx), model: text.slice(idx + 2) }
  }
  return { connectionId: '', model: text }
}

function resolveScoped(connectionId: string, model: string, options: SelectOption[]): string {
  if (connectionId && model) {
    const exact = `${connectionId}::${model}`
    if (options.some((o) => String(o.value) === exact)) return exact
  }
  if (model) {
    const hit = options.find((o) => o.label === model || String(o.value) === model)
    if (hit) return String(hit.value)
  }
  return connectionId && model ? `${connectionId}::${model}` : model
}

const current = computed<InspectorEntry | null>(() => (
  props.entries[props.selectedIndex] || props.entries[props.entries.length - 1] || null
))

const approvalProtocol = computed(() => imageModelProtocol(approvalDraft.model))
const approvalLayer = computed(() => Boolean(approvalProtocol.value === 'seedream' && approvalDraft.model !== 'seedream-5.0-lite' && current.value?.toolArgs?.provider_options?.layer))
const approvalProviderOptions = computed(() => approvalLayer.value ? {
  layer: true,
  ...(approvalDraft.model === 'seedream-5.5' && current.value?.toolArgs?.provider_options?.layer_max_count != null
    ? { layer_max_count: current.value.toolArgs.provider_options.layer_max_count } : {}),
} : {})

const approvalImageResOptions = computed(() => {
  const presets = imageSizeOptionsForModel(approvalDraft.model)
  const sizes = approvalLayer.value && approvalDraft.model === 'seedream-5.5' ? ['auto', ...presets] : presets
  return sizes.map((size) => ({ value: size, label: size }))
})

const approvalImageError = computed(() => {
  if (current.value?.toolName !== 'generate_image') return ''
  const args = current.value.toolArgs || {}
  try {
    imageJobBody(approvalDraft.model, {
      ...args,
      prompt: approvalDraft.prompt,
      size: approvalDraft.resolution,
      count: approvalDraft.count,
      provider_options: approvalProviderOptions.value,
    })
  } catch (error: any) { return error.message }
  return ''
})

const isMediaTool = computed(() => (
  current.value?.toolName === 'generate_image' || current.value?.toolName === 'generate_video'
))

const isAwaitingApproval = computed(() => current.value?.toolStatus === 'awaiting_approval')

const approvalVideoSpec = computed(() => videoModelSpec(approvalDraft.model))
const approvalHappyWanDraft = ref(happyWanInputs())
const happyWanModeOptions = [
  { value: 'generate', label: '常规生成' }, { value: 'reference', label: '参考生成' },
  { value: 'edit', label: '视频编辑' }, { value: 'extend', label: '续拍延长' },
]
const approvalHappyWanError = computed(() => {
  if (approvalDraft.model !== 'happywan' || current.value?.toolName !== 'generate_video') return ''
  try { happywanBody({ ...approvalDraft, ...happyWanParameters(approvalHappyWanDraft.value) }); return '' }
  catch (error: any) { return String(error.message) }
})
const approvalVideoRatioOptions = computed<SelectOption[]>(() => (
  (approvalDraft.model === 'happywan' && approvalHappyWanDraft.value.reference_videos.trim()
    ? [...approvalVideoSpec.value.ratios, 'adaptive'] : approvalVideoSpec.value.ratios)
    .map((r) => ({ value: r, label: r === 'adaptive' ? '跟随参考视频' : r }))
))
watch(() => approvalHappyWanDraft.value.reference_videos, (videos) => {
  if (approvalDraft.model === 'happywan' && !videos.trim() && approvalDraft.aspect_ratio === 'adaptive') approvalDraft.aspect_ratio = '16:9'
})
watch(() => approvalDraft.task_mode, (mode) => {
  if (approvalDraft.model === 'happywan' && mode !== 'generate') {
    approvalHappyWanDraft.value.first_frame = ''
    approvalHappyWanDraft.value.last_frame = ''
  }
})
const approvalVideoResOptions = computed<TabOption<string>[]>(() => (
  approvalVideoSpec.value.resolutions.map((r) => ({ value: r, label: r }))
))
const approvalVideoSecOptions = computed<TabOption<number>[]>(() => {
  const spec = approvalVideoSpec.value
  const candidates = [3, 4, 5, 6, 8, 10, 15, 30].filter((s) => s >= spec.min_seconds && s <= spec.max_seconds)
  const picked = candidates.length > 4
    ? [spec.min_seconds, 5, 10, spec.max_seconds].filter((v, i, arr) => v >= spec.min_seconds && v <= spec.max_seconds && arr.indexOf(v) === i)
    : candidates
  return (picked.length ? picked : [spec.default_seconds]).map((s) => ({ value: s, label: `${s}s` }))
})

function syncDraftFromCurrent() {
  const c = current.value
  if (!c) return
  const args = c.toolArgs || {}
  if (c.toolName === 'generate_video') {
    const firstOpt = decodeScoped(props.videoModelOptions[0]?.value || '')
    const fallbackModel = String(args.model || firstOpt.model || 'seedance2.5')
    const matchedVal = resolveScoped(String(args.connection_id || ''), fallbackModel, props.videoModelOptions)
    const parsed = decodeScoped(matchedVal)
    approvalDraft.model = parsed.model || fallbackModel
    if (approvalDraft.model === 'happywan') {
      approvalHappyWanDraft.value = happyWanInputs(args)
      approvalDraft.task_mode = args.task_mode || 'generate'
    }
    approvalDraft.connection_id = parsed.connectionId || String(args.connection_id || firstOpt.connectionId || '')
    const spec = videoModelSpec(approvalDraft.model)
    approvalDraft.aspect_ratio = approvalVideoRatioOptions.value.some((r) => r.value === args.aspect_ratio)
      ? String(args.aspect_ratio) : (approvalDraft.model === 'happywan' && approvalHappyWanDraft.value.reference_videos.trim() ? 'adaptive' : spec.ratios[0] || '16:9')
    approvalDraft.resolution = spec.resolutions.includes(String(args.resolution || '')) ? String(args.resolution) : (approvalDraft.model === 'happywan' ? '720p' : spec.resolutions[0])
    approvalDraft.seconds = Math.max(spec.min_seconds, Math.min(spec.max_seconds, Number(args.seconds || spec.default_seconds)))
    approvalDraft.prompt = String(args.prompt || '')
  } else {
    const allowed = props.imageModelOptions.filter((option) => isImageModel(option.label))
    const match = allowed.find((o) => o.label === args.model && (!args.connection_id || o.groupId === args.connection_id))
      || allowed.find((o) => o.label === DEFAULT_IMAGE_MODEL) || allowed[0]
    approvalDraft.model = match?.label || ''
    approvalDraft.connection_id = match?.groupId || ''
    if (approvalDraft.model) {
      try { approvalDraft.resolution = imageSize(approvalDraft.model, args.size || args.resolution, approvalLayer.value) }
      catch { approvalDraft.resolution = imageSize(approvalDraft.model, '', approvalLayer.value) }
    } else approvalDraft.resolution = ''
    approvalDraft.count = approvalLayer.value || approvalProtocol.value === 'gemini' ? 1 : Number(args.count ?? args.n ?? 1)
    approvalDraft.prompt = String(args.prompt || '')
  }
  approvalDraft.switchToAuto = false
}

watch(
  () => [current.value?.key || '', current.value?.toolStatus || ''],
  () => syncDraftFromCurrent(),
  { immediate: true },
)

function onPickApprovalImageModel(rawVal: string | number) {
  const { connectionId, model } = decodeScoped(rawVal)
  const size = imageModelProtocol(model) === approvalProtocol.value ? approvalDraft.resolution : ''
  approvalDraft.connection_id = connectionId
  approvalDraft.model = model
  if (approvalLayer.value || approvalProtocol.value === 'gemini') approvalDraft.count = 1
  else if (approvalProtocol.value === 'openai') approvalDraft.count = Math.min(approvalDraft.count || 1, 10)
  try { approvalDraft.resolution = imageSize(model, size, approvalLayer.value) }
  catch { approvalDraft.resolution = imageSize(model, '', approvalLayer.value) }
}

function onPickApprovalVideoModel(rawVal: string | number) {
  const { connectionId, model } = decodeScoped(rawVal)
  if (model === 'happywan' && approvalDraft.model !== model) {
    approvalHappyWanDraft.value = happyWanInputs(current.value?.toolArgs)
    Object.assign(approvalDraft, { task_mode: 'generate', resolution: '720p', aspect_ratio: '16:9', seconds: 5 })
  }
  approvalDraft.connection_id = connectionId
  approvalDraft.model = model
  const spec = videoModelSpec(model)
  if (!spec.ratios.includes(approvalDraft.aspect_ratio)) approvalDraft.aspect_ratio = spec.ratios[0] || '16:9'
  if (!spec.resolutions.includes(approvalDraft.resolution)) {
    approvalDraft.resolution = spec.resolutions.includes('720p') ? '720p' : spec.resolutions[0]
  }
  approvalDraft.seconds = Math.max(spec.min_seconds, Math.min(spec.max_seconds, Number(approvalDraft.seconds) || spec.default_seconds))
}

function submitDecision(decision: 'approve' | 'reject') {
  const c = current.value
  if (!c) return
  const argsPayload: Record<string, any> = c.toolName === 'generate_video'
    ? {
        model: approvalDraft.model,
        ...(approvalDraft.connection_id ? { connection_id: approvalDraft.connection_id } : {}),
        prompt: approvalDraft.prompt.trim(),
        aspect_ratio: approvalDraft.aspect_ratio,
        resolution: approvalDraft.resolution,
        seconds: approvalDraft.seconds,
        ...(approvalDraft.model === 'happywan' ? {
          seed: null, watermark: null, generate_audio: null,
          ...happyWanParameters(approvalHappyWanDraft.value), task_mode: approvalDraft.task_mode,
        } : {}),
      }
    : {
        model: approvalDraft.model,
        ...(approvalDraft.connection_id ? { connection_id: approvalDraft.connection_id } : {}),
        prompt: approvalDraft.prompt.trim(),
        size: approvalDraft.resolution,
        resolution: approvalDraft.resolution,
        count: approvalDraft.count,
        reference_images: c.toolArgs?.reference_images || [],
        provider_options: approvalProviderOptions.value,
      }
  emit('approve-tool', {
    callId: c.callId,
    decision,
    arguments: argsPayload,
    switchToAuto: approvalDraft.switchToAuto,
  })
}

const liveJob = computed<Record<string, any> | null>(() => {
  const jid = current.value?.jobRef?.id || current.value?.toolOutput?.job_id || ''
  return jid ? (props.jobsById[jid] || null) : null
})

const isJobRunning = computed(() => (
  current.value?.toolStatus === 'running'
  || ['queued', 'running'].includes(String(liveJob.value?.status || ''))
))

const isJobDone = computed(() => liveJob.value?.status === 'completed')
const isJobFailed = computed(() => (
  current.value?.toolStatus === 'error' || liveJob.value?.status === 'failed'
))

const overallState = computed(() => {
  const anyWaiting = props.entries.some((e) => e.toolStatus === 'awaiting_approval')
  if (anyWaiting) return 'running'
  const anyRunning = props.entries.some((e) => {
    const jid = e.jobRef?.id || e.toolOutput?.job_id || ''
    const j = jid ? props.jobsById[jid] : null
    return e.toolStatus === 'running' || ['queued', 'running'].includes(String(j?.status || ''))
  })
  if (anyRunning) return 'running'
  if (isJobFailed.value) return 'error'
  return props.entries.length ? 'ok' : 'idle'
})

function entryState(item: InspectorEntry) {
  if (item.toolStatus === 'awaiting_approval') return 'running'
  if (item.toolStatus === 'rejected') return 'idle'
  const jid = item.jobRef?.id || item.toolOutput?.job_id || ''
  const j = jid ? props.jobsById[jid] : null
  if (item.toolStatus === 'running' || ['queued', 'running'].includes(String(j?.status || ''))) return 'running'
  if (item.toolStatus === 'error' || j?.status === 'failed') return 'error'
  return 'ok'
}

const pipelineStepClass = computed(() => {
  if (isAwaitingApproval.value || current.value?.toolStatus === 'rejected') return 'pending'
  if (isJobRunning.value) return 'active'
  if (isJobFailed.value) return 'error'
  if (isJobDone.value) return 'done'
  return 'pending'
})

const pipelineStatusText = computed(() => {
  if (isAwaitingApproval.value) return '等待批准'
  if (current.value?.toolStatus === 'rejected') return '已取消'
  if (current.value?.toolStatus === 'running') return '正在下发参数'
  const st = String(liveJob.value?.status || '')
  if (st === 'queued') return '排队分配中'
  if (st === 'running') {
    return jobProgressPercent.value > 0 ? `云端渲染中 ${jobProgressPercent.value}%` : '云端渲染中'
  }
  if (st === 'completed') return '渲染完成'
  if (st === 'failed' || current.value?.toolStatus === 'error') return '执行异常'
  return '已提交'
})

const canResumeRemoteTask = computed(() => (
  current.value?.toolName === 'generate_video'
  && isJobFailed.value
  && liveJob.value?.remote_status !== 'failed'
  && Boolean(String(liveJob.value?.remote_task_id || '').trim())
))

const executedGroupName = computed(() => (
  String(
    liveJob.value?.connection_name
    || current.value?.toolOutput?.connection_name
    || current.value?.jobRef?.connection_name
    || '',
  ).trim()
))

const refinedPrompt = computed(() => (
  isMediaTool.value
    ? String(liveJob.value?.prompt || current.value?.jobRef?.prompt || current.value?.toolArgs?.prompt || '').trim()
    : ''
))

const specCells = computed(() => {
  const c = current.value
  if (!c) return []
  const j = liveJob.value
  const out = c.toolOutput || {}
  const args = c.toolArgs || {}
  if (c.toolName === 'generate_video') {
    const model = j?.model || out.model || c.jobRef?.model || args.model || '自动匹配'
    const ratio = j?.aspect_ratio || out.aspect_ratio || args.aspect_ratio || '16:9'
    const res = j?.resolution || out.resolution || args.resolution || '720p'
    const sec = j?.seconds || out.seconds || args.seconds || 5
    return [
      { label: '视频模型', value: String(model) },
      { label: '画幅规格', value: `${ratio} / ${res}` },
      { label: '镜头时长', value: `${sec}s` },
    ]
  }
  if (c.toolName === 'generate_image') {
    const model = j?.model || out.model || c.jobRef?.model || args.model || '自动匹配'
    const ratio = j?.aspect_ratio || out.aspect_ratio || args.aspect_ratio || '1:1'
    const sizeOrRes = j?.size || j?.image_size || out.resolution || args.resolution || '高清'
    const count = j?.count || out.count || args.count || 1
    const fmt = String(out.output_format || c.jobRef?.output_format || args.output_format || '').toUpperCase()
    return [
      { label: '图像模型', value: String(model) },
      { label: '画面规格', value: `${ratio} / ${sizeOrRes}` },
      { label: fmt && fmt !== 'AUTO' ? '格式与数量' : '生成数量', value: fmt && fmt !== 'AUTO' ? `${fmt} / ${count} 张` : `${count} 张` },
    ]
  }
  return []
})

const consoleEl = ref<HTMLElement | null>(null)
const inspectorDragY = ref(0)
const inspectorDragging = ref(false)
let inspectorTouchStartY = 0

const inspectorSheetStyle = computed(() => {
  if (inspectorDragY.value > 0) {
    return {
      transform: `translateY(${inspectorDragY.value}px)`,
      transition: inspectorDragging.value ? 'none' : undefined,
    }
  }
  return undefined
})

function onInspectorTouchStart(ev: TouchEvent) {
  if (typeof window === 'undefined' || window.innerWidth > 768 || !ev.touches.length) return
  inspectorTouchStartY = ev.touches[0].clientY
  inspectorDragging.value = true
  inspectorDragY.value = 0
}

function onInspectorTouchMove(ev: TouchEvent) {
  if (!inspectorDragging.value || !ev.touches.length) return
  const dy = ev.touches[0].clientY - inspectorTouchStartY
  if (dy > 0) {
    ev.preventDefault()
    inspectorDragY.value = dy
  } else {
    inspectorDragY.value = 0
  }
}

function onInspectorTouchEnd() {
  if (!inspectorDragging.value) return
  const finalDy = inspectorDragY.value
  inspectorDragging.value = false
  inspectorDragY.value = 0
  if (finalDy > 72) emit('close')
}

const progressLines = computed<string[]>(() => {
  const raw = liveJob.value?.progress
  if (!Array.isArray(raw)) return []
  return raw.map((line) => String(line || '').trim()).filter(Boolean).slice(-14)
})

const jobProgressPercent = computed<number>(() => {
  const raw = liveJob.value?.progress
  if (!Array.isArray(raw)) return 0
  for (let i = raw.length - 1; i >= 0; i -= 1) {
    const line = String(raw[i] || '')
    if (line.startsWith('[downloading]')) return 98
    const match = line.match(/progress=(\d+(?:\.\d+)?)%/)
    if (match) {
      const pct = Math.round(Number(match[1]))
      if (Number.isFinite(pct) && pct >= 0) return Math.min(99, pct)
    }
  }
  return 0
})

watch(
  () => progressLines.value.length,
  () => {
    void nextTick(() => {
      if (consoleEl.value) consoleEl.value.scrollTop = consoleEl.value.scrollHeight
    })
  },
)

const cleanErrorMessage = computed(() => {
  const raw = String(liveJob.value?.error || current.value?.toolOutput?.error || '任务未完成').trim()
  try {
    const jsonStart = raw.indexOf('{')
    if (jsonStart >= 0) {
      const parsed = JSON.parse(raw.slice(jsonStart))
      const msg = parsed?.error?.message || parsed?.message
      if (msg) return String(msg)
    }
  } catch {}
  return raw.slice(0, 260)
})

const jobDuration = computed(() => {
  const d = Number(liveJob.value?.result?.duration_seconds || 0)
  return d > 0 ? Math.round(d * 10) / 10 : 0
})

function toolIcon(name: string) {
  if (name === 'generate_video') return 'lucide:clapperboard'
  if (name === 'generate_image') return 'lucide:image'
  if (name === 'web_search') return 'lucide:globe'
  if (name === 'fetch_webpage') return 'lucide:book-open'
  if (name === 'search_prompt_library') return 'lucide:library'
  if (name === 'list_studio_assets') return 'lucide:layers'
  return 'lucide:terminal'
}

function toolShortLabel(name: string) {
  if (name === 'generate_video') return '视频'
  if (name === 'generate_image') return '生图'
  if (name === 'web_search') return '联网'
  if (name === 'fetch_webpage') return '读网页'
  if (name === 'search_prompt_library') return '搜词库'
  if (name === 'list_studio_assets') return '作品'
  return name.slice(0, 10) || '工具'
}

function toolFullLabel(name: string) {
  if (name === 'generate_video') return '调用视频生成引擎'
  if (name === 'generate_image') return '调用图像生成引擎'
  if (name === 'web_search') return '实时联网搜索'
  if (name === 'fetch_webpage') return '读取网页正文'
  if (name === 'search_prompt_library') return '检索精选提示词库'
  if (name === 'list_studio_assets') return '检索工作台作品库'
  if (name === 'command_execution' || name === 'Bash' || name === 'run_command') return '执行终端命令'
  return `调用工具 ${name}`
}
</script>
