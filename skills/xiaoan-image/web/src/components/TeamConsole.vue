<template>
  <Teleport to="body">
    <Transition name="ka-team-fade">
      <div v-if="open" class="ka-team-mask" @click.self="emit('close')">
        <section class="ka-team-panel" role="dialog" aria-modal="true" aria-label="团队协作">
          <header class="ka-team-head">
            <div class="ka-team-head-main">
              <strong>团队协作</strong>
              <span class="ka-team-head-sub">{{ headSummary }}</span>
            </div>
            <div class="ka-team-head-actions">
              <button type="button" class="ka-team-icon" title="刷新" @click="loadTeams(true)">
                <Icon icon="lucide:refresh-cw" width="14" height="14" :class="{ spin: loading }" />
              </button>
              <button type="button" class="ka-team-icon" title="关闭" @click="emit('close')">
                <Icon icon="lucide:x" width="15" height="15" />
              </button>
            </div>
          </header>

          <div v-if="errorMessage" class="ka-team-banner danger">{{ errorMessage }}</div>
          <div v-if="notice" class="ka-team-banner subtle">{{ notice }}</div>

          <div class="ka-team-body">
            <aside class="ka-team-side">
              <button type="button" class="ka-team-new" @click="createTeam">
                <Icon icon="lucide:plus" width="13" height="13" /> 新建团队
              </button>
              <button
                v-for="team in teams"
                :key="team.id"
                type="button"
                class="ka-team-side-item"
                :class="{ active: team.id === activeTeamId }"
                @click="openTeam(team.id)"
              >
                <span class="ka-team-side-name">{{ team.name }}</span>
                <span class="ka-team-side-meta">
                  <span class="ka-team-role" :class="team.my_role">{{ team.my_role_label }}</span>
                  <span v-if="team.my_status === 'invited'" class="ka-team-invited">待接受</span>
                </span>
              </button>
              <p v-if="!teams.length" class="ka-team-side-empty">
                还没有团队。创建团队后可以邀请已注册用户共同维护共享提示词。
              </p>
            </aside>

            <div class="ka-team-main">
              <div v-if="!detail" class="ka-team-placeholder">
                <Icon icon="lucide:users" width="28" height="28" />
                <p>选择左侧团队，或新建一个</p>
              </div>

              <template v-else>
                <header class="ka-team-detail-head">
                  <div class="ka-team-detail-title">
                    <input
                      class="ka-team-title-input"
                      :value="nameDraft"
                      maxlength="40"
                      :disabled="!has('team.rename')"
                      @change="renameTeam"
                    />
                    <span class="ka-team-role" :class="detail.my_role">{{ detail.my_role_label }}</span>
                  </div>
                  <div class="ka-team-detail-actions">
                    <button v-if="pendingInvite" type="button" class="ka-team-btn ok" @click="acceptInvite">
                      接受邀请
                    </button>
                    <button v-if="detail.my_role !== 'owner'" type="button" class="ka-team-btn" @click="leaveTeam">
                      退出团队
                    </button>
                    <button v-if="has('team.delete')" type="button" class="ka-team-btn danger" @click="deleteTeam">
                      删除团队
                    </button>
                  </div>
                </header>

                <div class="ka-team-columns">
                  <div class="ka-team-col">
                    <h4>成员（{{ detail.members.length }}）</h4>
                    <div class="ka-team-members">
                      <div v-for="member in detail.members" :key="member.user_id" class="ka-team-member">
                        <span class="ka-team-member-name">
                          {{ member.display_name }}
                          <small v-if="member.status === 'invited'">待接受</small>
                        </span>
                        <select
                          v-if="canChangeRole(member)"
                          class="ka-team-select"
                          :value="member.role"
                          @change="changeRole(member.user_id, ($event.target as HTMLSelectElement).value)"
                        >
                          <option value="admin">管理员</option>
                          <option value="editor">编辑者</option>
                          <option value="viewer">查看者</option>
                        </select>
                        <span v-else class="ka-team-role" :class="member.role">{{ member.role_label }}</span>
                        <button
                          v-if="canRemove(member)"
                          type="button"
                          class="ka-team-mini danger"
                          title="移除成员"
                          @click="removeMember(member.user_id)"
                        >
                          <Icon icon="lucide:user-minus" width="12" height="12" />
                        </button>
                      </div>
                    </div>

                    <div v-if="has('member.manage')" class="ka-team-invite">
                      <input v-model="inviteName" class="ka-team-input" placeholder="输入已注册用户名" />
                      <select v-model="inviteRole" class="ka-team-select">
                        <option value="viewer">查看者</option>
                        <option value="editor">编辑者</option>
                        <option value="admin">管理员</option>
                      </select>
                      <button type="button" class="ka-team-btn" :disabled="busy || !inviteName.trim()" @click="inviteMember">
                        邀请
                      </button>
                    </div>

                    <h4 class="mt">共享提示词（{{ detail.prompts.length }}）</h4>
                    <div class="ka-team-prompts">
                      <button
                        v-for="prompt in detail.prompts"
                        :key="prompt.id"
                        type="button"
                        class="ka-team-prompt"
                        :class="{ active: prompt.id === activePromptId }"
                        @click="openPrompt(prompt.id)"
                      >
                        <span class="ka-team-prompt-title">{{ prompt.title }}</span>
                        <span class="ka-team-prompt-meta">
                          v{{ prompt.version }} · {{ prompt.version_count }} 个版本
                          <span class="ka-team-review" :class="prompt.review_status">{{ reviewLabel(prompt.review_status) }}</span>
                        </span>
                      </button>
                      <p v-if="!detail.prompts.length" class="ka-team-side-empty">还没有共享提示词</p>
                    </div>

                    <button v-if="has('prompt.write')" type="button" class="ka-team-new mt" @click="createPrompt">
                      <Icon icon="lucide:plus" width="13" height="13" /> 新建共享提示词
                    </button>
                  </div>

                  <div class="ka-team-col wide">
                    <div v-if="!promptDetail" class="ka-team-placeholder small">
                      <p>选择左侧提示词查看内容与版本历史</p>
                    </div>
                    <template v-else>
                      <div class="ka-team-prompt-head">
                        <input
                          class="ka-team-input grow"
                          :value="promptDraft.title"
                          :disabled="!has('prompt.write')"
                          placeholder="标题"
                          @input="promptDraft.title = ($event.target as HTMLInputElement).value"
                        />
                        <span class="ka-team-review" :class="promptDetail.review_status">
                          {{ reviewLabel(promptDetail.review_status) }}
                        </span>
                      </div>
                      <textarea
                        v-model="promptDraft.prompt"
                        class="ka-team-textarea"
                        rows="6"
                        :disabled="!has('prompt.write')"
                        placeholder="提示词内容"
                      ></textarea>
                      <div class="ka-team-row">
                        <input
                          class="ka-team-input"
                          :value="promptDraft.category"
                          :disabled="!has('prompt.write')"
                          placeholder="分类"
                          @input="promptDraft.category = ($event.target as HTMLInputElement).value"
                        />
                        <input
                          class="ka-team-input grow"
                          :value="promptDraft.tagsText"
                          :disabled="!has('prompt.write')"
                          placeholder="标签，用逗号分隔"
                          @input="promptDraft.tagsText = ($event.target as HTMLInputElement).value"
                        />
                      </div>
                      <div class="ka-team-row end">
                        <button
                          v-if="has('prompt.write')"
                          type="button"
                          class="ka-team-btn ok"
                          :disabled="busy"
                          @click="savePrompt"
                        >
                          保存为新版本
                        </button>
                        <button
                          v-if="has('prompt.delete') && !promptDetail.deleted"
                          type="button"
                          class="ka-team-btn danger"
                          :disabled="busy"
                          @click="deletePrompt"
                        >
                          删除
                        </button>
                      </div>

                      <div v-if="has('review.write')" class="ka-team-review-row">
                        <input v-model="reviewNote" class="ka-team-input grow" placeholder="审核意见" />
                        <button type="button" class="ka-team-btn ok" :disabled="busy" @click="reviewPrompt('approved')">通过</button>
                        <button type="button" class="ka-team-btn" :disabled="busy" @click="reviewPrompt('rejected')">驳回</button>
                      </div>

                      <h4 class="mt">版本历史（只追加，可恢复）</h4>
                      <div class="ka-team-versions">
                        <div v-for="version in promptDetail.versions" :key="version.version" class="ka-team-version">
                          <div class="ka-team-version-head">
                            <span class="ka-team-version-tag">v{{ version.version }}</span>
                            <span class="ka-team-version-action">{{ actionLabel(version.action) }}</span>
                            <span class="ka-team-version-actor">{{ version.actor_username }}</span>
                            <span class="ka-team-version-time">{{ shortTime(version.created_at) }}</span>
                            <button
                              v-if="has('prompt.restore') && version.version !== promptDetail.version"
                              type="button"
                              class="ka-team-mini"
                              title="以该版本内容生成一个新版本"
                              @click="restoreVersion(version.version)"
                            >
                              <Icon icon="lucide:history" width="12" height="12" /> 恢复
                            </button>
                          </div>
                          <p v-if="version.note" class="ka-team-version-note">{{ version.note }}</p>
                          <ul v-if="version.changes.length" class="ka-team-changes">
                            <li v-for="change in version.changes" :key="change.field">
                              <b>{{ change.label }}</b>：{{ change.summary }}
                            </li>
                          </ul>
                        </div>
                      </div>

                      <h4 class="mt">审核记录（{{ promptDetail.reviews.length }}）</h4>
                      <div class="ka-team-reviews">
                        <div v-for="review in promptDetail.reviews" :key="review.id" class="ka-team-review-item">
                          <span class="ka-team-review" :class="review.decision">{{ review.decision_label }}</span>
                          <span class="ka-team-version-actor">{{ review.reviewer_username }}</span>
                          <span class="ka-team-version-time">{{ shortTime(review.created_at) }}</span>
                          <span v-if="review.note" class="ka-team-version-note">{{ review.note }}</span>
                        </div>
                        <p v-if="!promptDetail.reviews.length" class="ka-team-side-empty">还没有审核记录</p>
                      </div>
                    </template>
                  </div>
                </div>
              </template>
            </div>
          </div>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, reactive, ref, watch } from 'vue'

type TeamItem = {
  id: string
  name: string
  my_role: string
  my_role_label: string
  my_status: string
}

type MemberItem = {
  user_id: string
  username: string
  display_name: string
  role: string
  role_label: string
  status: string
}

type PromptItem = {
  id: string
  title: string
  version: number
  version_count: number
  review_status: string
}

type VersionChange = { field: string; label: string; summary: string }
type VersionItem = {
  version: number
  action: string
  actor_username: string
  note: string
  created_at: string
  changes: VersionChange[]
}
type ReviewItem = {
  id: string
  decision: string
  decision_label: string
  reviewer_username: string
  note: string
  created_at: string
}

type TeamDetail = TeamItem & {
  members: MemberItem[]
  prompts: PromptItem[]
  capabilities: string[]
}

type PromptDetail = {
  id: string
  title: string
  prompt: string
  category: string
  tags: string[]
  version: number
  deleted: boolean
  review_status: string
  versions: VersionItem[]
  reviews: ReviewItem[]
}

const props = withDefaults(defineProps<{
  open: boolean
  api: (path: string, options?: RequestInit) => Promise<any>
  notify?: (kind: 'success' | 'error' | 'info', message: string) => void
}>(), {
  notify: undefined,
})

const emit = defineEmits<{ (e: 'close'): void }>()

const teams = ref<TeamItem[]>([])
const detail = ref<TeamDetail | null>(null)
const promptDetail = ref<PromptDetail | null>(null)
const activeTeamId = ref('')
const activePromptId = ref('')
const loading = ref(false)
const busy = ref(false)
const errorMessage = ref('')
const notice = ref('')
const nameDraft = ref('')
const inviteName = ref('')
const inviteRole = ref('viewer')
const reviewNote = ref('')
const promptDraft = reactive({ title: '', prompt: '', category: '', tagsText: '' })

const pendingInvite = computed(() => teams.value.find((team) => team.id === activeTeamId.value)?.my_status === 'invited')
const headSummary = computed(() => {
  if (!teams.value.length) return '还没有加入任何团队'
  const owned = teams.value.filter((team) => team.my_role === 'owner').length
  return `${teams.value.length} 个团队${owned ? ` · 其中 ${owned} 个由你拥有` : ''}`
})

function has(capability: string): boolean {
  return Boolean(detail.value?.capabilities?.includes(capability))
}

const REVIEW_LABELS: Record<string, string> = {
  none: '未审核',
  pending: '待审核',
  approved: '已通过',
  rejected: '已驳回',
}
const ACTION_LABELS: Record<string, string> = {
  create: '创建',
  update: '编辑',
  restore: '恢复旧版',
  delete: '删除',
}

function reviewLabel(value: string): string {
  return REVIEW_LABELS[value] || value
}

function actionLabel(value: string): string {
  return ACTION_LABELS[value] || value
}

function shortTime(iso?: string): string {
  if (!iso) return ''
  const ts = Date.parse(iso)
  if (Number.isNaN(ts)) return ''
  const date = new Date(ts)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

async function post(path: string, body: Record<string, unknown> = {}) {
  return props.api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

function fail(error: unknown, fallback: string) {
  errorMessage.value = String((error as any)?.message || error || fallback)
}

async function loadTeams(keep = false) {
  loading.value = true
  errorMessage.value = ''
  try {
    const data = await props.api('/api/teams')
    teams.value = Array.isArray(data?.teams) ? data.teams : []
    const target = activeTeamId.value || teams.value[0]?.id || ''
    if (target && (!keep || !detail.value || detail.value.id !== target)) {
      await openTeam(target)
    } else if (!target) {
      detail.value = null
      promptDetail.value = null
    }
  } catch (error) {
    fail(error, '团队列表加载失败')
  } finally {
    loading.value = false
  }
}

async function openTeam(teamId: string) {
  if (!teamId) return
  activeTeamId.value = teamId
  errorMessage.value = ''
  const listItem = teams.value.find((team) => team.id === teamId)
  if (listItem?.my_status === 'invited') {
    detail.value = null
    notice.value = '你被邀请加入该团队，点击「接受邀请」后即可查看内容。'
    return
  }
  notice.value = ''
  try {
    const data = await props.api(`/api/teams/${encodeURIComponent(teamId)}`)
    detail.value = data as TeamDetail
    nameDraft.value = String(data?.name || '')
    activePromptId.value = ''
    promptDetail.value = null
  } catch (error) {
    fail(error, '团队详情加载失败')
  }
}

async function openPrompt(promptId: string) {
  if (!detail.value) return
  activePromptId.value = promptId
  try {
    const data = await props.api(
      `/api/teams/${encodeURIComponent(detail.value.id)}/prompts/${encodeURIComponent(promptId)}`,
    )
    promptDetail.value = data as PromptDetail
    promptDraft.title = String(data?.title || '')
    promptDraft.prompt = String(data?.prompt || '')
    promptDraft.category = String(data?.category || '')
    promptDraft.tagsText = (data?.tags || []).join(', ')
  } catch (error) {
    fail(error, '提示词详情加载失败')
  }
}

async function createTeam() {
  if (busy.value) return
  const name = window.prompt('团队名称')
  if (!name?.trim()) return
  busy.value = true
  try {
    const created = await post('/api/teams', { name: name.trim() })
    await loadTeams(false)
    await openTeam(created.id)
    props.notify?.('success', `已创建团队「${created.name}」`)
  } catch (error) {
    fail(error, '创建团队失败')
  } finally {
    busy.value = false
  }
}

async function renameTeam(event: Event) {
  const target = event.target as HTMLInputElement | null
  const name = String(target?.value || '').trim()
  if (!detail.value || !name || name === detail.value.name) return
  busy.value = true
  try {
    const updated = await post(`/api/teams/${encodeURIComponent(detail.value.id)}/rename`, { name })
    detail.value = updated as TeamDetail
    await loadTeams(true)
  } catch (error) {
    fail(error, '重命名失败')
  } finally {
    busy.value = false
  }
}

async function deleteTeam() {
  if (!detail.value) return
  if (!window.confirm(`确定删除团队「${detail.value.name}」？共享提示词与版本历史将一并删除。`)) return
  busy.value = true
  try {
    await post(`/api/teams/${encodeURIComponent(detail.value.id)}/delete`)
    detail.value = null
    activeTeamId.value = ''
    promptDetail.value = null
    await loadTeams(false)
    props.notify?.('success', '团队已删除')
  } catch (error) {
    fail(error, '删除团队失败')
  } finally {
    busy.value = false
  }
}

async function inviteMember() {
  if (!detail.value || !inviteName.value.trim()) return
  busy.value = true
  try {
    const updated = await post(`/api/teams/${encodeURIComponent(detail.value.id)}/invite`, {
      username: inviteName.value.trim(),
      role: inviteRole.value,
    })
    detail.value = updated as TeamDetail
    inviteName.value = ''
    props.notify?.('success', '邀请已发出，等待对方接受')
  } catch (error) {
    fail(error, '邀请失败')
  } finally {
    busy.value = false
  }
}

async function acceptInvite() {
  if (!activeTeamId.value) return
  busy.value = true
  try {
    const updated = await post(`/api/teams/${encodeURIComponent(activeTeamId.value)}/accept`)
    await loadTeams(true)
    detail.value = updated as TeamDetail
    notice.value = ''
    props.notify?.('success', '已加入团队')
  } catch (error) {
    fail(error, '接受邀请失败')
  } finally {
    busy.value = false
  }
}

async function changeRole(userId: string, role: string) {
  if (!detail.value) return
  busy.value = true
  try {
    const updated = await post(`/api/teams/${encodeURIComponent(detail.value.id)}/role`, { user_id: userId, role })
    detail.value = updated as TeamDetail
  } catch (error) {
    fail(error, '调整角色失败')
  } finally {
    busy.value = false
  }
}

async function removeMember(userId: string) {
  if (!detail.value) return
  busy.value = true
  try {
    const updated = await post(`/api/teams/${encodeURIComponent(detail.value.id)}/remove`, { user_id: userId })
    detail.value = updated as TeamDetail
    props.notify?.('success', '成员已移除')
  } catch (error) {
    fail(error, '移除成员失败')
  } finally {
    busy.value = false
  }
}

async function leaveTeam() {
  if (!detail.value) return
  if (!window.confirm('确定退出该团队？退出后将失去全部访问权。')) return
  busy.value = true
  try {
    await post(`/api/teams/${encodeURIComponent(detail.value.id)}/leave`)
    detail.value = null
    activeTeamId.value = ''
    await loadTeams(false)
  } catch (error) {
    fail(error, '退出团队失败')
  } finally {
    busy.value = false
  }
}

function canChangeRole(member: MemberItem): boolean {
  return has('member.manage') && member.role !== 'owner' && member.role !== 'admin'
}

function canRemove(member: MemberItem): boolean {
  return has('member.manage') && member.role !== 'owner'
}

async function createPrompt() {
  if (!detail.value) return
  busy.value = true
  try {
    const created = await post(`/api/teams/${encodeURIComponent(detail.value.id)}/prompts`, {
      title: '新共享提示词',
      prompt: '在这里写下提示词内容',
    })
    await openTeam(detail.value.id)
    await openPrompt(created.id)
    props.notify?.('success', '已创建共享提示词')
  } catch (error) {
    fail(error, '创建共享提示词失败')
  } finally {
    busy.value = false
  }
}

async function savePrompt() {
  if (!detail.value || !promptDetail.value) return
  busy.value = true
  try {
    const tags = promptDraft.tagsText.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean)
    const updated = await post(
      `/api/teams/${encodeURIComponent(detail.value.id)}/prompts/${encodeURIComponent(promptDetail.value.id)}/update`,
      { title: promptDraft.title, prompt: promptDraft.prompt, category: promptDraft.category, tags },
    )
    promptDetail.value = updated as PromptDetail
    await openTeam(detail.value.id)
    await openPrompt(promptDetail.value.id)
    props.notify?.('success', '已保存为新版本，历史版本保留')
  } catch (error) {
    fail(error, '保存失败')
  } finally {
    busy.value = false
  }
}

async function deletePrompt() {
  if (!detail.value || !promptDetail.value) return
  busy.value = true
  try {
    await post(
      `/api/teams/${encodeURIComponent(detail.value.id)}/prompts/${encodeURIComponent(promptDetail.value.id)}/delete`,
    )
    await openTeam(detail.value.id)
    promptDetail.value = null
    props.notify?.('success', '提示词已删除，可在版本历史里恢复')
  } catch (error) {
    fail(error, '删除失败')
  } finally {
    busy.value = false
  }
}

async function restoreVersion(version: number) {
  if (!detail.value || !promptDetail.value) return
  busy.value = true
  try {
    const updated = await post(
      `/api/teams/${encodeURIComponent(detail.value.id)}/prompts/${encodeURIComponent(promptDetail.value.id)}/restore`,
      { version },
    )
    promptDetail.value = updated as PromptDetail
    await openTeam(detail.value.id)
    await openPrompt(promptDetail.value.id)
    props.notify?.('success', `已按 v${version} 生成新版本`)
  } catch (error) {
    fail(error, '恢复失败')
  } finally {
    busy.value = false
  }
}

async function reviewPrompt(decision: 'approved' | 'rejected') {
  if (!detail.value || !promptDetail.value) return
  busy.value = true
  try {
    await post(
      `/api/teams/${encodeURIComponent(detail.value.id)}/prompts/${encodeURIComponent(promptDetail.value.id)}/review`,
      { decision, note: reviewNote.value },
    )
    reviewNote.value = ''
    await openPrompt(promptDetail.value.id)
    props.notify?.('success', decision === 'approved' ? '已通过' : '已驳回')
  } catch (error) {
    fail(error, '审核失败')
  } finally {
    busy.value = false
  }
}

watch(() => props.open, (open) => {
  if (open) void loadTeams(false)
})
</script>

<style scoped>
.ka-team-mask {
  position: fixed;
  inset: 0;
  z-index: 3300;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: var(--st-backdrop);
  backdrop-filter: blur(6px);
}

.ka-team-panel {
  display: flex;
  flex-direction: column;
  width: min(1080px, 100%);
  height: min(86vh, 820px);
  overflow: hidden;
  background: var(--st-popover);
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-xl);
  box-shadow: var(--st-shadow-float);
  color: var(--st-text);
}

.ka-team-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px 11px;
  border-bottom: 1px solid var(--st-border);
}

.ka-team-head-main { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
.ka-team-head-main strong { font-size: 15px; }
.ka-team-head-sub { font-size: 12px; color: var(--st-text-3); }
.ka-team-head-actions { display: flex; gap: 6px; flex: none; }

.ka-team-icon {
  width: 28px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 9px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}
.ka-team-icon:hover { background: var(--st-active-soft); color: var(--st-text); }

.ka-team-banner {
  padding: 7px 18px;
  font-size: 11.5px;
  border-bottom: 1px solid var(--st-border);
}
.ka-team-banner.danger { color: var(--st-danger); background: var(--st-danger-soft); }
.ka-team-banner.subtle { color: var(--st-text-2); }

.ka-team-body {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}

.ka-team-side {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 12px;
  border-right: 1px solid var(--st-border);
  overflow-y: auto;
  min-height: 0;
  background: var(--st-sidebar);
}

.ka-team-new {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 6px 10px;
  font-size: 12px;
  border-radius: 9px;
  border: 1px dashed var(--st-border-strong);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}
.ka-team-new:hover { background: var(--st-active-soft); color: var(--st-text); }
.ka-team-new.mt { margin-top: 8px; }

.ka-team-side-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 9px;
  border-radius: var(--st-radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--st-text-2);
  text-align: left;
  cursor: pointer;
}
.ka-team-side-item:hover { background: var(--st-active-soft); }
.ka-team-side-item.active {
  background: var(--st-card-2);
  border-color: var(--st-border-strong);
  color: var(--st-text);
}

.ka-team-side-name { font-size: 12.5px; font-weight: 560; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ka-team-side-meta { display: flex; align-items: center; gap: 6px; }
.ka-team-side-empty { margin: 6px 2px; font-size: 11px; color: var(--st-text-3); line-height: 1.6; }
.ka-team-invited { font-size: 10px; color: var(--st-warn); }

.ka-team-role {
  padding: 1px 7px;
  font-size: 10.5px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  color: var(--st-text-3);
}
.ka-team-role.owner { color: var(--st-ok); border-color: var(--st-ok-border); background: var(--st-ok-soft); }
.ka-team-role.admin { color: var(--st-warn); border-color: var(--st-warn-border); background: var(--st-warn-soft); }
.ka-team-role.editor { color: var(--st-text-2); }
.ka-team-role.viewer { color: var(--st-text-3); }

.ka-team-main { display: flex; flex-direction: column; min-height: 0; overflow: hidden; }

.ka-team-placeholder {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--st-text-3);
  font-size: 12.5px;
}

.ka-team-detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--st-border);
}

.ka-team-detail-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
.ka-team-detail-actions { display: flex; gap: 6px; flex: none; }

.ka-team-title-input {
  min-width: 160px;
  padding: 4px 8px;
  font-size: 14px;
  font-weight: 620;
  color: var(--st-text);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 8px;
  outline: none;
}
.ka-team-title-input:hover:not(:disabled) { border-color: var(--st-border); }
.ka-team-title-input:focus { border-color: var(--st-border-focus); background: var(--st-inset); }

.ka-team-columns {
  display: grid;
  grid-template-columns: minmax(240px, 320px) minmax(0, 1fr);
  gap: 14px;
  flex: 1;
  min-height: 0;
  padding: 12px 16px 16px;
  overflow: hidden;
}

.ka-team-col { display: flex; flex-direction: column; gap: 6px; min-height: 0; overflow-y: auto; }
.ka-team-col.wide { overflow-y: auto; }

.ka-team-col h4 { margin: 0; font-size: 12px; color: var(--st-text-3); font-weight: 560; }
.ka-team-col h4.mt { margin-top: 10px; }

.ka-team-members { display: flex; flex-direction: column; gap: 4px; }

.ka-team-member {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border-radius: 8px;
  background: var(--st-inset);
  font-size: 12px;
}

.ka-team-member-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ka-team-member-name small { color: var(--st-warn); font-size: 10px; margin-left: 4px; }

.ka-team-select,
.ka-team-input {
  padding: 4px 8px;
  font-size: 11.5px;
  font-family: inherit;
  color: var(--st-text);
  background: var(--st-inset);
  border: 1px solid var(--st-border);
  border-radius: 8px;
  outline: none;
}
.ka-team-select:focus, .ka-team-input:focus { border-color: var(--st-border-focus); }
.ka-team-input.grow { flex: 1; min-width: 100px; }

.ka-team-invite { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 4px; }

.ka-team-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  font-size: 11.5px;
  border-radius: 8px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
  white-space: nowrap;
}
.ka-team-btn:hover:not(:disabled) { background: var(--st-active-soft); color: var(--st-text); }
.ka-team-btn:disabled { opacity: 0.5; cursor: default; }
.ka-team-btn.ok { color: var(--st-ok); border-color: var(--st-ok-border); }
.ka-team-btn.danger { color: var(--st-danger); border-color: var(--st-danger-border); }

.ka-team-mini {
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-3);
  cursor: pointer;
}
.ka-team-mini:hover { color: var(--st-text); background: var(--st-active-soft); }
.ka-team-mini.danger:hover { color: var(--st-danger); }

.ka-team-prompts { display: flex; flex-direction: column; gap: 4px; }

.ka-team-prompt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  text-align: left;
  border-radius: 8px;
  border: 1px solid var(--st-border);
  background: transparent;
  color: var(--st-text-2);
  cursor: pointer;
}
.ka-team-prompt:hover { background: var(--st-active-soft); }
.ka-team-prompt.active { background: var(--st-card-2); border-color: var(--st-border-strong); color: var(--st-text); }

.ka-team-prompt-title { font-size: 12px; font-weight: 550; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ka-team-prompt-meta { display: flex; align-items: center; gap: 6px; font-size: 10.5px; color: var(--st-text-3); }

.ka-team-review {
  padding: 0 6px;
  font-size: 10px;
  border-radius: 999px;
  border: 1px solid var(--st-border);
  color: var(--st-text-3);
}
.ka-team-review.approved { color: var(--st-ok); border-color: var(--st-ok-border); background: var(--st-ok-soft); }
.ka-team-review.rejected { color: var(--st-danger); border-color: var(--st-danger-border); background: var(--st-danger-soft); }
.ka-team-review.pending { color: var(--st-warn); border-color: var(--st-warn-border); background: var(--st-warn-soft); }

.ka-team-prompt-head { display: flex; align-items: center; gap: 8px; }

.ka-team-textarea {
  width: 100%;
  padding: 8px 10px;
  font-size: 12.5px;
  font-family: inherit;
  color: var(--st-text);
  background: var(--st-inset);
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-sm);
  outline: none;
  resize: vertical;
}
.ka-team-textarea:focus { border-color: var(--st-border-focus); }

.ka-team-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.ka-team-row.end { justify-content: flex-end; }

.ka-team-review-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  padding: 7px 9px;
  border: 1px dashed var(--st-border);
  border-radius: var(--st-radius-sm);
}

.ka-team-versions { display: flex; flex-direction: column; gap: 6px; }

.ka-team-version {
  padding: 7px 9px;
  border-radius: var(--st-radius-sm);
  border: 1px solid var(--st-border);
  background: var(--st-inset);
}

.ka-team-version-head { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; font-size: 11px; }
.ka-team-version-tag { font-weight: 620; color: var(--st-text); }
.ka-team-version-action { color: var(--st-text-2); }
.ka-team-version-actor { color: var(--st-text-3); }
.ka-team-version-time { color: var(--st-text-3); margin-left: auto; }
.ka-team-version-note { margin: 3px 0 0; font-size: 11px; color: var(--st-text-3); }

.ka-team-changes { margin: 4px 0 0; padding-left: 16px; font-size: 11px; color: var(--st-text-2); }
.ka-team-changes b { color: var(--st-text); font-weight: 560; }

.ka-team-reviews { display: flex; flex-direction: column; gap: 4px; }

.ka-team-review-item {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  padding: 5px 8px;
  border-radius: 8px;
  background: var(--st-inset);
  font-size: 11px;
}

.ka-team-fade-enter-active, .ka-team-fade-leave-active { transition: opacity 0.18s var(--st-ease-out); }
.ka-team-fade-enter-from, .ka-team-fade-leave-to { opacity: 0; }

.spin { animation: ka-team-spin 1s linear infinite; }
@keyframes ka-team-spin { to { transform: rotate(360deg); } }

@media (max-width: 900px) {
  .ka-team-mask { padding: 0; align-items: flex-end; }
  .ka-team-panel { height: 92vh; border-radius: var(--st-radius-lg) var(--st-radius-lg) 0 0; }
  .ka-team-body { grid-template-columns: 1fr; grid-template-rows: auto minmax(0, 1fr); }
  .ka-team-side { max-height: 150px; border-right: none; border-bottom: 1px solid var(--st-border); }
  .ka-team-columns { grid-template-columns: 1fr; overflow-y: auto; }
}
</style>
