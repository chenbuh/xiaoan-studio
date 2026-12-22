<template>
  <section class="ka-hub-page">
    <div class="ka-hub-inner ka-admin-inner">
    <header style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px">
      <div>
        <h2 style="margin: 0; font-size: 18px; font-weight: 700">管理员后台</h2>
        <p style="margin: 2px 0 0; font-size: 12px; color: var(--st-text-3)">
          用户管理 · 模板投稿审核 · 2天自动清理与管理员永久豁免策略 · 安全审计
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
        <button type="button" class="ka-btn sm" @click="reloadActiveTab">
          <Icon icon="lucide:refresh-cw" width="13" height="13" />
          <span>刷新数据</span>
        </button>
      </div>
    </header>

    <div class="ka-admin-tabs-row">
      <SegmentedTabs
        :model-value="tab"
        :options="tabOptions"
        variant="capsule"
        aria-label="管理后台模块"
        @update:model-value="switchTab(String($event) as AdminTab)"
      />
    </div>

    <!-- 1. DASHBOARD -->
    <div v-if="tab === 'dashboard'" style="display: grid; gap: 14px">
      <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 12px">
        <div class="ka-admin-stat">
          <small>注册用户</small>
          <strong>{{ dashboard.users_total }}</strong>
          <span>管理员 {{ dashboard.admins_total }} / 禁用 {{ dashboard.disabled_total }}</span>
        </div>
        <div class="ka-admin-stat">
          <small>待审核投稿</small>
          <strong>{{ dashboard.pending_submissions }}</strong>
          <button type="button" class="ka-link" style="font-size: 11.5px; text-align: left; padding: 0" @click="switchTab('submissions')">前往审核 →</button>
        </div>
        <div class="ka-admin-stat">
          <small>全站图片 / 视频</small>
          <strong>{{ dashboard.images_total }} / {{ dashboard.videos_total }}</strong>
          <span>总计 {{ formatBytes(dashboard.total_bytes) }}</span>
        </div>
        <div class="ka-admin-stat">
          <small>空间分布（管理员 vs 普通用户）</small>
          <strong>{{ formatBytes(dashboard.admin_bytes) }} / {{ formatBytes(dashboard.user_bytes) }}</strong>
          <span>管理员资产永久豁免自动清理</span>
        </div>
        <div class="ka-admin-stat">
          <small>当前可清理 / 24h 内到期</small>
          <strong>{{ dashboard.expiring_now.images + dashboard.expiring_now.videos }} / {{ dashboard.expiring_24h.images + dashboard.expiring_24h.videos }}</strong>
          <span>24h 预计释放 {{ formatBytes(dashboard.expiring_24h.freed_bytes) }}</span>
        </div>
        <div class="ka-admin-stat">
          <small>磁盘可用 / 数据库大小</small>
          <strong>{{ formatBytes(dashboard.disk.free_bytes) }}</strong>
          <span>SQLite: {{ formatBytes(dashboard.disk.db_bytes) }}</span>
        </div>
      </div>

      <div class="ka-admin-card">
        <strong style="font-size: 13.5px">最近自动/手动清理记录</strong>
        <div v-if="!dashboard.cleanup_logs.length" style="font-size: 12px; color: var(--st-text-3)">暂无清理执行记录</div>
        <table v-else class="ka-admin-table">
          <thead>
            <tr>
              <th>执行时间</th>
              <th>触发方式</th>
              <th>清理图片</th>
              <th>清理视频</th>
              <th>释放空间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="log in dashboard.cleanup_logs" :key="log.id">
              <td>{{ fmtDate(log.created_at) }}</td>
              <td>{{ log.trigger_type === 'manual' ? '管理员手动' : '定时巡检' }}</td>
              <td>{{ log.deleted_images }}</td>
              <td>{{ log.deleted_videos }}</td>
              <td>{{ formatBytes(log.freed_bytes) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 2. USERS -->
    <div v-else-if="tab === 'users'" style="display: grid; gap: 14px">
      <div class="ka-admin-card" style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
        <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
          <input v-model.trim="userSearch" class="ka-input" style="width: 210px" placeholder="搜索用户名…" @keyup.enter="loadUsers" />
          <select v-model="userRoleFilter" class="ka-input" style="width: 120px" @change="loadUsers">
            <option value="all">全部角色</option>
            <option value="admin">管理员</option>
            <option value="user">普通用户</option>
          </select>
          <button type="button" class="ka-btn sm" @click="loadUsers">筛选</button>
        </div>
        <form style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center" @submit.prevent="createUser">
          <input v-model.trim="newUser.username" class="ka-input" style="width: 130px" placeholder="新用户名" required />
          <input v-model="newUser.password" type="password" class="ka-input" style="width: 130px" placeholder="密码 (≥6位)" required />
          <select v-model="newUser.role" class="ka-input" style="width: 105px">
            <option value="user">普通用户</option>
            <option value="admin">管理员</option>
          </select>
          <button type="submit" class="ka-btn sm primary">+ 新增用户</button>
        </form>
      </div>

      <div class="ka-admin-card" style="overflow-x: auto">
        <table class="ka-admin-table">
          <thead>
            <tr>
              <th>用户名</th>
              <th>角色</th>
              <th>状态</th>
              <th>图 / 视频</th>
              <th>占用空间</th>
              <th>保留例外（天）</th>
              <th>最近登录</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="u in users" :key="u.id">
              <td>
                <strong>{{ u.display_name || u.username }}</strong>
                <div style="font-size: 11px; color: var(--st-text-3)">
                  <code>{{ u.username }}</code>
                  <span v-if="u.oauth_subject" class="ka-pill" style="margin-left: 4px">
                    主站 #{{ u.oauth_subject }}{{ u.oauth_username ? ` (${u.oauth_username})` : '' }}
                  </span>
                </div>
              </td>
              <td>
                <span class="ka-pill" :class="{ ok: u.role === 'admin' }">{{ u.role === 'admin' ? '管理员' : '普通用户' }}</span>
              </td>
              <td>
                <span class="ka-pill" :style="u.status === 'disabled' ? 'color: var(--st-danger)' : ''">{{ u.status === 'active' ? '正常' : '已禁用' }}</span>
              </td>
              <td>{{ u.image_count }} / {{ u.video_count }}</td>
              <td>{{ formatBytes(u.used_bytes) }}</td>
              <td>
                <template v-if="u.role === 'admin' || u.exempt_cleanup">永久免删</template>
                <template v-else>图 {{ u.image_retention_days ?? '全局' }} / 视 {{ u.video_retention_days ?? '全局' }}</template>
              </td>
              <td>{{ fmtDate(u.last_login_at) || '从未登录' }}</td>
              <td>
                <div style="display: flex; gap: 6px; flex-wrap: wrap">
                  <button type="button" class="ka-btn sm" @click="openEditUser(u)">编辑</button>
                  <button
                    v-if="u.id !== currentUser?.id"
                    type="button"
                    class="ka-btn sm"
                    @click="toggleUserStatus(u)"
                  >{{ u.status === 'active' ? '禁用' : '启用' }}</button>
                  <button
                    v-if="u.id !== currentUser?.id"
                    type="button"
                    class="ka-btn sm danger"
                    @click="deleteUser(u)"
                  >删除</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="editingUser" class="ka-admin-card" style="display: grid; gap: 10px">
        <div style="display: flex; justify-content: space-between; align-items: center">
          <strong>编辑用户：{{ editingUser.username }}</strong>
          <button type="button" class="ka-btn sm" @click="editingUser = null">取消</button>
        </div>
        <div class="ka-field-row" style="flex-wrap: wrap; gap: 10px">
          <label class="ka-field" style="flex: 1; min-width: 130px">
            <span class="ka-label">角色</span>
            <select v-model="editUserForm.role" class="ka-input">
              <option value="user">普通用户</option>
              <option value="admin">管理员</option>
            </select>
          </label>
          <label class="ka-field" style="flex: 1; min-width: 130px">
            <span class="ka-label">配额上限 (MB，留空按全局)</span>
            <input v-model="editUserForm.storage_quota_mb" type="number" class="ka-input" placeholder="全局默认" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 130px">
            <span class="ka-label">图片保留天覆盖</span>
            <input v-model="editUserForm.image_retention_days" type="number" min="0" max="365" class="ka-input" placeholder="留空按全局" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 130px">
            <span class="ka-label">视频保留天覆盖</span>
            <input v-model="editUserForm.video_retention_days" type="number" min="0" max="365" class="ka-input" placeholder="留空按全局" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">重置密码（可选）</span>
            <input v-model="editUserForm.new_password" type="password" class="ka-input" placeholder="留空不修改" />
          </label>
        </div>
        <div style="display: flex; justify-content: space-between; align-items: center">
          <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px">
            <input type="checkbox" v-model="editUserForm.exempt_cleanup" :disabled="editUserForm.role === 'admin'" />
            <span>豁免自动过期清理（管理员默认永久豁免）</span>
          </label>
          <button type="button" class="ka-btn sm primary" @click="saveEditUser">保存修改</button>
        </div>
      </div>
    </div>

    <!-- 3. SUBMISSIONS REVIEW -->
    <div v-else-if="tab === 'submissions'" style="display: grid; gap: 14px">
      <div class="ka-admin-card" style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
        <SegmentedTabs
          :model-value="subStatusFilter"
          :options="[
            { value: 'pending', label: '待审核' },
            { value: 'approved', label: '已通过' },
            { value: 'rejected', label: '已拒绝' },
            { value: 'all', label: '全部' },
          ]"
          variant="capsule"
          size="sm"
          aria-label="投稿状态筛选"
          @update:model-value="subStatusFilter = String($event); loadSubmissions()"
        />
        <span style="font-size: 12px; color: var(--st-text-3)">通过后将立即发布到「提示词模板」（封面永久保留），拒绝可填写退回说明。</span>
      </div>

      <div v-if="!submissions.length" class="ka-admin-card" style="text-align: center; color: var(--st-text-3); padding: 28px">
        当前分类下暂无投稿申请
      </div>

      <div v-for="sub in submissions" :key="sub.id" class="ka-admin-card" style="display: grid; grid-template-columns: auto 1fr; gap: 14px">
        <img
          v-if="sub.cover_url"
          :src="sub.cover_url"
          alt="投稿封面"
          style="width: 112px; height: 112px; object-fit: cover; border-radius: 10px; border: 1px solid var(--st-border)"
        />
        <div v-else style="width: 112px; height: 112px; border-radius: 10px; background: var(--st-bg); display: grid; place-items: center; color: var(--st-text-3); font-size: 12px">无封面</div>
        <div style="display: grid; gap: 8px">
          <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
            <div style="display: flex; align-items: center; gap: 8px">
              <strong>{{ sub.title }}</strong>
              <span class="ka-pill">投稿人：{{ sub.username }}</span>
              <span v-if="sub.category" class="ka-pill">{{ sub.category }}</span>
              <span v-if="sub.image_model" class="ka-pill">{{ sub.image_model }}</span>
            </div>
            <span class="ka-pill" :class="{ ok: sub.status === 'approved' }">{{ sub.status }}</span>
          </div>

          <template v-if="sub.status === 'pending'">
            <div class="ka-field-row" style="gap: 8px">
              <input v-model="subEdits[sub.id]!.title" class="ka-input" style="flex: 2" placeholder="发布标题" />
              <input v-model="subEdits[sub.id]!.category" class="ka-input" style="flex: 1" placeholder="分类" />
            </div>
            <textarea v-model="subEdits[sub.id]!.prompt" class="ka-input" rows="3" />
            <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
              <input v-model="subEdits[sub.id]!.review_note" class="ka-input" style="flex: 1; min-width: 180px" placeholder="审核备注 / 拒绝原因（可选）" />
              <button type="button" class="ka-btn sm primary" @click="approveSubmission(sub.id)">通过并发布模板</button>
              <button type="button" class="ka-btn sm danger" @click="rejectSubmission(sub.id)">拒绝</button>
            </div>
          </template>
          <template v-else>
            <p style="margin: 0; font-size: 12.5px; color: var(--st-text-2); white-space: pre-wrap">{{ sub.prompt }}</p>
            <div style="font-size: 11.5px; color: var(--st-text-3)">
              提交：{{ fmtDate(sub.created_at) }}
              <template v-if="sub.reviewed_by"> · 审核人：{{ sub.reviewed_by }} ({{ fmtDate(sub.reviewed_at) }})</template>
              <template v-if="sub.review_note"> · 备注：{{ sub.review_note }}</template>
            </div>
          </template>
        </div>
      </div>
    </div>

    <!-- 4. RETENTION & AUTO-CLEANUP -->
    <div v-else-if="tab === 'retention'" style="display: grid; gap: 14px">
      <div class="ka-admin-card" style="background: rgba(16, 185, 129, 0.08); border-color: rgba(16, 185, 129, 0.25); font-size: 12.5px; line-height: 1.6">
        <strong>管理员永久保留保护（系统硬规则）</strong>：任何管理员（<code>role = admin</code>）名下的图片、视频与历史记录<strong>永远不会被自动清理</strong>，仅允许管理员自己在作品库或全站管理中手动删除。
      </div>

      <form class="ka-admin-card" style="display: grid; gap: 12px" @submit.prevent="saveRetentionSettings">
        <div class="ka-field-row" style="flex-wrap: wrap; gap: 12px">
          <label class="ka-field" style="flex: 1; min-width: 180px">
            <span class="ka-label">普通用户图片保留天数（默认 2 天，0=关闭）</span>
            <input v-model.number="settingsForm.default_image_retention_days" type="number" min="0" max="365" class="ka-input" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 180px">
            <span class="ka-label">普通用户视频保留天数（默认 2 天，0=关闭）</span>
            <input v-model.number="settingsForm.default_video_retention_days" type="number" min="0" max="365" class="ka-input" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 180px">
            <span class="ka-label">定时清理巡检周期（分钟）</span>
            <input v-model.number="settingsForm.cleanup_interval_minutes" type="number" min="5" max="1440" class="ka-input" />
          </label>
        </div>
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px">
            <input type="checkbox" v-model="settingsForm.cleanup_starred_assets" />
            <span>普通用户已星标/收藏的作品同样按期自动清理</span>
          </label>
          <div style="display: flex; gap: 8px">
            <button type="button" class="ka-btn sm" @click="previewCleanup">模拟预览 (Dry-Run)</button>
            <button type="button" class="ka-btn sm danger" @click="runCleanupNow">立即执行清理</button>
            <button type="submit" class="ka-btn sm primary">保存保留策略</button>
          </div>
        </div>
      </form>

      <div v-if="cleanupPreview" class="ka-admin-card" style="display: grid; gap: 8px">
        <strong style="font-size: 13px">
          {{ cleanupPreview.dry_run ? '模拟预览结果' : '本次清理完成' }}：图片 {{ cleanupPreview.deleted_images }} 张，视频 {{ cleanupPreview.deleted_videos }} 段，空间 {{ formatBytes(cleanupPreview.freed_bytes) }}
        </strong>
        <div v-if="cleanupPreview.items?.length" style="max-height: 240px; overflow-y: auto">
          <table class="ka-admin-table">
            <thead>
              <tr><th>所属用户</th><th>类型</th><th>文件名</th><th>大小</th><th>保留规则</th><th>创建时间</th></tr>
            </thead>
            <tbody>
              <tr v-for="it in cleanupPreview.items" :key="`${it.user_id}-${it.id}`">
                <td>{{ it.username }}</td>
                <td>{{ it.media_type === 'video' ? '视频' : '图片' }}</td>
                <td>{{ it.name }}</td>
                <td>{{ formatBytes(it.bytes) }}</td>
                <td>{{ it.retention_days }} 天</td>
                <td>{{ fmtDate(it.created_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="ka-admin-card" style="display: grid; gap: 10px">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <div style="display: grid; gap: 3px">
            <strong style="font-size: 13px">提示词模板封面 WebP 双规格压缩与去重优化</strong>
            <span style="font-size: 12px; color: var(--st-text-3)">
              新上传与审核通过的封面会自动生成 480px 瀑布流缩略图与 1440px 高清 WebP 详情图并按内容 SHA-256 去重。
            </span>
          </div>
          <div style="display: flex; gap: 8px">
            <button type="button" class="ka-btn sm" @click="loadCoverStats">刷新占用统计</button>
            <button type="button" class="ka-btn sm primary" :disabled="optimizingCovers" @click="optimizePromptCovers">
              {{ optimizingCovers ? '正在压缩优化…' : '一键压缩优化存量封面' }}
            </button>
          </div>
        </div>
        <div v-if="coverStats" style="display: flex; gap: 10px; flex-wrap: wrap; font-size: 12px; color: var(--st-text-2)">
          <span class="ka-pill">词条封面数：{{ coverStats.cover_items }}</span>
          <span class="ka-pill">去重图组：{{ coverStats.unique_blobs }}</span>
          <span class="ka-pill">待优化旧版原图：{{ coverStats.legacy_files }}</span>
          <span class="ka-pill">总占用体积：{{ formatBytes(coverStats.total_bytes) }}</span>
        </div>
        <div v-if="coverOptimizeResult" style="font-size: 12px; color: var(--st-accent); padding: 6px 10px; border-radius: 8px; background: var(--st-inset)">
          优化完成：扫描 {{ coverOptimizeResult.processed }} 张，新转码 {{ coverOptimizeResult.optimized }} 张，去重复用 {{ coverOptimizeResult.deduplicated }} 张，清理孤儿文件 {{ coverOptimizeResult.removed_orphans }} 个，共释放 {{ formatBytes(coverOptimizeResult.saved_bytes) }}（当前 {{ formatBytes(coverOptimizeResult.after_bytes) }}）。
        </div>
      </div>
    </div>

    <!-- 5. ALL MEDIA -->
    <div v-else-if="tab === 'media'" style="display: grid; gap: 14px">
      <div class="ka-admin-card" style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
        <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap">
          <select v-model="mediaTypeFilter" class="ka-input" style="width: 130px" @change="loadAllMedia">
            <option value="all">全部媒体</option>
            <option value="image">仅图片</option>
            <option value="video">仅视频</option>
          </select>
          <select v-model="mediaUserFilter" class="ka-input" style="width: 160px" @change="loadAllMedia">
            <option value="">全部用户</option>
            <option v-for="u in users" :key="u.id" :value="u.id">{{ u.username }} ({{ u.role === 'admin' ? '管' : '用' }})</option>
          </select>
        </div>
        <span style="font-size: 12px; color: var(--st-text-3)">共 {{ mediaTotal }} 项资产</span>
      </div>

      <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 12px">
        <article v-for="m in allMedia" :key="`${m.user_id}-${m.id}`" class="ka-admin-card" style="padding: 10px; display: grid; gap: 8px">
          <video v-if="m.media_type === 'video'" :src="m.url" controls preload="metadata" style="width: 100%; height: 140px; object-fit: cover; border-radius: 8px; background: #000"></video>
          <img v-else :src="m.url" :alt="m.name" style="width: 100%; height: 140px; object-fit: cover; border-radius: 8px; background: var(--st-bg)" />
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 12px">
            <strong>{{ m.username }}</strong>
            <span class="ka-pill" :class="{ ok: m.keep_forever }">{{ m.keep_forever ? '永久保留' : fmtCountdown(m.expires_at) }}</span>
          </div>
          <div style="font-size: 11px; color: var(--st-text-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
            {{ m.name }} · {{ formatBytes(m.bytes) }}
          </div>
          <div style="display: flex; gap: 6px">
            <button v-if="m.role !== 'admin'" type="button" class="ka-btn sm" style="flex: 1" @click="toggleMediaPin(m)">
              {{ m.keep_forever ? '取消永久' : '设为永久' }}
            </button>
            <button type="button" class="ka-btn sm danger" style="flex: 1" @click="deleteAdminMedia(m)">删除</button>
          </div>
        </article>
      </div>
    </div>

    <!-- 6. SITE & REGISTRATION SETTINGS -->
    <div v-else-if="tab === 'site'" style="display: grid; gap: 14px">
      <form class="ka-admin-card" style="display: grid; gap: 12px" @submit.prevent="saveSiteSettings">
        <strong style="font-size: 14px">站点、注册与安全策略</strong>
        <div class="ka-field-row" style="flex-wrap: wrap; gap: 12px">
          <label class="ka-field" style="flex: 1; min-width: 180px">
            <span class="ka-label">站点标题</span>
            <input v-model.trim="settingsForm.site_title" class="ka-input" maxlength="48" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 180px">
            <span class="ka-label">注册模式</span>
            <select v-model="settingsForm.registration_mode" class="ka-input">
              <option value="open">开放自助注册</option>
              <option value="invite">仅限邀请码注册</option>
              <option value="closed">关闭注册（仅管理员新建）</option>
            </select>
          </label>
        </div>
        <label class="ka-field">
          <span class="ka-label">全站公告栏（留空不显示）</span>
          <input v-model="settingsForm.announcement" class="ka-input" maxlength="500" placeholder="例如：普通用户作品将在 2 天后自动清理，请及时下载保存。" />
        </label>
        <div class="ka-field-row" style="flex-wrap: wrap; gap: 12px">
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">登录失败触发验证码次数</span>
            <input v-model.number="settingsForm.captcha_on_login_failures" type="number" min="0" max="20" class="ka-input" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">普通用户默认空间配额 (MB)</span>
            <input v-model.number="settingsForm.default_storage_quota_mb" type="number" min="100" class="ka-input" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">普通用户最大生成并发数</span>
            <input v-model.number="settingsForm.max_user_concurrency" type="number" min="1" max="16" class="ka-input" />
            <small style="color: var(--st-text-3)">每个普通账号独立计算（图片和视频共用，含排队）。同一模型、同一连接可用满名额；管理员使用下方独立并发上限。</small>
          </label>
        </div>
        <div style="display: flex; gap: 10px; flex-wrap: wrap">
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">管理员总并发上限</span>
            <input v-model.number="settingsForm.max_job_concurrency" type="number" min="1" max="64" class="ka-input" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">管理员同模型并发上限</span>
            <input v-model.number="settingsForm.max_model_concurrency" type="number" min="1" max="64" class="ka-input" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 160px">
            <span class="ka-label">管理员同连接并发上限</span>
            <input v-model.number="settingsForm.max_connection_concurrency" type="number" min="1" max="64" class="ka-input" />
          </label>
        </div>
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px">
            <input type="checkbox" v-model="settingsForm.captcha_on_register" />
            <span>注册时要求图形验证码（防脚本刷号）</span>
          </label>
          <button type="submit" class="ka-btn sm primary">保存站点设置</button>
        </div>
      </form>

      <form class="ka-admin-card" style="display: grid; gap: 12px" @submit.prevent="saveOAuthConfig">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
          <div>
            <strong style="font-size: 14px">主站 New API OAuth 2.0 授权登录与密钥同步</strong>
            <div style="font-size: 11.5px; color: var(--st-text-3); margin-top: 2px">
              工作台回调地址（填入主站旁挂 OAuth 服务的允许名单）：<code>{{ oauthCallbackUrl }}</code>
            </div>
          </div>
          <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 600">
            <input type="checkbox" v-model="oauthForm.oauth_enabled" />
            <span>启用 OAuth 登录</span>
          </label>
        </div>

        <div class="ka-field-row" style="flex-wrap: wrap; gap: 10px">
          <label class="ka-field" style="flex: 1; min-width: 170px">
            <span class="ka-label">主站名称（按钮展示）</span>
            <input v-model.trim="oauthForm.oauth_provider_name" class="ka-input" maxlength="40" placeholder="小安主站" />
          </label>
          <label class="ka-field" style="flex: 2; min-width: 240px">
            <span class="ka-label">主站 OAuth 基础地址</span>
            <input v-model.trim="oauthForm.oauth_base_url" class="ka-input" placeholder="https://app.22codex.xyz/oauth2" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 180px">
            <span class="ka-label">Client ID</span>
            <input v-model.trim="oauthForm.oauth_client_id" class="ka-input" placeholder="xiaoan-studio" />
          </label>
        </div>

        <div class="ka-field-row" style="flex-wrap: wrap; gap: 10px">
          <label class="ka-field" style="flex: 1; min-width: 200px">
            <span class="ka-label">Client Secret {{ oauthHasSecret ? '（已加密保存，留空不修改）' : '' }}</span>
            <input v-model="oauthForm.oauth_client_secret" type="password" class="ka-input" autocomplete="off" :placeholder="oauthHasSecret ? '留空保持原密钥不变' : '粘贴主站 OAuth Client Secret'" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 200px">
            <span class="ka-label">授权权限 Scopes</span>
            <input v-model.trim="oauthForm.oauth_scopes" class="ka-input" placeholder="profile quota tokens" />
          </label>
          <label class="ka-field" style="flex: 1; min-width: 200px">
            <span class="ka-label">主站充值跳转地址</span>
            <input v-model.trim="oauthForm.oauth_topup_url" class="ka-input" placeholder="https://app.22codex.xyz/console/topup" />
          </label>
        </div>

        <div style="display: flex; gap: 14px; flex-wrap: wrap; align-items: center; justify-content: space-between">
          <div style="display: flex; gap: 14px; flex-wrap: wrap; font-size: 12.5px">
            <label style="display: inline-flex; align-items: center; gap: 6px">
              <input type="checkbox" v-model="oauthForm.oauth_auto_register" />
              <span>允许首次 OAuth 登录用主站资料快捷注册并绑定</span>
            </label>
            <label style="display: inline-flex; align-items: center; gap: 6px">
              <input type="checkbox" v-model="oauthForm.oauth_allow_token_sync" />
              <span>允许拉取并同步用户主站 Key</span>
            </label>
            <label style="display: inline-flex; align-items: center; gap: 6px">
              <input type="checkbox" v-model="oauthForm.oauth_only_login" />
              <span>仅允许主站 OAuth 登录（隐藏本地自助注册）</span>
            </label>
          </div>
          <button type="submit" class="ka-btn sm primary">保存 OAuth 配置</button>
        </div>
      </form>

      <div class="ka-admin-card" style="display: grid; gap: 12px">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <strong style="font-size: 14px">邀请码管理</strong>
          <form style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap" @submit.prevent="createInvite">
            <input v-model.number="newInvite.max_uses" type="number" min="1" max="1000" class="ka-input" style="width: 90px" placeholder="可用次数" />
            <input v-model.number="newInvite.valid_days" type="number" min="1" max="365" class="ka-input" style="width: 90px" placeholder="有效天数" />
            <input v-model.trim="newInvite.note" class="ka-input" style="width: 150px" placeholder="备注" />
            <button type="submit" class="ka-btn sm primary">生成邀请码</button>
          </form>
        </div>
        <table v-if="invites.length" class="ka-admin-table">
          <thead>
            <tr><th>邀请码</th><th>已用 / 上限</th><th>过期时间</th><th>备注</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="inv in invites" :key="inv.code">
              <td><code>{{ inv.code }}</code></td>
              <td>{{ inv.used_count }} / {{ inv.max_uses }}</td>
              <td>{{ fmtDate(inv.expires_at) || '永久' }}</td>
              <td>{{ inv.note || '-' }}</td>
              <td>{{ inv.disabled ? '已作废' : '有效' }}</td>
              <td>
                <button v-if="!inv.disabled" type="button" class="ka-btn sm danger" @click="disableInvite(inv.code)">作废</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else style="font-size: 12px; color: var(--st-text-3)">暂无邀请码</div>
      </div>
    </div>

    <!-- 7. AUDIT & BACKUP -->
    <div v-else-if="tab === 'audit'" style="display: grid; gap: 14px">
      <div class="ka-admin-card" style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
        <div>
          <strong style="font-size: 14px">数据库热备份与安全审计</strong>
          <p style="margin: 2px 0 0; font-size: 12px; color: var(--st-text-3)">
            所有 API Key 密文绑定 <code>.master.key</code>（或环境变量 <code>XIAOAN_MASTER_KEY</code>），请妥善备份。
          </p>
        </div>
        <a href="/api/admin/backup" download="xiaoan-studio-backup.db" class="ka-btn sm primary">下载 SQLite 备份</a>
      </div>

      <div class="ka-admin-card" style="overflow-x: auto">
        <table class="ka-admin-table">
          <thead>
            <tr><th>时间</th><th>操作者</th><th>动作</th><th>目标</th><th>IP</th><th>详情</th></tr>
          </thead>
          <tbody>
            <tr v-for="log in auditLogs" :key="log.id">
              <td>{{ fmtDate(log.created_at) }}</td>
              <td>{{ log.actor_username || '-' }}</td>
              <td><code>{{ log.action }}</code></td>
              <td>{{ log.target || '-' }}</td>
              <td>{{ log.ip || '-' }}</td>
              <td style="max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ JSON.stringify(log.detail) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { computed, onMounted, reactive, ref } from 'vue'
import SegmentedTabs from './SegmentedTabs.vue'

type AdminTab = 'dashboard' | 'users' | 'submissions' | 'retention' | 'media' | 'site' | 'audit'

const props = defineProps<{
  api: (path: string, opts?: RequestInit) => Promise<any>
  currentUser: any
}>()

const emit = defineEmits<{
  (e: 'refresh-auth'): void
  (e: 'notify', kind: 'success' | 'error' | 'info' | 'warning', msg: string): void
}>()

const tab = ref<AdminTab>('dashboard')
const dashboard = ref<any>({
  users_total: 0, admins_total: 0, disabled_total: 0, pending_submissions: 0,
  images_total: 0, videos_total: 0, total_bytes: 0, admin_bytes: 0, user_bytes: 0,
  expiring_now: { images: 0, videos: 0, freed_bytes: 0 },
  expiring_24h: { images: 0, videos: 0, freed_bytes: 0 },
  disk: { free_bytes: 0, total_bytes: 0, db_bytes: 0 },
  cleanup_logs: [],
})

const users = ref<any[]>([])
const userSearch = ref('')
const userRoleFilter = ref('all')
const newUser = reactive({ username: '', password: '', role: 'user' })
const editingUser = ref<any>(null)
const editUserForm = reactive({
  role: 'user',
  storage_quota_mb: '',
  image_retention_days: '',
  video_retention_days: '',
  exempt_cleanup: false,
  new_password: '',
})

const submissions = ref<any[]>([])
const subStatusFilter = ref('pending')
const subEdits = reactive<Record<string, { title: string; category: string; prompt: string; review_note: string }>>({})

const settingsForm = reactive({
  site_title: '小安工作台',
  announcement: '',
  registration_mode: 'open',
  captcha_on_register: true,
  captcha_on_login_failures: 3,
  default_image_retention_days: 2,
  default_video_retention_days: 2,
  cleanup_starred_assets: true,
  cleanup_interval_minutes: 60,
  default_storage_quota_mb: 2048,
  max_user_concurrency: 2,
  max_job_concurrency: 4,
  max_model_concurrency: 2,
  max_connection_concurrency: 2,
})

const cleanupPreview = ref<any>(null)
const coverStats = ref<any>(null)
const coverOptimizeResult = ref<any>(null)
const optimizingCovers = ref(false)
const oauthHasSecret = ref(false)
const oauthCallbackUrl = typeof window !== 'undefined' ? `${window.location.origin}/api/auth/oauth/callback` : '/api/auth/oauth/callback'
const oauthForm = reactive({
  oauth_enabled: false,
  oauth_provider_name: '小安主站',
  oauth_base_url: 'https://app.22codex.xyz/oauth2',
  oauth_client_id: 'xiaoan-studio',
  oauth_client_secret: '',
  oauth_scopes: 'profile quota tokens',
  oauth_auto_register: true,
  oauth_allow_token_sync: true,
  oauth_only_login: false,
  oauth_topup_url: 'https://app.22codex.xyz/console/topup',
})
const invites = ref<any[]>([])
const newInvite = reactive({ max_uses: 5, valid_days: 7, note: '' })
const allMedia = ref<any[]>([])
const mediaTotal = ref(0)
const mediaTypeFilter = ref('all')
const mediaUserFilter = ref('')
const auditLogs = ref<any[]>([])

const tabOptions = computed(() => [
  { value: 'dashboard', label: '概览' },
  { value: 'users', label: '用户管理' },
  { value: 'submissions', label: '提示词审核', dot: dashboard.value.pending_submissions > 0 },
  { value: 'retention', label: '保留与清理' },
  { value: 'media', label: '全站作品' },
  { value: 'site', label: '站点与注册' },
  { value: 'audit', label: '审计与备份' },
])

async function loadDashboard() {
  const res = await props.api('/api/admin/dashboard')
  dashboard.value = res
  if (res.settings) Object.assign(settingsForm, res.settings)
}

async function loadUsers() {
  const res = await props.api(`/api/admin/users?keyword=${encodeURIComponent(userSearch.value)}&role=${encodeURIComponent(userRoleFilter.value)}`)
  users.value = res?.items || []
}

async function loadSubmissions() {
  const res = await props.api(`/api/prompts/submissions?status=${encodeURIComponent(subStatusFilter.value)}`)
  const items = res?.items || []
  submissions.value = items
  for (const s of items) {
    subEdits[s.id] = {
      title: s.title || '',
      category: s.category || '',
      prompt: s.prompt || '',
      review_note: s.review_note || '',
    }
  }
}

async function loadSettings() {
  const res = await props.api('/api/admin/settings')
  Object.assign(settingsForm, res)
}

async function loadOAuthConfig() {
  try {
    const res = await props.api('/api/admin/oauth-config')
    oauthHasSecret.value = Boolean(res?.has_client_secret)
    oauthForm.oauth_enabled = Boolean(res?.oauth_enabled)
    oauthForm.oauth_provider_name = String(res?.oauth_provider_name || '小安主站')
    oauthForm.oauth_base_url = String(res?.oauth_base_url || 'https://app.22codex.xyz/oauth2')
    oauthForm.oauth_client_id = String(res?.oauth_client_id || '')
    oauthForm.oauth_scopes = String(res?.oauth_scopes || 'profile quota tokens')
    oauthForm.oauth_auto_register = Boolean(res?.oauth_auto_register ?? true)
    oauthForm.oauth_allow_token_sync = Boolean(res?.oauth_allow_token_sync ?? true)
    oauthForm.oauth_only_login = Boolean(res?.oauth_only_login)
    oauthForm.oauth_topup_url = String(res?.oauth_topup_url || 'https://app.22codex.xyz/console/topup')
    oauthForm.oauth_client_secret = ''
  } catch {}
}

async function saveOAuthConfig() {
  try {
    const payload: Record<string, any> = {
      oauth_enabled: oauthForm.oauth_enabled,
      oauth_provider_name: oauthForm.oauth_provider_name,
      oauth_base_url: oauthForm.oauth_base_url,
      oauth_client_id: oauthForm.oauth_client_id,
      oauth_scopes: oauthForm.oauth_scopes,
      oauth_auto_register: oauthForm.oauth_auto_register,
      oauth_allow_token_sync: oauthForm.oauth_allow_token_sync,
      oauth_only_login: oauthForm.oauth_only_login,
      oauth_topup_url: oauthForm.oauth_topup_url,
    }
    if (oauthForm.oauth_client_secret.trim()) {
      payload.oauth_client_secret = oauthForm.oauth_client_secret.trim()
    }
    const res = await props.api('/api/admin/oauth-config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    oauthHasSecret.value = Boolean(res?.has_client_secret)
    oauthForm.oauth_client_secret = ''
    emit('notify', 'success', '主站 OAuth 配置已保存')
    emit('refresh-auth')
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function loadInvites() {
  const res = await props.api('/api/admin/invites')
  invites.value = res?.items || []
}

async function loadAllMedia() {
  if (!users.value.length) await loadUsers()
  const res = await props.api(`/api/admin/media?media_type=${encodeURIComponent(mediaTypeFilter.value)}&user_id=${encodeURIComponent(mediaUserFilter.value)}`)
  allMedia.value = res?.items || []
  mediaTotal.value = Number(res?.total || 0)
}

async function loadAudit() {
  const res = await props.api('/api/admin/audit?limit=120')
  auditLogs.value = res?.items || []
}

async function reloadActiveTab() {
  try {
    if (tab.value === 'dashboard') await loadDashboard()
    else if (tab.value === 'users') await loadUsers()
    else if (tab.value === 'submissions') await loadSubmissions()
    else if (tab.value === 'retention') { await loadSettings(); await loadDashboard(); await loadCoverStats() }
    else if (tab.value === 'media') await loadAllMedia()
    else if (tab.value === 'site') { await loadSettings(); await loadInvites(); await loadOAuthConfig() }
    else if (tab.value === 'audit') await loadAudit()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

function switchTab(next: AdminTab) {
  tab.value = next
  void reloadActiveTab()
}

async function createUser() {
  try {
    await props.api('/api/admin/users/create', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(newUser),
    })
    newUser.username = ''
    newUser.password = ''
    emit('notify', 'success', '用户创建成功')
    await loadUsers()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

function openEditUser(u: any) {
  editingUser.value = u
  editUserForm.role = u.role
  editUserForm.storage_quota_mb = u.storage_quota_mb == null ? '' : String(u.storage_quota_mb)
  editUserForm.image_retention_days = u.image_retention_days == null ? '' : String(u.image_retention_days)
  editUserForm.video_retention_days = u.video_retention_days == null ? '' : String(u.video_retention_days)
  editUserForm.exempt_cleanup = Boolean(u.exempt_cleanup)
  editUserForm.new_password = ''
}

async function saveEditUser() {
  if (!editingUser.value) return
  try {
    await props.api('/api/admin/users/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        id: editingUser.value.id,
        role: editUserForm.role,
        storage_quota_mb: editUserForm.storage_quota_mb === '' ? null : Number(editUserForm.storage_quota_mb),
        image_retention_days: editUserForm.image_retention_days === '' ? null : Number(editUserForm.image_retention_days),
        video_retention_days: editUserForm.video_retention_days === '' ? null : Number(editUserForm.video_retention_days),
        exempt_cleanup: editUserForm.exempt_cleanup,
        ...(editUserForm.new_password ? { new_password: editUserForm.new_password } : {}),
      }),
    })
    editingUser.value = null
    emit('notify', 'success', '用户信息已更新')
    await loadUsers()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function toggleUserStatus(u: any) {
  try {
    const next = u.status === 'active' ? 'disabled' : 'active'
    await props.api('/api/admin/users/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: u.id, status: next }),
    })
    emit('notify', 'success', next === 'disabled' ? `已禁用 ${u.username} 并清除登录态` : `已启用 ${u.username}`)
    await loadUsers()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function deleteUser(u: any) {
  if (!window.confirm(`确定删除用户 ${u.username} 及其全部本地作品文件吗？此操作不可恢复。`)) return
  try {
    await props.api('/api/admin/users/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: u.id, delete_files: true }),
    })
    emit('notify', 'success', `已删除用户 ${u.username}`)
    await loadUsers()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function approveSubmission(id: string) {
  try {
    const patch = subEdits[id] || {}
    await props.api('/api/admin/submissions/approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, ...patch }),
    })
    emit('notify', 'success', '已审核通过并发布到「提示词模板」')
    emit('refresh-auth')
    await loadSubmissions()
    await loadDashboard()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function rejectSubmission(id: string) {
  try {
    const patch = subEdits[id] || { review_note: '' }
    await props.api('/api/admin/submissions/reject', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, review_note: patch.review_note }),
    })
    emit('notify', 'info', '已拒绝该投稿')
    emit('refresh-auth')
    await loadSubmissions()
    await loadDashboard()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function saveRetentionSettings() {
  try {
    await props.api('/api/admin/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        default_image_retention_days: settingsForm.default_image_retention_days,
        default_video_retention_days: settingsForm.default_video_retention_days,
        cleanup_starred_assets: settingsForm.cleanup_starred_assets,
        cleanup_interval_minutes: settingsForm.cleanup_interval_minutes,
      }),
    })
    emit('notify', 'success', '自动清理保留策略已保存')
    await loadDashboard()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function previewCleanup() {
  try {
    cleanupPreview.value = await props.api('/api/admin/cleanup/preview')
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function runCleanupNow() {
  if (!window.confirm('确认立即清理所有已到期普通用户的图片与视频吗？（管理员资产不会被删除）')) return
  try {
    cleanupPreview.value = await props.api('/api/admin/cleanup/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: false }),
    })
    emit('notify', 'success', `清理完成，释放 ${formatBytes(cleanupPreview.value.freed_bytes || 0)}`)
    await loadDashboard()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function loadCoverStats() {
  try {
    coverStats.value = await props.api('/api/admin/prompts/cover-stats')
  } catch {
    coverStats.value = null
  }
}

async function optimizePromptCovers() {
  optimizingCovers.value = true
  try {
    const res = await props.api('/api/admin/prompts/optimize-covers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    })
    coverOptimizeResult.value = res
    emit('notify', 'success', `存量封面优化完成，释放 ${formatBytes(res?.saved_bytes || 0)}`)
    await loadCoverStats()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  } finally {
    optimizingCovers.value = false
  }
}

async function toggleMediaPin(m: any) {
  try {
    await props.api('/api/admin/media/pin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: m.user_id, id: m.id, keep_forever: !m.keep_forever }),
    })
    await loadAllMedia()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function deleteAdminMedia(m: any) {
  if (!window.confirm(`确定删除 ${m.username} 的文件 ${m.name} 吗？`)) return
  try {
    await props.api('/api/admin/media/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items: [{ user_id: m.user_id, id: m.id }] }),
    })
    emit('notify', 'success', '文件已删除')
    await loadAllMedia()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function saveSiteSettings() {
  try {
    await props.api('/api/admin/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        site_title: settingsForm.site_title,
        announcement: settingsForm.announcement,
        registration_mode: settingsForm.registration_mode,
        captcha_on_register: settingsForm.captcha_on_register,
        captcha_on_login_failures: settingsForm.captcha_on_login_failures,
        default_storage_quota_mb: settingsForm.default_storage_quota_mb,
        max_user_concurrency: settingsForm.max_user_concurrency,
        max_job_concurrency: settingsForm.max_job_concurrency,
        max_model_concurrency: settingsForm.max_model_concurrency,
        max_connection_concurrency: settingsForm.max_connection_concurrency,
      }),
    })
    emit('notify', 'success', '站点与安全设置已保存')
    emit('refresh-auth')
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function createInvite() {
  try {
    await props.api('/api/admin/invites/create', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(newInvite),
    })
    newInvite.note = ''
    emit('notify', 'success', '邀请码已生成')
    await loadInvites()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

async function disableInvite(code: string) {
  try {
    await props.api('/api/admin/invites/disable', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code }),
    })
    await loadInvites()
  } catch (err: any) {
    emit('notify', 'error', String(err?.message || err))
  }
}

function formatBytes(v: number) {
  const n = Number(v || 0)
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function fmtDate(iso: string) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

function fmtCountdown(expiresIso: string) {
  if (!expiresIso) return '永久保留'
  const diff = Date.parse(expiresIso) - Date.now()
  if (diff <= 0) return '即将清理'
  const hours = Math.floor(diff / 3600_000)
  const days = Math.floor(hours / 24)
  if (days >= 1) return `剩 ${days}天${hours % 24}时`
  return `剩 ${Math.max(1, hours)} 小时`
}

onMounted(() => {
  void loadDashboard()
})
</script>

<style scoped>
.ka-admin-inner {
  display: grid;
  gap: 16px;
  align-content: start;
  max-width: 1440px;
}
.ka-admin-tabs-row {
  display: flex;
  align-items: center;
  overflow-x: auto;
  max-width: 100%;
  padding-bottom: 2px;
}
.ka-admin-stat {
  display: grid;
  gap: 4px;
  padding: 12px 14px;
  border-radius: 12px;
  background: var(--st-surface);
  border: 1px solid var(--st-border);
}
.ka-admin-stat small {
  font-size: 11.5px;
  color: var(--st-text-3);
}
.ka-admin-stat strong {
  font-size: 18px;
  font-weight: 700;
  color: var(--st-text-1);
}
.ka-admin-stat span {
  font-size: 11.5px;
  color: var(--st-text-3);
}
.ka-admin-card {
  padding: 14px;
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
