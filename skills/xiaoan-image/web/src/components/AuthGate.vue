<template>
  <div class="ka-auth-wrap" style="min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 24px 16px; background: var(--st-bg)">
    <section class="ka-modal" style="width: 100%; max-width: 440px; height: auto; max-height: 94dvh; overflow-y: auto; padding: 24px; border-radius: 18px; background: var(--st-surface); border: 1px solid var(--st-border); box-shadow: 0 24px 64px rgba(0, 0, 0, 0.35)">
      <div style="display: flex; align-items: center; gap: 12px; margin-bottom: 14px">
        <span class="ka-dino-badge" style="width: 42px; height: 42px; flex-shrink: 0">
          <img src="/mascot-avatar.png" alt="小安" />
        </span>
        <div style="min-width: 0">
          <h1 style="margin: 0; font-size: 18px; line-height: 1.3; font-weight: 700; color: var(--st-text-1)">{{ authStatus.site_title || '小安工作台' }}</h1>
          <p style="margin: 2px 0 0; font-size: 12px; color: var(--st-text-3)">
            {{ !authStatus.initialized ? '首次使用，请创建管理员账号' : 'AI 图像与视频创作工作台' }}
          </p>
        </div>
      </div>

      <div
        v-if="authStatus.announcement"
        style="margin-bottom: 14px; padding: 9px 12px; border-radius: 10px; background: rgba(59, 130, 246, 0.1); border: 1px solid rgba(59, 130, 246, 0.28); font-size: 12px; line-height: 1.5; color: var(--st-text-2)"
      >
        {{ authStatus.announcement }}
      </div>

      <template v-if="!authStatus.initialized">
        <div style="margin-bottom: 14px; padding: 10px 12px; border-radius: 10px; background: rgba(16, 185, 129, 0.1); border: 1px solid rgba(16, 185, 129, 0.24); font-size: 12px; line-height: 1.55; color: var(--st-text-2)">
          创建首个管理员账号后，现有的提示词模板与作品将自动归属到该账号名下。
        </div>
        <form style="display: grid; gap: 12px" @submit.prevent="submitSetup">
          <label class="ka-field">
            <span class="ka-label">管理员用户名</span>
            <input v-model.trim="setupForm.username" class="ka-input" required autocomplete="username" placeholder="3–32 位字母/数字/下划线" />
          </label>
          <label class="ka-field">
            <span class="ka-label">管理员密码</span>
            <input v-model="setupForm.password" type="password" class="ka-input" required autocomplete="new-password" placeholder="至少 6 位字符" />
          </label>
          <label class="ka-field">
            <span class="ka-label">确认密码</span>
            <input v-model="setupForm.confirm" type="password" class="ka-input" required autocomplete="new-password" placeholder="再次输入密码" />
          </label>
          <p v-if="errorMsg" role="alert" style="margin: 0; font-size: 12px; color: var(--st-danger)">{{ errorMsg }}</p>
          <button type="submit" class="ka-btn primary" style="height: 38px; width: 100%" :disabled="busy">
            <Icon v-if="busy" icon="lucide:loader-circle" class="spin" width="14" height="14" />
            <span>{{ busy ? '正在创建…' : '创建管理员并进入工作台' }}</span>
          </button>
        </form>
      </template>

      <template v-else>
        <div v-if="pending" class="oauth-link-intro">
          <h2>绑定工作台账号</h2>
          <p>已授权主站账号 <strong>{{ pending.name }}</strong>。请选择要绑定的工作台账号，完成后将自动登录。</p>
          <p v-if="!canRegister">当前未开放注册。请绑定已有账号，或联系管理员开通账号。</p>
          <button type="button" class="ka-link" :disabled="busy" @click="cancelBinding">取消绑定，返回登录</button>
        </div>
        <div
          v-else-if="authStatus.oauth_enabled"
          style="display: grid; gap: 10px; margin-bottom: 14px"
        >
          <button
            type="button"
            class="ka-btn primary"
            style="height: 40px; width: 100%; font-weight: 600"
            @click="startOAuthLogin"
          >
            <Icon icon="lucide:shield-check" width="15" height="15" />
            <span>使用 {{ authStatus.oauth_provider_name || '小安主站' }} 账号登录</span>
          </button>
          <p v-if="oauthError" role="alert" style="margin: 0; font-size: 12px; color: var(--st-danger)">{{ oauthError }}</p>
        </div>

        <template v-if="authStatus.oauth_only_login && !pending">
          <details style="margin-top: 6px; padding-top: 10px; border-top: 1px solid var(--st-border)">
            <summary style="cursor: pointer; font-size: 12px; color: var(--st-text-3); user-select: none">
              使用本地管理员 / 备用账号登录
            </summary>
            <form style="display: grid; gap: 12px; margin-top: 12px" @submit.prevent="submitLogin">
              <label class="ka-field">
                <span class="ka-label">用户名</span>
                <input v-model.trim="loginForm.username" class="ka-input" required autocomplete="username" placeholder="输入用户名" />
              </label>
              <label class="ka-field">
                <span class="ka-label">密码</span>
                <input v-model="loginForm.password" type="password" class="ka-input" required autocomplete="current-password" placeholder="输入密码" />
              </label>
              <div v-if="needLoginCaptcha" class="ka-field">
                <span class="ka-label">安全验证码</span>
                <div style="display: flex; gap: 8px; align-items: center">
                  <input v-model.trim="loginForm.captcha_answer" class="ka-input" required placeholder="输入算式结果" style="flex: 1" />
                  <img
                    v-if="captcha.svg_data_url"
                    :src="captcha.svg_data_url"
                    alt="验证码"
                    title="点击刷新验证码"
                    style="height: 40px; border-radius: 8px; cursor: pointer; border: 1px solid var(--st-border)"
                    @click="loadCaptcha"
                  />
                </div>
              </div>
              <p v-if="errorMsg" role="alert" style="margin: 0; font-size: 12px; color: var(--st-danger)">{{ errorMsg }}</p>
              <button type="submit" class="ka-btn" style="height: 36px; width: 100%" :disabled="busy">
                <span>{{ busy ? '登录中…' : '本地账号登录' }}</span>
              </button>
            </form>
          </details>
        </template>

        <template v-else>
          <div v-if="authStatus.oauth_enabled && !pending" style="display: flex; align-items: center; gap: 10px; margin-bottom: 12px; color: var(--st-text-3); font-size: 11.5px">
            <span style="flex: 1; height: 1px; background: var(--st-border)"></span>
            <span>或使用账号密码登录</span>
            <span style="flex: 1; height: 1px; background: var(--st-border)"></span>
          </div>
          <div v-if="canRegister" style="margin-bottom: 14px">
            <SegmentedTabs
              :model-value="tab"
              :options="[
                { value: 'login', label: pending ? '绑定已有账号' : '账号登录' },
                { value: 'register', label: pending ? '注册新账号' : (authStatus.registration_mode === 'invite' ? '邀请码注册' : '自助注册') },
              ]"
              variant="capsule"
              block
              :aria-label="pending ? '绑定或注册' : '登录或注册'"
              @update:model-value="switchTab(String($event) as 'login' | 'register')"
            />
          </div>

        <form v-if="tab === 'login'" style="display: grid; gap: 12px" @submit.prevent="submitLogin">
          <label class="ka-field">
            <span class="ka-label">用户名</span>
            <input v-model.trim="loginForm.username" class="ka-input" required autocomplete="username" placeholder="输入用户名" />
          </label>
          <label class="ka-field">
            <span class="ka-label">密码</span>
            <input v-model="loginForm.password" type="password" class="ka-input" required autocomplete="current-password" placeholder="输入密码" />
          </label>
          <div v-if="needLoginCaptcha" class="ka-field">
            <span class="ka-label">安全验证码</span>
            <div style="display: flex; gap: 8px; align-items: center">
              <input v-model.trim="loginForm.captcha_answer" class="ka-input" required placeholder="输入算式结果" style="flex: 1" />
              <img
                v-if="captcha.svg_data_url"
                :src="captcha.svg_data_url"
                alt="验证码"
                title="点击刷新验证码"
                style="height: 40px; border-radius: 8px; cursor: pointer; border: 1px solid var(--st-border)"
                @click="loadCaptcha"
              />
            </div>
          </div>
          <p v-if="errorMsg" role="alert" style="margin: 0; font-size: 12px; color: var(--st-danger)">{{ errorMsg }}</p>
          <button type="submit" class="ka-btn primary" style="height: 38px; width: 100%" :disabled="busy">
            <Icon v-if="busy" icon="lucide:loader-circle" class="spin" width="14" height="14" />
            <span>{{ busy ? '登录中…' : (pending ? '验证并绑定已有账号' : '登录') }}</span>
          </button>
        </form>

        <form v-else style="display: grid; gap: 12px" @submit.prevent="submitRegister">
          <label v-if="pending?.quick_register && !authStatus.oauth_only_login" class="quick-register">
            <input v-model="useProfile" type="checkbox" />
            使用主站资料快捷注册
          </label>
          <p v-if="quickRegister" style="font-size: 13px; margin: 0; color: var(--st-text-2)">
            将创建新的工作台账号并绑定当前主站账号。以后可用主站登录，也可在个人资料中设置密码。
          </p>
          <label v-if="!quickRegister" class="ka-field">
            <span class="ka-label">用户名</span>
            <input v-model.trim="registerForm.username" class="ka-input" required autocomplete="username" placeholder="3–32 位字母、数字、下划线" />
          </label>
          <label v-if="!quickRegister" class="ka-field">
            <span class="ka-label">密码</span>
            <input v-model="registerForm.password" type="password" class="ka-input" required autocomplete="new-password" placeholder="至少 6 位字符" />
          </label>
          <label v-if="!quickRegister" class="ka-field">
            <span class="ka-label">确认密码</span>
            <input v-model="registerForm.confirm" type="password" class="ka-input" required autocomplete="new-password" placeholder="再次输入密码" />
          </label>
          <label v-if="authStatus.registration_mode === 'invite'" class="ka-field">
            <span class="ka-label">邀请码</span>
            <input v-model.trim="registerForm.invite_code" class="ka-input" required placeholder="例如：XA-ABCD1234" />
          </label>
          <div v-if="authStatus.captcha_on_register" class="ka-field">
            <span class="ka-label">图形验证码</span>
            <div style="display: flex; gap: 8px; align-items: center">
              <input v-model.trim="registerForm.captcha_answer" class="ka-input" required placeholder="输入右侧算式结果" style="flex: 1" />
              <img
                v-if="captcha.svg_data_url"
                :src="captcha.svg_data_url"
                alt="验证码"
                title="点击刷新验证码"
                style="height: 40px; border-radius: 8px; cursor: pointer; border: 1px solid var(--st-border)"
                @click="loadCaptcha"
              />
            </div>
          </div>
          <p v-if="errorMsg" role="alert" style="margin: 0; font-size: 12px; color: var(--st-danger)">{{ errorMsg }}</p>
          <button type="submit" class="ka-btn primary" style="height: 38px; width: 100%" :disabled="busy">
            <Icon v-if="busy" icon="lucide:loader-circle" class="spin" width="14" height="14" />
            <span>{{ busy ? '正在注册…' : (pending ? '注册并绑定' : '注册并登录') }}</span>
          </button>
        </form>
        </template>
      </template>
    </section>
  </div>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import SegmentedTabs from './SegmentedTabs.vue'

export type AuthStatus = {
  initialized: boolean
  site_title: string
  announcement: string
  registration_mode: 'open' | 'invite' | 'closed' | string
  captcha_on_register: boolean
  captcha_on_login: boolean
  oauth_enabled?: boolean
  oauth_provider_name?: string
  oauth_only_login?: boolean
  oauth_pending?: { id: string; name: string; quick_register: boolean; expires_at: number } | null
  oauth_error?: string
}

const props = defineProps<{
  authStatus: AuthStatus
  api: (path: string, opts?: RequestInit) => Promise<any>
}>()

const emit = defineEmits<{
  (e: 'authenticated', payload: { user: any; csrf_token: string }): void
}>()

const tab = ref<'login' | 'register'>('login')
const busy = ref(false)
const errorMsg = ref('')
const oauthError = ref(props.authStatus.oauth_error || '')
const pending = computed(() => props.authStatus.oauth_pending)
const useProfile = ref(Boolean(pending.value?.quick_register))
const quickRegister = computed(() => Boolean(pending.value?.quick_register && (props.authStatus.oauth_only_login || useProfile.value)))
const canRegister = computed(() => props.authStatus.registration_mode !== 'closed' &&
  (!props.authStatus.oauth_only_login || pending.value?.quick_register))

async function cancelBinding() {
  busy.value = true
  try {
    await props.api('/api/auth/oauth/cancel', { method: 'POST' })
    window.location.reload()
  } catch (err: any) {
    errorMsg.value = String(err?.message || err)
    busy.value = false
  }
}
const loginRequiresCaptcha = ref(props.authStatus.captcha_on_login)

function startOAuthLogin() {
  window.location.href = '/api/auth/oauth/start?action=login'
}
const captcha = reactive({ captcha_id: '', svg_data_url: '' })

const setupForm = reactive({ username: '', password: '', confirm: '' })
const loginForm = reactive({ username: '', password: '', captcha_answer: '' })
const registerForm = reactive({ username: '', password: '', confirm: '', invite_code: '', captcha_answer: '' })

const needLoginCaptcha = computed(() => props.authStatus.captcha_on_login || loginRequiresCaptcha.value)

async function loadCaptcha() {
  try {
    const res = await props.api('/api/auth/captcha')
    captcha.captcha_id = String(res.captcha_id || '')
    captcha.svg_data_url = String(res.svg_data_url || '')
  } catch {}
}

function switchTab(next: 'login' | 'register') {
  tab.value = next
  errorMsg.value = ''
  if ((next === 'register' && props.authStatus.captcha_on_register) || (next === 'login' && needLoginCaptcha.value)) {
    void loadCaptcha()
  }
}

watch(() => props.authStatus.captcha_on_login, (val) => {
  if (val) {
    loginRequiresCaptcha.value = true
    void loadCaptcha()
  }
})

onMounted(() => {
  try {
    const hashQuery = window.location.hash.includes('?') ? window.location.hash.split('?', 2)[1] : ''
    const params = new URLSearchParams(hashQuery || window.location.search)
    const oe = params.get('oauth_error')
    if (oe) oauthError.value = oe
  } catch {}
  if (props.authStatus.initialized && (props.authStatus.captcha_on_login || (tab.value === 'register' && props.authStatus.captcha_on_register))) {
    void loadCaptcha()
  }
})

async function submitSetup() {
  errorMsg.value = ''
  if (setupForm.password !== setupForm.confirm) {
    errorMsg.value = '两次输入的密码不一致'
    return
  }
  busy.value = true
  try {
    const res = await props.api('/api/auth/setup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: setupForm.username, password: setupForm.password }),
    })
    emit('authenticated', { user: res.user, csrf_token: String(res.csrf_token || '') })
  } catch (err: any) {
    errorMsg.value = String(err?.message || err)
  } finally {
    busy.value = false
  }
}

async function submitLogin() {
  errorMsg.value = ''
  busy.value = true
  try {
    const res = await props.api('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(pending.value ? { oauth_link_id: pending.value.id } : {}),
        username: loginForm.username,
        password: loginForm.password,
        ...(needLoginCaptcha.value ? { captcha_id: captcha.captcha_id, captcha_answer: loginForm.captcha_answer } : {}),
      }),
    })
    emit('authenticated', { user: res.user, csrf_token: String(res.csrf_token || '') })
  } catch (err: any) {
    errorMsg.value = String(err?.message || err)
    try {
      const st = await props.api(`/api/auth/status?username=${encodeURIComponent(loginForm.username)}`)
      if (st?.captcha_on_login) {
        loginRequiresCaptcha.value = true
      }
    } catch {}
    if (needLoginCaptcha.value) {
      loginForm.captcha_answer = ''
      void loadCaptcha()
    }
  } finally {
    busy.value = false
  }
}

async function submitRegister() {
  errorMsg.value = ''
  if (!quickRegister.value && registerForm.password !== registerForm.confirm) {
    errorMsg.value = '两次输入的密码不一致'
    return
  }
  busy.value = true
  try {
    const res = await props.api('/api/auth/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(pending.value ? { oauth_link_id: pending.value.id } : {}),
        ...(quickRegister.value
          ? { use_oauth_profile: true }
          : { username: registerForm.username, password: registerForm.password }),
        invite_code: registerForm.invite_code,
        captcha_id: captcha.captcha_id,
        captcha_answer: registerForm.captcha_answer,
      }),
    })
    emit('authenticated', { user: res.user, csrf_token: String(res.csrf_token || '') })
  } catch (err: any) {
    errorMsg.value = String(err?.message || err)
    if (props.authStatus.captcha_on_register) {
      registerForm.captcha_answer = ''
      void loadCaptcha()
    }
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.oauth-link-intro { margin-bottom: 16px; overflow-wrap: anywhere; }
.oauth-link-intro h2 { margin: 0 0 6px; font-size: 18px; }
.oauth-link-intro p { margin: 0 0 8px; font-size: 13px; line-height: 1.6; color: var(--st-text-2); }
.quick-register { display: flex; align-items: center; gap: 8px; font-size: 13px; cursor: pointer; }
</style>
