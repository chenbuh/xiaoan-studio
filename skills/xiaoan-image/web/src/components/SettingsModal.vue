<template>
  <Transition name="ka-dialog">
    <div v-if="open" class="ka-backdrop" @mousedown.self="$emit('close')">
      <section class="ka-modal ka-modal-compact" role="dialog" aria-modal="true" aria-label="设置">
        <header class="ka-modal-head">
          <strong style="font-size: 15px; letter-spacing: -0.015em">设置</strong>
          <button type="button" class="ka-icon-btn" title="关闭" @click="$emit('close')">
            <Icon icon="lucide:x" width="15" height="15" />
          </button>
        </header>

        <div class="ka-modal-tabs-wrap">
          <SegmentedTabs
            :model-value="section"
            :options="modalTabOptions"
            variant="capsule"
            block
            aria-label="设置分类"
            @update:model-value="$emit('update:section', $event)"
          />
        </div>

        <Transition name="ka-fade" mode="out-in">
          <!-- TAB 1: API KEYS -->
          <form v-if="section === 'connections'" key="connections" class="ka-modal-main" @submit.prevent="$emit('save-connection')">
            <div v-if="connections.length" class="ka-chip-row">
              <button
                v-for="conn in connections"
                :key="conn.id"
                type="button"
                class="ka-filter-pill"
                :class="{ active: editingConnectionId === conn.id }"
                :disabled="testingConnection || savingConnection"
                @click="$emit('select-connection', conn.id)"
              >
                <span class="ka-status-dot" :style="{ background: conn.key_configured ? 'var(--st-ok)' : 'var(--st-warn)' }"></span>
                <span>{{ conn.name }}</span>
                <small v-if="conn.remote_group" style="opacity: 0.65; font-size: 10px">[{{ conn.remote_group }}]</small>
              </button>
              <button
                type="button"
                class="ka-filter-pill"
                :class="{ active: !editingConnectionId }"
                :disabled="testingConnection || savingConnection"
                @click="$emit('new-connection')"
              >
                + 新增密钥
              </button>
            </div>

            <div
              style="padding: 9px 12px; border-radius: 10px; background: rgba(59, 130, 246, 0.08); border: 1px solid rgba(59, 130, 246, 0.22); font-size: 12px; line-height: 1.55; color: var(--st-text-2); display: grid; gap: 6px"
            >
              <div>
                平台不提供公共密钥，请保存您自己的 API Key。密钥仅保存在服务端的
                <strong>加密保险箱</strong>中，按账号独立隔离；前端页面、浏览器存储与接口返回都不会出现明文。
              </div>
              <div v-if="currentUser && oauthEnabled" style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap">
                <span style="font-size: 11.5px; color: var(--st-text-3)">已开启主站 OAuth 授权，可直接拉取并加密同步您自己的主站 API Key：</span>
                <button type="button" class="ka-link" @click="$emit('open-profile')">前往个人资料同步主站 Key →</button>
              </div>
            </div>

            <div class="ka-field">
              <div class="ka-label">
                <span>接口地址</span>
                <a :href="DEFAULT_BASE_URL" target="_blank" rel="noreferrer" class="ka-link">获取密钥 ↗</a>
              </div>
              <span>{{ DEFAULT_BASE_URL }}</span>
            </div>

            <div class="ka-field">
              <label class="ka-label" for="studio-api-key">
                <span>API Key</span>
              </label>
              <input
                id="studio-api-key"
                :value="connectionForm.api_key"
                type="password"
                class="ka-input"
                :disabled="testingConnection || savingConnection"
                :placeholder="editingConnection?.key_hint ? `已服务端加密 (${editingConnection.key_hint})，留空保持不变` : '粘贴 sk-...'"
                autocomplete="off"
                @input="$emit('update-form', { api_key: ($event.target as HTMLInputElement).value })"
              />
              <small>点击「刷新模型」可验证当前密钥并同步模型列表。</small>
            </div>

            <div class="ka-field">
              <label class="ka-label">
                <span>备注名称</span>
                <small style="font-weight: 400; color: var(--st-text-3)">可选</small>
              </label>
              <input
                :value="connectionForm.name"
                class="ka-input"
                :disabled="testingConnection || savingConnection"
                placeholder="留空按分组自动命名"
                @input="$emit('update-form', { name: ($event.target as HTMLInputElement).value })"
              />
            </div>

            <div
              v-if="!editingConnection?.readonly"
              style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 12px; color: var(--st-text-3)"
            >
              <span>密钥用途：</span>
              <button
                v-for="opt in scopeOptions"
                :key="opt.value"
                type="button"
                class="ka-pill"
                :style="{
                  cursor: 'pointer',
                  height: '22px',
                  fontSize: '11px',
                  padding: '0 9px',
                  opacity: currentScope === opt.value ? 1 : 0.55,
                  borderColor: currentScope === opt.value ? 'var(--st-border-focus)' : 'var(--st-border)',
                }"
                @click="$emit('update-form', { model_scope: opt.value })"
              >{{ opt.label }}</button>
              <small style="color: var(--st-text-3)">决定这个密钥出现在「图片 / 视频 / 语音 / 对话」页的模型下拉</small>
            </div>

            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--st-text-3)">
              <span v-if="hasSyncedAny">
                模型列表：图像 {{ syncedCounts.image }} / 视频 {{ syncedCounts.video }} / 对话 {{ syncedCounts.chat }}
              </span>
              <button
                type="button"
                class="ka-link"
                style="margin-left: auto"
                @click="$emit('update:section', 'storage')"
              >
                请求超时：{{ Math.round(requestTimeout / 60) }} 分钟 (调整)
              </button>
            </div>

            <div
              v-if="groupList.length"
              style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 12px; color: var(--st-text-3)"
            >
              <span>接口分组：</span>
              <span
                v-for="group in groupList"
                :key="group"
                class="ka-pill"
                style="height: 20px; font-size: 11px; padding: 0 8px"
              >{{ group }}</span>
              <small style="color: var(--st-text-3)">模型下拉按此分组组织</small>
            </div>

            <div class="ka-modal-foot">
              <div style="display: flex; gap: 8px">
                <button
                  v-if="editingConnection"
                  type="button"
                  class="ka-btn danger"
                  :disabled="savingConnection || testingConnection"
                  @click="$emit('delete-connection')"
                >
                  删除
                </button>
                <button
                  v-if="editingConnection && editingConnection.key_configured"
                  type="button"
                  class="ka-btn"
                  :disabled="testingConnection || savingConnection"
                  @click="$emit('test-connection')"
                >
                  <Icon v-if="testingConnection" icon="lucide:loader-circle" class="spin" width="13" height="13" />
                  {{ testingConnection ? '刷新中…' : '刷新模型' }}
                </button>
              </div>

              <button
                type="submit"
                class="ka-btn primary"
                style="margin-left: auto; min-width: 96px"
                :disabled="savingConnection || testingConnection || (!editingConnection?.key_configured && !connectionForm.api_key.trim())"
              >
                <Icon v-if="savingConnection" icon="lucide:loader-circle" class="spin" width="14" height="14" />
                <span>{{ savingConnection ? '保存中…' : '保存' }}</span>
              </button>
            </div>
          </form>

          <!-- TAB 2: STORAGE -->
          <div v-else-if="section === 'storage'" key="storage" class="ka-modal-main">
            <div class="ka-field">
              <div class="ka-label">
                <span>个人空间存储</span>
                <small style="font-weight: 400; color: var(--st-text-3)">
                  {{ storageStatus.image_count }} 件 / {{ formatBytesFn(storageStatus.total_bytes) }}
                  <template v-if="storageStatus.quota_mb > 0">（上限 {{ storageStatus.quota_mb }} MB）</template>
                </small>
              </div>

              <template v-if="storageStatus.source === 'user_workspace'">
                <p style="margin: 2px 0 8px; font-size: 12px; line-height: 1.55; color: var(--st-text-3)">
                  <template v-if="currentUser?.role === 'admin'">
                    当前为管理员独立空间：您的图片、视频与提示词配置<strong>永久保留</strong>，不会被后台自动清理任务删除。
                  </template>
                  <template v-else>
                    您的个人配置与创作资产均按账号独立隔离保存在服务端；按照站点默认保留规则，生成超过保留期限的图片与视频将由系统自动清理，请及时下载重要作品。
                  </template>
                </p>
              </template>
              <template v-else-if="runtimeMode === 'local'">
                <div style="display: flex; gap: 8px">
                  <input
                    :value="storageDraftPath"
                    class="ka-input"
                    :disabled="storageStatus.locked || storageBusy"
                    @input="$emit('update:storageDraftPath', ($event.target as HTMLInputElement).value)"
                  />
                  <button v-if="!storageStatus.locked" type="button" class="ka-btn" :disabled="storageBusy" @click="$emit('pick-folder')">浏览</button>
                  <button type="button" class="ka-btn" :disabled="storageBusy" @click="$emit('open-folder')">打开</button>
                </div>
                <div v-if="!storageStatus.locked" class="ka-modal-foot" style="justify-content: flex-end">
                  <button type="button" class="ka-btn" :disabled="storageBusy" @click="$emit('reset-folder')">恢复默认</button>
                  <button type="button" class="ka-btn primary" :disabled="storageBusy || storageDraftPath.trim() === storageStatus.output_dir.trim()" @click="$emit('save-folder')">保存</button>
                </div>
              </template>
            </div>

            <div class="ka-field" style="margin-top: 4px">
              <div class="ka-label">
                <span>请求超时上限（默认 10 分钟）</span>
                <div style="display: inline-flex; align-items: center; gap: 5px; font-weight: 400; color: var(--st-text-3)">
                  <input
                    type="number"
                    min="1"
                    max="30"
                    :value="Math.round(requestTimeout / 60)"
                    class="ka-input"
                    style="width: 58px; height: 26px; padding: 0 7px; font-size: 12px; text-align: center"
                    @change="$emit('update:requestTimeout', Math.max(60, Math.min(1800, (Number(($event.target as HTMLInputElement).value) || 10) * 60)))"
                  />
                  <small>分钟</small>
                </div>
              </div>
              <SegmentedTabs
                :model-value="[300, 600, 900, 1200].includes(requestTimeout) ? requestTimeout : 0"
                :options="timeoutOptions"
                variant="capsule"
                size="sm"
                block
                aria-label="请求超时上限"
                @update:model-value="Number($event) > 0 && $emit('update:requestTimeout', Number($event))"
              />
            </div>

            <div class="ka-field">
              <div class="ka-label">
                <span>网络断连自动重试</span>
                <small style="font-weight: 400; color: var(--st-text-3)">仅针对连接中断与网关 5xx</small>
              </div>
              <SegmentedTabs
                :model-value="networkRetries"
                :options="retryOptions"
                variant="capsule"
                size="sm"
                block
                aria-label="网络断连自动重试"
                @update:model-value="$emit('update:networkRetries', Number($event))"
              />
            </div>
          </div>

          <!-- TAB 3: ACCOUNT SECURITY -->
          <div v-else-if="section === 'account' && currentUser" key="account" class="ka-modal-main" style="display: grid; gap: 12px">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 12px; border-radius: 10px; background: var(--st-inset)">
              <div>
                <strong style="font-size: 14px">{{ currentUser.username }}</strong>
                <div style="font-size: 11.5px; color: var(--st-text-3)">角色：{{ currentUser.role === 'admin' ? '管理员（资产永久保留）' : '普通用户' }}</div>
              </div>
              <button type="button" class="ka-btn sm danger" @click="$emit('logout')">退出登录</button>
            </div>

            <form style="display: grid; gap: 8px" @submit.prevent="submitPasswordChange">
              <strong style="font-size: 13px">修改登录密码</strong>
              <input v-model="pwForm.old_password" type="password" class="ka-input" required placeholder="当前密码" autocomplete="current-password" />
              <div style="display: flex; gap: 8px">
                <input v-model="pwForm.new_password" type="password" class="ka-input" required placeholder="新密码（至少 6 位）" autocomplete="new-password" />
                <input v-model="pwForm.confirm_password" type="password" class="ka-input" required placeholder="确认新密码" autocomplete="new-password" />
              </div>
              <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
                <small v-if="pwMsg" :style="{ color: pwErr ? 'var(--st-danger)' : 'var(--st-ok)' }">{{ pwMsg }}</small>
                <button type="submit" class="ka-btn sm primary" style="margin-left: auto" :disabled="pwBusy">更新密码</button>
              </div>
            </form>

            <div v-if="api" style="display: grid; gap: 6px; padding-top: 8px; border-top: 1px solid var(--st-border)">
              <div style="display: flex; align-items: center; justify-content: space-between">
                <strong style="font-size: 13px">登录设备会话 ({{ sessions.length }})</strong>
                <button type="button" class="ka-link" @click="revokeOtherSessions">踢出其他全部设备</button>
              </div>
              <div style="max-height: 120px; overflow-y: auto; display: grid; gap: 4px">
                <div v-for="s in sessions" :key="s.token_hash" style="display: flex; align-items: center; justify-content: space-between; font-size: 11.5px; padding: 4px 8px; border-radius: 6px; background: var(--st-inset)">
                  <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
                    {{ s.current ? '当前设备 · ' : '' }}{{ s.ip || '未知 IP' }} · {{ s.last_seen_at }}
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- TAB 4: UPDATES -->
          <div v-else key="updates" class="ka-modal-main">
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap">
              <div>
                <strong style="font-size: 14px">当前版本 v{{ appVersion }}</strong>
                <p style="margin: 4px 0 0; font-size: 12.5px; color: var(--st-text-3)">
                  {{ updateStatus.error || (updateStatus.checked ? `最新版本：${updateStatus.latestVersion}` : '检查 GitHub Release；更新通过 GitHub Actions 在服务器执行。') }}
                </p>
                <p style="margin: 4px 0 0; font-size: 12px; color: var(--st-text-3)">
                  更新前自动备份 data/ 与 .env；只替换应用容器，不删除持久化数据。
                </p>
              </div>
              <div v-if="currentUser?.role === 'admin'" style="display: flex; gap: 8px; flex-wrap: wrap">
                <button type="button" class="ka-btn secondary" :disabled="updateStatus.checking || updatingSystem" @click="$emit('check-updates')">
                  {{ updateStatus.checking ? '检查中…' : '检查更新' }}
                </button>
                <button type="button" class="ka-btn" :disabled="!updateStatus.updateReady || updatingSystem" @click="$emit('run-update')">
                  {{ updatingSystem ? '提交中…' : (updateAvailable ? '一键更新' : '部署最新版本') }}
                </button>
              </div>
            </div>
            <p v-if="currentUser?.role === 'admin' && !updateStatus.updateReady" style="font-size: 12px; color: var(--st-text-3)">
              还需在服务器 .env 配置仓库范围的 GitHub Actions 访问令牌，并在仓库配置部署 SSH secrets；详见 README「在线更新配置」。
            </p>
          </div>
        </Transition>
      </section>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, reactive, ref, watch } from 'vue'
import { DEFAULT_BASE_URL } from '../studioRuntime'
import SegmentedTabs from './SegmentedTabs.vue'

const props = defineProps<{
  open: boolean
  section: 'connections' | 'storage' | 'account' | 'updates'
  runtimeMode: 'local' | 'browser'
  appVersion: string
  connections: Array<any>
  editingConnectionId: string
  editingConnection: Record<string, any> | null
  connectionForm: { name: string; api_key: string; default_model: string; model_scope?: string }
  testingConnection: boolean
  savingConnection: boolean
  syncedCounts: { image: number; video: number; chat: number }
  detectedGroups?: string[]
  modelScopeOptions?: ReadonlyArray<{ value: string; label: string }>
  storageStatus: Record<string, any>
  storageDraftPath: string
  storageBusy: boolean
  requestTimeout: number
  networkRetries: number
  updateStatus: { latestVersion: string; checking: boolean; checked: boolean; error: string; configured: boolean; updateReady: boolean; updateAvailable: boolean }
  updateAvailable: boolean
  updatingSystem: boolean
  formatBytesFn: (v: number) => string
  currentUser?: Record<string, any> | null
  oauthEnabled?: boolean
  api?: (path: string, opts?: RequestInit) => Promise<any>
}>()

defineEmits<{
  (e: 'close'): void
  (e: 'update:section', v: 'connections' | 'storage' | 'account' | 'updates'): void
  (e: 'new-connection'): void
  (e: 'select-connection', id: string): void
  (e: 'delete-connection'): void
  (e: 'update-form', patch: { name?: string; api_key?: string; model_scope?: string }): void
  (e: 'test-connection'): void
  (e: 'save-connection'): void
  (e: 'update:storageDraftPath', v: string): void
  (e: 'pick-folder'): void
  (e: 'open-folder'): void
  (e: 'reset-folder'): void
  (e: 'save-folder'): void
  (e: 'persist-browser'): void
  (e: 'clear-browser'): void
  (e: 'update:requestTimeout', v: number): void
  (e: 'update:networkRetries', v: number): void
  (e: 'check-updates'): void
  (e: 'run-update'): void
  (e: 'logout'): void
  (e: 'open-profile'): void
}>()

const modalTabOptions = computed(() => [
  { value: 'connections', label: '密钥', icon: 'lucide:key-round' },
  { value: 'storage', label: '存储与网络', icon: 'lucide:hard-drive' },
  ...(props.currentUser ? [{ value: 'account', label: '账号安全', icon: 'lucide:shield-check' }] : []),
  ...(props.currentUser?.role === 'admin' ? [{ value: 'updates', label: '更新', icon: 'lucide:refresh-cw', dot: props.updateAvailable }] : []),
])

const timeoutOptions = [
  { value: 300, label: '5 分钟' },
  { value: 600, label: '10 分钟 (默认)' },
  { value: 900, label: '15 分钟' },
  { value: 1200, label: '20 分钟' },
]

const retryOptions = [
  { value: 0, label: '不重试' },
  { value: 1, label: '重试 1 次' },
  { value: 2, label: '重试 2 次' },
]

const hasSyncedAny = computed(() => (
  props.syncedCounts.image + props.syncedCounts.video + props.syncedCounts.chat > 0
))

// 真实接口分组（刷新模型时探测并落库），用于回显并说明模型下拉的分组来源
const groupList = computed<string[]>(() => (props.detectedGroups || []).filter(Boolean))

// 密钥用途：auto / 仅图像 / 仅视频 / 仅语音 / 仅对话 / 图像+视频 / 全部
const scopeOptions = computed<ReadonlyArray<{ value: string; label: string }>>(() => (
  props.modelScopeOptions && props.modelScopeOptions.length
    ? props.modelScopeOptions
    : [
        { value: 'auto', label: '自动' },
        { value: 'image', label: '仅图像' },
        { value: 'video', label: '仅视频' },
        { value: 'audio', label: '仅语音' },
        { value: 'chat', label: '仅对话' },
        { value: 'image_video', label: '图像 + 视频' },
        { value: 'all', label: '全部用途' },
      ]
))
const currentScope = computed(() => String(
  props.connectionForm?.model_scope || props.editingConnection?.model_scope || 'auto',
))

const pwForm = reactive({ old_password: '', new_password: '', confirm_password: '' })
const pwBusy = ref(false)
const pwMsg = ref('')
const pwErr = ref(false)
const sessions = ref<any[]>([])

async function loadSessions() {
  if (!props.api || !props.currentUser) return
  try {
    const res = await props.api('/api/auth/sessions')
    sessions.value = Array.isArray(res?.sessions) ? res.sessions : []
  } catch {
    sessions.value = []
  }
}

watch(() => [props.open, props.section] as const, ([isOpen, sec]) => {
  if (isOpen && sec === 'account') void loadSessions()
})

async function submitPasswordChange() {
  if (!props.api) return
  pwMsg.value = ''
  pwErr.value = false
  if (pwForm.new_password !== pwForm.confirm_password) {
    pwMsg.value = '两次新密码不一致'
    pwErr.value = true
    return
  }
  pwBusy.value = true
  try {
    await props.api('/api/auth/password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_password: pwForm.old_password, new_password: pwForm.new_password }),
    })
    pwForm.old_password = ''
    pwForm.new_password = ''
    pwForm.confirm_password = ''
    pwMsg.value = '密码已更新，其他设备会话已自动下线'
    await loadSessions()
  } catch (err: any) {
    pwMsg.value = String(err?.message || err)
    pwErr.value = true
  } finally {
    pwBusy.value = false
  }
}

async function revokeOtherSessions() {
  if (!props.api) return
  try {
    await props.api('/api/auth/sessions/revoke', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ all_other: true }),
    })
    await loadSessions()
  } catch {}
}
</script>
