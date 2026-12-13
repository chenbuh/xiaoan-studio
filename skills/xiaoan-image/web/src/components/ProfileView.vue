<template>
  <section class="ka-hub-page">
    <div class="ka-hub-inner ka-profile-inner">
    <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px">
      <div>
        <h2 style="margin: 0; font-size: 20px; font-weight: 700">个人资料与主站授权中心</h2>
        <p style="margin: 4px 0 0; font-size: 12.5px; color: var(--st-text-3)">
          管理您的展示信息、主站 New API OAuth 绑定与实时额度、一键同步自己的 API Key，以及登录设备安全。
        </p>
      </div>
      <div style="display: flex; gap: 8px">
        <button type="button" class="ka-btn sm" @click="loadAll">
          <Icon icon="lucide:refresh-cw" width="13" height="13" />
          <span>刷新资料</span>
        </button>
        <button type="button" class="ka-btn sm" @click="$emit('back')">返回创作</button>
      </div>
    </div>

    <div v-if="loading && !profile" class="ka-admin-card" style="padding: 36px; text-align: center; color: var(--st-text-3)">
      正在加载个人资料…
    </div>

    <template v-else-if="profile">
      <!-- 1. BASIC PROFILE & AVATAR -->
      <section class="ka-admin-card" style="display: grid; gap: 16px">
        <div style="display: flex; align-items: center; gap: 16px; flex-wrap: wrap">
          <div style="position: relative; width: 76px; height: 76px; border-radius: 50%; overflow: hidden; background: var(--st-inset); border: 1px solid var(--st-border); flex-shrink: 0; display: grid; place-items: center">
            <img v-if="avatarDisplayUrl" :src="avatarDisplayUrl" alt="头像" style="width: 100%; height: 100%; object-fit: cover" />
            <Icon v-else icon="lucide:user" width="28" height="28" style="color: var(--st-text-3)" />
          </div>
          <div style="display: grid; gap: 6px; min-width: 0; flex: 1">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <strong style="font-size: 16px">{{ profile.user.display_name || profile.user.username }}</strong>
              <span class="ka-pill" :class="{ ok: profile.user.role === 'admin' }">
                {{ profile.user.role === 'admin' ? '管理员 · 永久保留' : '普通用户' }}
              </span>
              <span v-if="profile.oauth.bound" class="ka-pill ok">
                已绑主站 OAuth (UID {{ profile.oauth.identity?.subject }})
              </span>
            </div>
            <div style="font-size: 12px; color: var(--st-text-3)">
              登录账号：<code>{{ profile.user.username }}</code>
              · 注册时间：{{ fmtDate(profile.user.created_at) }}
              <template v-if="profile.user.last_login_at"> · 最近登录：{{ fmtDate(profile.user.last_login_at) }}</template>
            </div>
            <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap">
              <input ref="avatarInputEl" type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden @change="onPickAvatar" />
              <button type="button" class="ka-btn sm" :disabled="uploadingAvatar" @click="avatarInputEl?.click()">
                <Icon icon="lucide:camera" width="13" height="13" />
                <span>{{ uploadingAvatar ? '上传压缩中…' : '更换头像' }}</span>
              </button>
              <span style="font-size: 11.5px; color: var(--st-text-3)">自动压缩为 256×256 WebP 保存</span>
            </div>
          </div>
        </div>

        <form style="display: grid; gap: 12px" @submit.prevent="saveProfile">
          <div class="ka-field-row" style="gap: 12px; flex-wrap: wrap">
            <label class="ka-field" style="flex: 1; min-width: 200px">
              <span class="ka-label">展示昵称（提示词卡片优先展示）</span>
              <input v-model.trim="form.display_name" class="ka-input" maxlength="40" placeholder="例如：小安创作者" />
            </label>
            <label class="ka-field" style="flex: 1; min-width: 220px">
              <span class="ka-label">联系邮箱</span>
              <input v-model.trim="form.email" type="email" class="ka-input" maxlength="120" placeholder="name@example.com" />
            </label>
          </div>
          <label class="ka-field">
            <span class="ka-label">个人简介</span>
            <textarea v-model="form.bio" class="ka-input" rows="2" maxlength="240" placeholder="介绍一下您的创作方向或风格偏好…" />
          </label>
          <div style="display: flex; justify-content: flex-end">
            <button type="submit" class="ka-btn sm primary" :disabled="savingProfile">
              {{ savingProfile ? '保存中…' : '保存个人资料' }}
            </button>
          </div>
        </form>
      </section>

      <!-- 2. MAIN SITE OAUTH, QUOTA & OWN API KEYS -->
      <section class="ka-admin-card" style="display: grid; gap: 14px">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <div>
            <strong style="font-size: 15px">{{ profile.oauth.provider_name || '小安主站' }} OAuth 授权与额度</strong>
            <p style="margin: 3px 0 0; font-size: 12px; color: var(--st-text-3)">
              通过主站 OAuth 授权后，可查看实时余额并安全拉取您自己在主站创建的 API Key（全程仅在服务端加密保管，浏览器与接口返回都不出现明文）。
            </p>
          </div>
          <div style="display: flex; gap: 8px; flex-wrap: wrap">
            <template v-if="profile.oauth.bound">
              <button type="button" class="ka-btn sm" :disabled="loadingQuota" @click="refreshQuota(true)">
                <Icon :icon="loadingQuota ? 'lucide:loader-circle' : 'lucide:refresh-cw'" :class="{ spin: loadingQuota }" width="13" height="13" />
                <span>刷新额度</span>
              </button>
              <a
                v-if="profile.oauth.topup_url"
                :href="profile.oauth.topup_url"
                target="_blank"
                rel="noreferrer"
                class="ka-btn sm"
              >
                前往主站充值 ↗
              </a>
              <button type="button" class="ka-btn sm danger" @click="unbindOAuth">解除绑定</button>
            </template>
            <template v-else-if="profile.oauth.enabled">
              <button type="button" class="ka-btn sm primary" @click="startOAuthBind">
                <Icon icon="lucide:link" width="13" height="13" />
                <span>授权绑定 {{ profile.oauth.provider_name }} 账号</span>
              </button>
            </template>
            <span v-else class="ka-pill">管理员尚未启用主站 OAuth</span>
          </div>
        </div>

        <template v-if="profile.oauth.bound">
          <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px">
            <div style="padding: 12px; border-radius: 10px; background: var(--st-inset)">
              <div style="font-size: 11.5px; color: var(--st-text-3)">主站绑定账号</div>
              <div style="margin-top: 4px; font-weight: 700; font-size: 14px">
                {{ profile.oauth.identity?.remote_username }} (UID {{ profile.oauth.identity?.subject }})
              </div>
              <div style="font-size: 11px; color: var(--st-text-3); margin-top: 2px">
                分组：{{ quotaData?.group || profile.oauth.identity?.remote_group || 'default' }}
              </div>
            </div>
            <div style="padding: 12px; border-radius: 10px; background: var(--st-inset)">
              <div style="font-size: 11.5px; color: var(--st-text-3)">主站剩余额度</div>
              <div style="margin-top: 4px; font-weight: 700; font-size: 18px; color: var(--st-ok)">
                ${{ Number(quotaData?.remaining_usd ?? 0).toFixed(2) }}
              </div>
              <div style="font-size: 11px; color: var(--st-text-3); margin-top: 2px">
                约合 ¥{{ Number(quotaData?.remaining_cny ?? 0).toFixed(2) }}
              </div>
            </div>
            <div style="padding: 12px; border-radius: 10px; background: var(--st-inset)">
              <div style="font-size: 11.5px; color: var(--st-text-3)">累计已用额度</div>
              <div style="margin-top: 4px; font-weight: 700; font-size: 16px">
                ${{ Number(quotaData?.used_usd ?? 0).toFixed(2) }}
              </div>
              <div style="font-size: 11px; color: var(--st-text-3); margin-top: 2px">
                请求 {{ Number(quotaData?.request_count ?? 0).toLocaleString() }} 次
              </div>
            </div>
          </div>

          <div v-if="profile.oauth.allow_token_sync" style="display: grid; gap: 10px; padding-top: 6px; border-top: 1px solid var(--st-border)">
            <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
              <strong style="font-size: 13.5px">我的主站 API 密钥列表</strong>
              <div style="display: flex; gap: 8px">
                <button type="button" class="ka-btn sm" :disabled="loadingTokens" @click="loadRemoteTokens">
                  <Icon :icon="loadingTokens ? 'lucide:loader-circle' : 'lucide:key-round'" :class="{ spin: loadingTokens }" width="13" height="13" />
                  <span>{{ loadingTokens ? '拉取中…' : '拉取我的主站 Key' }}</span>
                </button>
                <button
                  v-if="remoteTokens.some((t) => t.status === 1)"
                  type="button"
                  class="ka-btn sm primary"
                  :disabled="importingTokens"
                  @click="importRemoteTokens([], true)"
                >
                  {{ importingTokens ? '同步加密中…' : '一键同步全部启用 Key' }}
                </button>
              </div>
            </div>

            <div v-if="remoteTokens.length" style="overflow-x: auto">
              <table class="ka-admin-table">
                <thead>
                  <tr><th>Key 名称</th><th>脱敏密钥</th><th>分组</th><th>剩余额度</th><th>状态</th><th>工作台同步</th></tr>
                </thead>
                <tbody>
                  <tr v-for="tk in remoteTokens" :key="tk.id">
                    <td><strong>{{ tk.name }}</strong></td>
                    <td><code>{{ tk.masked_key }}</code></td>
                    <td>{{ tk.group || 'default' }}</td>
                    <td>{{ tk.unlimited_quota ? '无限额度' : formatTokenUsd(tk.remain_quota) }}</td>
                    <td>
                      <span class="ka-pill" :class="{ ok: tk.status === 1 }">{{ tokenStatusLabel(tk.status) }}</span>
                    </td>
                    <td>
                      <button
                        type="button"
                        class="ka-btn sm"
                        :class="{ primary: !tk.imported }"
                        :disabled="importingTokens || tk.status !== 1"
                        @click="importRemoteTokens([tk.id], false)"
                      >
                        {{ tk.imported ? '重新同步' : '导入工作台' }}
                      </button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-else style="font-size: 12px; color: var(--st-text-3)">
              点击上方「拉取我的主站 Key」，即可列出您在主站创建的个人 API Key 名称与额度并加密导入工作台。
            </div>
          </div>
        </template>
      </section>

      <!-- 3. CREATIVE STATS & RETENTION -->
      <section class="ka-admin-card" style="display: grid; gap: 12px">
        <strong style="font-size: 15px">创作统计与存储空间</strong>
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 10px">
          <div style="padding: 10px 12px; border-radius: 10px; background: var(--st-inset)">
            <div style="font-size: 11.5px; color: var(--st-text-3)">图片 / 视频作品</div>
            <div style="margin-top: 4px; font-weight: 700; font-size: 15px">
              {{ profile.stats.image_count }} 图 · {{ profile.stats.video_count }} 视频
            </div>
          </div>
          <div style="padding: 10px 12px; border-radius: 10px; background: var(--st-inset)">
            <div style="font-size: 11.5px; color: var(--st-text-3)">已用存储</div>
            <div style="margin-top: 4px; font-weight: 700; font-size: 15px">
              {{ formatBytes(profile.stats.used_bytes) }}
              <span v-if="profile.stats.quota_mb > 0" style="font-weight: 400; font-size: 12px; color: var(--st-text-3)">
                / {{ profile.stats.quota_mb }} MB
              </span>
            </div>
          </div>
          <div style="padding: 10px 12px; border-radius: 10px; background: var(--st-inset)">
            <div style="font-size: 11.5px; color: var(--st-text-3)">自动清理策略</div>
            <div style="margin-top: 4px; font-weight: 700; font-size: 14px">
              <template v-if="profile.stats.image_retention_days === null">永久保留（管理员豁免）</template>
              <template v-else>图 {{ profile.stats.image_retention_days }} 天 / 视频 {{ profile.stats.video_retention_days }} 天</template>
            </div>
          </div>
          <div style="padding: 10px 12px; border-radius: 10px; background: var(--st-inset)">
            <div style="font-size: 11.5px; color: var(--st-text-3)">提示词投稿</div>
            <div style="margin-top: 4px; font-size: 13px; display: flex; align-items: center; justify-content: space-between; gap: 6px">
              <span>通过 {{ profile.stats.submissions.approved }} · 待审 {{ profile.stats.submissions.pending }}</span>
              <button type="button" class="ka-link" @click="$emit('open-submissions')">查看</button>
            </div>
          </div>
        </div>
      </section>

      <!-- 4. PASSWORD & ACTIVE SESSIONS -->
      <section class="ka-admin-card" style="display: grid; gap: 14px">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <strong style="font-size: 15px">账号安全与活跃设备</strong>
          <div style="display: flex; gap: 8px">
            <button type="button" class="ka-btn sm" @click="revokeOtherSessions">下线其他设备</button>
            <button type="button" class="ka-btn sm danger" @click="$emit('logout')">退出当前账号</button>
          </div>
        </div>

        <form style="display: flex; gap: 10px; flex-wrap: wrap; align-items: flex-end" @submit.prevent="submitPasswordChange">
          <label v-if="profile.user.has_local_password" class="ka-field" style="flex: 1; min-width: 170px">
            <span class="ka-label">原密码</span>
            <input v-model="pwForm.old_password" type="password" class="ka-input" required autocomplete="current-password" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 170px">
            <span class="ka-label">{{ profile.user.has_local_password ? '新密码' : '设置本地备用密码（至少 6 位）' }}</span>
            <input v-model="pwForm.new_password" type="password" class="ka-input" required minlength="6" autocomplete="new-password" />
          </label>
          <button type="submit" class="ka-btn sm primary" :disabled="changingPw" style="height: 36px">
            {{ changingPw ? '提交中…' : (profile.user.has_local_password ? '修改密码' : '保存本地密码') }}
          </button>
        </form>

        <div v-if="sessions.length" style="display: grid; gap: 6px">
          <div
            v-for="sess in sessions"
            :key="sess.token_hash"
            style="display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 10px; border-radius: 9px; background: var(--st-inset); font-size: 12px"
          >
            <div style="min-width: 0">
              <div>
                <strong>{{ sess.current ? '当前设备' : '其他设备' }}</strong>
                <span style="color: var(--st-text-3); margin-left: 6px">{{ sess.ip || '未知 IP' }} · {{ fmtDate(sess.last_seen_at) }}</span>
              </div>
              <div style="color: var(--st-text-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 680px">
                {{ sess.user_agent || '-' }}
              </div>
            </div>
            <button v-if="!sess.current" type="button" class="ka-btn sm danger" @click="revokeOneSession(sess.token_hash)">踢出</button>
          </div>
        </div>
      </section>
    </template>
    </div>
  </section>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, onMounted, reactive, ref } from 'vue'
import { compressImageFileToDataUrl } from '../utils/imageCompress'

const props = defineProps<{
  api: (path: string, opts?: RequestInit) => Promise<any>
}>()

const emit = defineEmits<{
  (e: 'back'): void
  (e: 'notify', tone: 'success' | 'error' | 'info', msg: string): void
  (e: 'refresh-auth'): void
  (e: 'refresh-settings'): Promise<void>
  (e: 'refresh-quota', quota: any): void
  (e: 'open-submissions'): void
  (e: 'logout'): void
}>()

const loading = ref(false)
const savingProfile = ref(false)
const uploadingAvatar = ref(false)
const loadingQuota = ref(false)
const loadingTokens = ref(false)
const importingTokens = ref(false)
const changingPw = ref(false)
const avatarInputEl = ref<HTMLInputElement | null>(null)
const avatarCacheBust = ref('')

const profile = ref<any>(null)
const quotaData = ref<any>(null)
const remoteTokens = ref<any[]>([])
const sessions = ref<any[]>([])

const form = reactive({
  display_name: '',
  email: '',
  bio: '',
})

const pwForm = reactive({
  old_password: '',
  new_password: '',
})

const avatarDisplayUrl = computed(() => {
  const base = String(profile.value?.user?.avatar_url || '')
  if (!base) return ''
  return avatarCacheBust.value ? `${base}&t=${avatarCacheBust.value}` : base
})

function fmtDate(raw: string) {
  if (!raw) return '-'
  const d = new Date(raw)
  return Number.isNaN(d.getTime()) ? raw : d.toLocaleString()
}

function formatBytes(bytes: number) {
  const n = Number(bytes || 0)
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function tokenStatusLabel(status: number) {
  if (status === 1) return '启用中'
  if (status === 2) return '已禁用'
  if (status === 3) return '已过期'
  if (status === 4) return '已耗尽'
  return `状态 ${status}`
}

function formatTokenUsd(remainQuota: number) {
  const unit = Number(quotaData.value?.quota_per_unit || 500000)
  return `$${(Number(remainQuota || 0) / unit).toFixed(2)}`
}

async function loadAll() {
  loading.value = true
  try {
    const [profRes, sessRes] = await Promise.all([
      props.api('/api/user/profile'),
      props.api('/api/auth/sessions'),
    ])
    profile.value = profRes
    form.display_name = profRes?.user?.display_name || ''
    form.email = profRes?.user?.email || ''
    form.bio = profRes?.user?.bio || ''
    sessions.value = Array.isArray(sessRes?.sessions) ? sessRes.sessions : []
    if (profRes?.oauth?.bound) {
      quotaData.value = profRes.oauth.identity?.quota || null
      void refreshQuota(false)
    } else {
      quotaData.value = null
      remoteTokens.value = []
    }
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    loading.value = false
  }
}

async function saveProfile() {
  savingProfile.value = true
  try {
    const res = await props.api('/api/user/profile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(form),
    })
    profile.value = res
    emit('refresh-auth')
    emit('notify', 'success', '个人资料已更新')
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    savingProfile.value = false
  }
}

async function onPickAvatar(ev: Event) {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploadingAvatar.value = true
  try {
    const dataUrl = await compressImageFileToDataUrl(file, { maxSide: 512, quality: 0.85, maxOutputBytes: 4 * 1024 * 1024 })
    const res = await props.api('/api/user/profile/avatar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ data_url: dataUrl }),
    })
    profile.value = res
    avatarCacheBust.value = String(Date.now())
    emit('refresh-auth')
    emit('notify', 'success', '头像已更新')
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    uploadingAvatar.value = false
  }
}

function startOAuthBind() {
  window.location.href = '/api/auth/oauth/start?action=bind'
}

async function unbindOAuth() {
  if (!window.confirm('确认解除当前主站 OAuth 账号绑定吗？（如未设置本地密码请先设置）')) return
  try {
    await props.api('/api/user/oauth/unbind', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    })
    emit('notify', 'success', '已解除主站 OAuth 绑定')
    emit('refresh-auth')
    emit('refresh-quota', null)
    await loadAll()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function refreshQuota(force: boolean) {
  loadingQuota.value = true
  try {
    const res = await props.api(`/api/user/newapi/quota${force ? '?refresh=1' : ''}`)
    if (res?.bound && res.quota) {
      quotaData.value = res.quota
      emit('refresh-quota', res.quota)
      if (force) emit('notify', 'success', '主站实时额度已刷新')
    }
  } catch (err: any) {
    if (force) emit('notify', 'error', String(err?.message || err))
  } finally {
    loadingQuota.value = false
  }
}

async function loadRemoteTokens() {
  loadingTokens.value = true
  try {
    const res = await props.api('/api/user/newapi/tokens')
    remoteTokens.value = Array.isArray(res?.items) ? res.items : []
    if (!remoteTokens.value.length) emit('notify', 'info', '主站账号下暂无可用的 API Key')
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    loadingTokens.value = false
  }
}

async function importRemoteTokens(tokenIds: string[], syncAllEnabled: boolean) {
  importingTokens.value = true
  try {
    const res = await props.api('/api/user/newapi/tokens/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        token_ids: tokenIds,
        sync_all_enabled: syncAllEnabled,
        activate_first: true,
      }),
    })
    emit('notify', 'success', `已加密同步 ${Number(res?.imported_count || 0)} 个主站 Key 到个人保险箱`)
    await emit('refresh-settings')
    await loadRemoteTokens()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    importingTokens.value = false
  }
}

async function submitPasswordChange() {
  changingPw.value = true
  try {
    await props.api('/api/auth/password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(pwForm),
    })
    pwForm.old_password = ''
    pwForm.new_password = ''
    emit('notify', 'success', '密码已更新，其余登录设备已自动下线')
    await loadAll()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    changingPw.value = false
  }
}

async function revokeOneSession(tokenHash: string) {
  try {
    await props.api('/api/auth/sessions/revoke', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token_hash: tokenHash }),
    })
    await loadAll()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function revokeOtherSessions() {
  try {
    const res = await props.api('/api/auth/sessions/revoke', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ all_other: true }),
    })
    emit('notify', 'success', `已下线 ${Number(res?.revoked || 0)} 个其他设备`)
    await loadAll()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

onMounted(() => {
  void loadAll()
})
</script>

<style scoped>
.ka-profile-inner {
  display: grid;
  gap: 16px;
  align-content: start;
  max-width: 1080px;
}
.ka-admin-card {
  padding: 16px;
  border-radius: 12px;
  background: var(--st-surface);
  border: 1px solid var(--st-border);
}
.ka-admin-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.ka-admin-table th,
.ka-admin-table td {
  padding: 8px 10px;
  text-align: left;
  border-bottom: 1px solid var(--st-border);
}
.ka-admin-table th {
  font-weight: 600;
  color: var(--st-text-3);
}
</style>
