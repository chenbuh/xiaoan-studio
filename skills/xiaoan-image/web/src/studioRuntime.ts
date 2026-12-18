import { openDB, type IDBPDatabase } from 'idb'
import JSZip from 'jszip'
import {
  BUILTIN_VIDEO_SPECS,
  classifyModelKind,
  imageModelProtocol,
  inferDetectedGroups,
  DEFAULT_IMAGE_MODEL,
  H3_VIDEO_MODELS,
  IMAGE_MODELS,
  JSON_VIDEO_MODELS,
  isDataImageUrl,
  isH3VideoModel,
  isImageModel,
  isJsonVideoModel,
  partitionModels,
  seedreamReferences,
  updateDynamicModelCatalog,
  videoModelSpec,
  type CatalogModelEntry,
} from './imageModels'
import { SEEDREAM_TASKS } from './seedream'
import { imageJobBody, requestImageOutputs, loadImageOutput } from './asyncImages'
import { happywanBody, happywanDownload } from './happywan'
import { extractSdjVideoUrl, sdjVideoBody, sdjVideoDownload } from './sdjVideo'
import { h3VideoBody, h3VideoDownload, extractH3Warning, extractH3Error } from './h3Video'

export type RuntimeMode = 'local' | 'browser'

export interface StudioRuntime {
  readonly mode: RuntimeMode
  request(path: string, options?: RequestInit): Promise<any>
  archive(payload: Record<string, unknown>): Promise<Blob>
  promptPreview(item: { id: string; preview?: string }): string
  downloadUrl(url: string): string
  dispose(): void
}

type ServerPresetEntry = {
  id: string
  name: string
  proxy_base: string
  display_url: string
  allowed_models: string[]
  max_concurrency: number
}

type HydratedPreset = ServerPresetEntry & {
  default_model: string
  models: string[]
  video_models: string[]
  chat_models: string[]
  all_models: string[]
  detected_groups: string[]
  models_synced_at: string
}

type StoredConnection = {
  id: string
  name: string
  base_url: string
  default_model: string
  models: string[]
  video_models?: string[]
  chat_models?: string[]
  all_models?: string[]
  detected_groups?: string[]
  m2a_protocol?: boolean
  is_preset?: boolean
  requires_new_key?: boolean
  max_concurrency?: number
  models_synced_at: string
  key_hint: string
  key_cipher?: ArrayBuffer
  key_iv?: Uint8Array
  created_at: string
}

type StoredImage = {
  id: string
  media_type?: 'image' | 'video'
  is_reference_only?: boolean
  reference_ids?: string[]
  reference_images?: string[]
  layer?: Record<string, unknown>
  submitted_aspect_ratio?: string
  submitted_image_size?: string
  name: string
  bytes: number
  created_at: string
  blob: Blob
  prompt: string
  model: string
  protocol: string
  mode: string
  remote_url?: string
  resolution?: string
  aspect_ratio?: string
  seconds?: number
  connection_id?: string
  connection_name?: string
  width?: number
  height?: number
  duration_seconds?: number
  job_id: string
  batch_id?: string
  size?: string
  project_id?: string
  starred?: boolean
}

export type StoredProjectFolder = {
  id: string
  name: string
  created_at: string
  updated_at: string
}

type PromptLibrary = {
  items: Array<Record<string, any>>
  sources: Array<Record<string, any>>
  synced_at: string
  registry?: {
    url?: string
    revision?: string
    generated_at?: string
  }
}

const DB_NAME = 'xiaoan-prompt-studio'
const DB_VERSION = 2
export const DEFAULT_BASE_URL = 'https://app.22codex.xyz'
const DEFAULT_MODEL = DEFAULT_IMAGE_MODEL
const MY_PROMPTS_KEY = 'my-prompts-v1'
const encoder = new TextEncoder()
const decoder = new TextDecoder()

function imageCatalogEntry(id: string): CatalogModelEntry {
  const protocol = imageModelProtocol(id)!
  const endpoint = protocol === 'seedream' ? SEEDREAM_TASKS : protocol === 'gemini' ? '/v1beta/models/' + id + ':generateContent' : '/v1/images/generations'
  return { id, kind: 'image', protocol, groups: [protocol === 'seedream' ? 'Seedream官方' : protocol === 'gemini' ? 'Gemini' : 'GPT Image'], endpoints: [endpoint], tags: ['生图'], description: id }
}

function dedupeVideoModels(items: Iterable<string>): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const raw of items) {
    const trimmed = String(raw || '').trim()
    if (!trimmed) continue
    const canonical = isH3VideoModel(trimmed) ? 'MiniMax-H3' : trimmed
    const key = canonical.toLocaleLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    out.push(canonical)
  }
  return out
}

function visibleConnectionModels(record: Pick<StoredConnection, 'models' | 'video_models' | 'chat_models' | 'all_models' | 'default_model'>, baseUrl?: string) {
  const priorImages = record.models || []
  const keep = (id: string) => isImageModel(id) || (!priorImages.includes(id) && classifyModelKind(id) !== null)
  const priorIds = [...priorImages, ...(record.all_models || []), ...(record.video_models || []), ...(record.chat_models || [])]
  const models = baseUrl === DEFAULT_BASE_URL ? [...IMAGE_MODELS] : [...new Set(priorIds.filter(isImageModel))]
  let videos = dedupeVideoModels((record.video_models || []).filter((id) => !isImageModel(id) && keep(id)))
  if (baseUrl === DEFAULT_BASE_URL) {
    videos = dedupeVideoModels([...videos, 'happywan', ...JSON_VIDEO_MODELS, ...H3_VIDEO_MODELS])
  } else if (priorIds.includes('happywan') && !videos.includes('happywan')) {
    videos.push('happywan')
  }
  return {
    models, video_models: videos,
    chat_models: (record.chat_models || []).filter((id) => id !== 'happywan' && !isJsonVideoModel(id) && !isH3VideoModel(id) && !isImageModel(id) && keep(id)),
    all_models: [...new Set([...(record.all_models || []).filter(keep).map((m) => (isH3VideoModel(m) ? 'MiniMax-H3' : m)), ...models, ...videos])],
    default_model: record.default_model && keep(record.default_model) ? record.default_model : DEFAULT_MODEL,
  }
}

function nowIso() {
  return new Date().toISOString()
}

function randomId() {
  return crypto.randomUUID().replaceAll('-', '')
}

interface EphemeralMediaEntry {
  blob: Blob
  filename: string
  createdAt: number
}

const EPHEMERAL_MEDIA_TTL_MS = 30 * 60 * 1000
const ephemeralMediaStore = new Map<string, EphemeralMediaEntry>()

export function registerEphemeralMediaBlob(blob: Blob, filename = ''): string {
  const now = Date.now()
  for (const [key, item] of ephemeralMediaStore.entries()) {
    if (now - item.createdAt > EPHEMERAL_MEDIA_TTL_MS) ephemeralMediaStore.delete(key)
  }
  const fallbackName = blob instanceof File && blob.name ? blob.name : 'media.bin'
  const safeName = String(filename || fallbackName).trim().replace(/[^A-Za-z0-9._\-\u4e00-\u9fa5]/g, '_') || 'media.bin'
  const token = `blob-ref:${randomId()}`
  ephemeralMediaStore.set(token, { blob, filename: safeName, createdAt: now })
  return token
}

export function releaseEphemeralMediaRefs(values: Iterable<unknown>) {
  for (const val of values) {
    const token = String(val || '').trim()
    if (token.startsWith('blob-ref:')) ephemeralMediaStore.delete(token)
  }
}

export function deriveSmartJobTitle(prompt: unknown, customFilename: unknown = '', mediaType: 'image' | 'video' = 'image'): string {
  const rawName = String(customFilename || '').trim()
  const generic = new Set(['generated', 'video', 'image', 'output', 'agent-image', 'agent-video', '创作任务', '视频任务', '未命名任务'])
  const isAutoSlug = /^(generated|video|image|output|agent-image|agent-video)(?:[-_][A-Za-z0-9_-]+)+$/i.test(rawName)
  if (rawName && !generic.has(rawName.toLowerCase()) && !isAutoSlug && !/^(创作任务|视频任务|历史任务)\s+[A-Za-z0-9_-]+$/i.test(rawName)) {
    return rawName.slice(0, 48)
  }
  let txt = String(prompt || '').trim()
  txt = txt.replace(/(<Picture\s*\d+>|@图\d+|\*\*|`)/gi, ' ')
  txt = txt.replace(/^(请帮我|帮我|请|麻烦)?(生成|画|制作|创作|渲染|做)(一张|一幅|一个|一段|一组|只|个)?/u, '').trim()
  const firstClause = txt.split(/[\r\n，,。！？!?;；:：—|]+/)[0]?.replace(/\s+/g, ' ').trim() || ''
  if (firstClause) {
    return firstClause.length > 19 ? `${firstClause.slice(0, 18)}…` : firstClause
  }
  return mediaType === 'video' ? '首帧生视频' : '参考图创作'
}

function plainRecord(value: unknown): value is Record<string, any> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function parsePromptVaultCompletion(rawContent: string, fallbackTitle = 'AI 定制提示词') {
  const text = String(rawContent || '').trim()
  const blockMatch = text.match(/```(?:xiaoan-prompt|json)\s*([\s\S]*?)```/i)
  if (blockMatch) {
    try {
      const parsed = JSON.parse(blockMatch[1].trim())
      if (plainRecord(parsed) && typeof parsed.prompt === 'string' && parsed.prompt.trim()) {
        return {
          title: String(parsed.title || fallbackTitle).trim(),
          prompt: parsed.prompt.trim(),
          aspect_ratio: String(parsed.aspect_ratio || '').trim(),
          category: String(parsed.category || '').trim(),
          tags: Array.isArray(parsed.tags) ? parsed.tags.map((t: unknown) => String(t).trim()).filter(Boolean).slice(0, 8) : [],
          image_model: String(parsed.image_model || '').trim(),
          reference_image_urls: Array.isArray(parsed.reference_image_urls)
            ? parsed.reference_image_urls.map(String).filter((u) => /^https?:\/\//i.test(u))
            : [],
          explanation: text.replace(blockMatch[0], '').trim(),
        }
      }
    } catch {}
  }
  const cleanPrompt = text.replace(/^```[a-z-]*\n?/i, '').replace(/\n?```$/i, '').trim()
  return {
    title: fallbackTitle,
    prompt: cleanPrompt,
    aspect_ratio: '',
    category: '',
    tags: [] as string[],
    image_model: '',
    reference_image_urls: [] as string[],
    explanation: '',
  }
}

function nonnegativeInteger(value: unknown, fallback = 0) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? Math.max(0, Math.trunc(parsed)) : fallback
}

function continuationState(job?: Record<string, any>) {
  if (!job) {
    const result = { requested: 0, succeeded: 0, failed: 0, duration_seconds: 0, images: [], failures: [], batches: [] }
    return { result, batches: [] as Array<Record<string, any>> }
  }
  const rawResult = job.result && typeof job.result === 'object' ? structuredClone(job.result) : {}
  const images = Array.isArray(rawResult.images) ? rawResult.images.map((image: any) => ({ ...image })) : []
  const failures = Array.isArray(rawResult.failures) ? rawResult.failures.map((failure: any) => ({ ...failure })) : []
  const requested = nonnegativeInteger(rawResult.requested, nonnegativeInteger(job.count, images.length + failures.length))
  const legacyBatchId = String(job.batch_id || `${job.id || 'legacy'}-initial`)
  images.forEach((image: Record<string, any>, index: number) => {
    image.index ||= index + 1
    image.batch_index ||= index + 1
    image.batch_id ||= legacyBatchId
    image.prompt ??= String(job.prompt || '')
    image.model ??= String(job.model || '')
    image.size ??= String(job.size || '')
    image.mode ??= String(rawResult.mode || job.mode || '')
    image.protocol ??= String(rawResult.protocol || job.protocol || '')
    image.connection_id ??= String(job.connection_id || '')
    image.connection_name ??= String(job.connection_name || '')
    image.created_at ??= String(job.completed_at || job.created_at || '')
  })
  let batches = Array.isArray(rawResult.batches) ? rawResult.batches.map((batch: any) => ({ ...batch })) : []
  if (!batches.length && (requested || images.length || failures.length)) {
    batches = [{
      id: legacyBatchId,
      status: String(job.status || 'completed'),
      created_at: String(job.created_at || ''),
      completed_at: String(job.completed_at || ''),
      prompt: String(job.prompt || ''),
      model: String(job.model || ''),
      size: String(job.size || ''),
      mode: String(rawResult.mode || job.mode || ''),
      protocol: String(rawResult.protocol || job.protocol || ''),
      connection_id: String(job.connection_id || ''),
      connection_name: String(job.connection_name || ''),
      count: requested,
      concurrency: nonnegativeInteger(job.concurrency, 1),
      succeeded: nonnegativeInteger(rawResult.succeeded, images.length),
      failed: nonnegativeInteger(rawResult.failed, failures.length),
      duration_seconds: Number(rawResult.duration_seconds || 0),
    }]
  }
  const result = {
    ...rawResult,
    requested,
    succeeded: nonnegativeInteger(rawResult.succeeded, images.length),
    failed: nonnegativeInteger(rawResult.failed, failures.length),
    duration_seconds: Number(rawResult.duration_seconds || 0),
    images,
    failures,
    batches,
  }
  delete result.current_batch
  return { result, batches }
}

function mergeGenerationBatch(
  previousResult: Record<string, any>,
  previousBatches: Array<Record<string, any>>,
  batch: Record<string, any>,
  batchResult: Record<string, any>,
  status: string,
) {
  const previousImages = Array.isArray(previousResult.images) ? previousResult.images.map((image: any) => ({ ...image })) : []
  const previousFailures = Array.isArray(previousResult.failures) ? previousResult.failures.map((failure: any) => ({ ...failure })) : []
  const offset = previousImages.reduce((maximum: number, image: any) => Math.max(maximum, nonnegativeInteger(image.index)), 0)
  const currentImages = (Array.isArray(batchResult.images) ? batchResult.images : []).map((rawImage: any, index: number) => ({
    ...rawImage,
    index: offset + index + 1,
    batch_index: nonnegativeInteger(rawImage.index, index + 1) || index + 1,
    batch_id: batch.id,
    prompt: batch.prompt,
    model: batch.model,
    size: rawImage.size || batch.size,
    mode: batchResult.mode || batch.mode || '',
    protocol: batchResult.protocol || batch.protocol || '',
    connection_id: batch.connection_id || '',
    connection_name: batch.connection_name || '',
    created_at: rawImage.created_at || batch.completed_at || batch.created_at || '',
  }))
  const currentFailures = (Array.isArray(batchResult.failures) ? batchResult.failures : []).map((rawFailure: any, index: number) => ({
    ...rawFailure,
    index: nonnegativeInteger(rawFailure.index, index + 1) || index + 1,
    batch_id: batch.id,
  }))
  const currentSucceeded = nonnegativeInteger(batchResult.succeeded, currentImages.length)
  const currentFailed = nonnegativeInteger(batchResult.failed, currentFailures.length)
  const batchSummary = {
    ...batch,
    status,
    protocol: batchResult.protocol || batch.protocol || '',
    mode: batchResult.mode || batch.mode || '',
    succeeded: currentSucceeded,
    failed: currentFailed,
    duration_seconds: Number(batchResult.duration_seconds || 0),
  }
  return {
    protocol: batchResult.protocol || batch.protocol || previousResult.protocol || '',
    mode: batchResult.mode || batch.mode || previousResult.mode || '',
    model: batch.model,
    requested: nonnegativeInteger(previousResult.requested) + nonnegativeInteger(batch.count),
    concurrency: batch.concurrency || 1,
    succeeded: nonnegativeInteger(previousResult.succeeded, previousImages.length) + currentSucceeded,
    failed: nonnegativeInteger(previousResult.failed, previousFailures.length) + currentFailed,
    duration_seconds: Math.round((Number(previousResult.duration_seconds || 0) + Number(batchResult.duration_seconds || 0)) * 10) / 10,
    images: [...previousImages, ...currentImages],
    failures: [...previousFailures, ...currentFailures],
    batches: [...previousBatches.map((item) => ({ ...item })), batchSummary],
    current_batch: batchSummary,
  }
}

function parseBody(options: RequestInit) {
  if (!options.body) return {}
  if (typeof options.body !== 'string') throw new Error('浏览器运行时只接受 JSON 请求')
  return JSON.parse(options.body)
}

function isPresetProxyUrl(value: unknown): boolean {
  return typeof value === 'string' && /^\/api\/preset\/[a-zA-Z0-9_-]+\/?$/.test(value)
}

function isOfficialBase(value: unknown): boolean {
  return typeof value === 'string' && /^https:\/\/app\.22codex\.xyz(?::443)?(?:\/v1)?\/?$/i.test(value.trim())
}

const personalBaseFields = ['base_url', 'baseUrl', 'baseURL', 'api_base', 'apiBase', 'api_base_url', 'apiBaseUrl', 'apiBaseURL', 'api_url', 'apiUrl', 'endpoint', 'url']

function validatePersonalBase(payload: Record<string, unknown>) {
  for (const field of personalBaseFields) {
    const value = payload[field]
    if (value != null && value !== '' && !isOfficialBase(value)) throw new Error('个人连接的接口地址固定为 ' + DEFAULT_BASE_URL)
  }
}

function personalConnectionView(connection: StoredConnection): StoredConnection {
  const fields = connection as unknown as Record<string, unknown>
  const hasOtherBase = personalBaseFields.some((key) => fields[key] != null && fields[key] !== '' && !isOfficialBase(fields[key]))
  if (!hasOtherBase && isOfficialBase(connection.base_url) && !connection.is_preset) {
    return connection.base_url === DEFAULT_BASE_URL ? connection : { ...connection, base_url: DEFAULT_BASE_URL }
  }
  return {
    id: connection.id, name: connection.name, created_at: connection.created_at,
    base_url: DEFAULT_BASE_URL, default_model: DEFAULT_MODEL, models: [], video_models: [], chat_models: [], all_models: [],
    detected_groups: [], models_synced_at: '', key_hint: '', requires_new_key: true,
  }
}

function validateApiKey(key: string): string {
  if (/[^\x21-\x7e]/.test(key)) {
    throw new Error('API Key 格式有误，请从接口平台重新复制完整密钥，粘贴到设置的 API Key 栏（仅密钥，不含备注或空格）。')
  }
  return key
}

function authHeaders(baseUrl: unknown, apiKey: string, extra: Record<string, string> = {}): Record<string, string> {
  if (isPresetProxyUrl(baseUrl)) {
    return { 'X-Klong-Preset': '1', ...extra }
  }
  return { Authorization: `Bearer ${validateApiKey(apiKey)}`, ...extra }
}

function authCredentials(baseUrl: unknown): RequestCredentials {
  return isPresetProxyUrl(baseUrl) ? 'same-origin' : 'omit'
}

function matchesAllowedModels(modelId: string, patterns: string[]): boolean {
  if (!patterns.length) return true
  const target = modelId.trim()
  if (!target) return false
  return patterns.some((rawPat) => {
    const pat = String(rawPat || '').trim()
    if (!pat) return false
    const regexStr = '^' + pat.replace(/[.+?^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*') + '$'
    return new RegExp(regexStr, 'i').test(target)
  })
}

function cleanBaseUrl(value: unknown) {
  if (isPresetProxyUrl(value)) return String(value).replace(/\/$/, '')
  if (!isOfficialBase(value)) throw new Error('接口地址无效')
  return DEFAULT_BASE_URL
}

function apiUrl(baseUrl: unknown, path: string) {
  if (!path.startsWith('/')) throw new Error('API endpoint path must start with /')
  return `${cleanBaseUrl(baseUrl)}${path}`
}

async function responseError(response: Response) {
  const bytes = new Uint8Array(await response.arrayBuffer())
  const contentType = response.headers.get('Content-Type') || ''
  const charset = contentType.match(/charset\s*=\s*["']?([^;\s"']+)/i)?.[1] || ''
  const encodings = Array.from(new Set([charset, 'utf-8', 'gb18030'].filter(Boolean)))
  let text = ''
  for (const encoding of encodings) {
    try {
      text = new TextDecoder(encoding, { fatal: true }).decode(bytes)
      break
    } catch {}
  }
  if (!text) text = new TextDecoder('utf-8').decode(bytes)
  const body = (() => {
    try { return JSON.parse(text) } catch { return null }
  })()
  if (response.status === 403 && (body?.error_code === 1010 || body?.error_name === 'browser_signature_banned'
    || /\b(?:error(?:\s+code)?\s*[:#]?\s*1010|browser_signature_banned)\b/i.test(text))) {
    const ray = [body?.ray_id, response.headers.get('cf-ray'), body?.instance]
      .find((id) => typeof id === 'string' && /^[0-9a-f]{16}(?:-[a-z0-9]{2,8})?$/i.test(id))
    return new Error('Cloudflare 1010：站点拒绝了当前客户端。请联系接口站点管理员。' + (ray ? ' Ray ID: ' + ray : ''))
  }
  const message = body?.error?.message || body?.error || body?.message || `HTTP ${response.status}`
  return new Error(String(message === `HTTP ${response.status}` && text.trim() ? text.trim().slice(0, 1000) : message))
}

function httpUrl(value: unknown) {
  const raw = String(value || '').trim()
  try {
    const parsed = new URL(raw)
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : ''
  } catch {
    return ''
  }
}

async function imageDimensions(blob: Blob): Promise<{ width?: number; height?: number }> {
  try {
    const bitmap = await createImageBitmap(blob)
    const dimensions = { width: bitmap.width, height: bitmap.height }
    bitmap.close()
    return dimensions
  } catch {
    return {}
  }
}

function openStudioDatabase() {
  return openDB(DB_NAME, DB_VERSION, {
    upgrade(database) {
      if (!database.objectStoreNames.contains('settings')) database.createObjectStore('settings')
      for (const name of ['connections', 'jobs', 'images', 'agent_sessions']) {
        if (!database.objectStoreNames.contains(name)) database.createObjectStore(name, { keyPath: 'id' })
      }
    },
  })
}

async function encryptionKey(db: IDBPDatabase): Promise<CryptoKey> {
  const existing = await db.get('settings', 'crypto-key')
  if (existing) return existing
  const candidate = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
  // Another tab may have initialized its first connection while WebCrypto was running.
  const tx = db.transaction('settings', 'readwrite')
  const current = await tx.store.get('crypto-key')
  if (!current) await tx.store.put(candidate, 'crypto-key')
  await tx.done
  return current || candidate
}

async function encryptKey(db: IDBPDatabase, value: string) {
  const key = await encryptionKey(db)
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const cipher = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, encoder.encode(value))
  return { key_cipher: cipher, key_iv: iv, key_hint: `••••${value.slice(-4)}` }
}

async function decryptKey(db: IDBPDatabase, record?: Pick<StoredConnection, 'key_cipher' | 'key_iv'>) {
  if (!record?.key_cipher || !record.key_iv) return ''
  try {
    const key = await db.get('settings', 'crypto-key')
    if (!key) return ''
    const iv = new Uint8Array(record.key_iv)
    const clear = await crypto.subtle.decrypt({ name: 'AES-GCM', iv }, key, record.key_cipher)
    return decoder.decode(clear)
  } catch {
    return ''
  }
}

type LocalConnection = {
  id: string
  name: string
  base_url: string
  key_storage?: string
  browser_key_ref?: string
  requires_new_key?: boolean
  is_preset?: boolean
  readonly?: boolean
  key_configured: boolean
  key_source: string
  key_hint: string
  persistent_secret_storage: boolean
  models: string[]
  video_models: string[]
  chat_models: string[]
}

function localBrowserKeyRef(connection?: LocalConnection): string {
  if (!connection || connection.readonly || connection.is_preset || connection.requires_new_key
    || !isOfficialBase(connection.base_url) || connection.key_storage !== 'browser') return ''
  const ref = connection.browser_key_ref || ''
  return /^[a-f0-9]{32}$/.test(ref) ? ref : ''
}

function localKeyring(connections: LocalConnection[]) {
  const image = new Set<string>(), video = new Set<string>(), chat = new Set<string>()
  const owners: Record<string, { id: string; name: string }> = Object.create(null)
  for (const c of connections.filter((item) => item.key_configured)) {
    for (const [list, set] of [[c.models, image], [c.video_models, video], [c.chat_models, chat]] as const) {
      for (const model of list || []) {
        set.add(model)
        owners[model] ||= { id: c.id, name: c.name }
      }
    }
  }
  const chats = [...chat].sort((a, b) => Number(a.toLowerCase() === 'gpt-6') - Number(b.toLowerCase() === 'gpt-6'))
  return { image_models: [...image], video_models: [...video], chat_models: chats, model_owners: owners }
}

let activeServerRuntime: LocalRuntime | null = null
let unauthorizedCallback: (() => void) | null = null

export function setRuntimeCsrfToken(nextToken: string) {
  if (activeServerRuntime) {
    activeServerRuntime.setToken(String(nextToken || ''))
  }
}

export function setUnauthorizedHandler(fn: (() => void) | null) {
  unauthorizedCallback = fn
}

// ------------------------------------------------------------------------------------
// 任务中心（阶段 1）：前后端共享的六个规范状态与错误分类标签
// ------------------------------------------------------------------------------------

export const JOB_STATUSES = ['queued', 'running', 'completed', 'failed', 'interrupted', 'cancelled'] as const
export type JobStatus = typeof JOB_STATUSES[number]

export const JOB_ACTIVE_STATUSES: readonly string[] = ['queued', 'running']

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  interrupted: '已中断',
  cancelled: '已取消',
}

export const JOB_ERROR_LABELS: Record<string, string> = {
  cancelled: '已取消',
  auth: '密钥或鉴权错误',
  quota: '额度不足',
  rate_limit: '被限流',
  timeout: '超时',
  network: '网络中断',
  upstream: '上游错误',
  input: '参数不合法',
  unknown: '未知错误',
}

const JOB_STATUS_ALIASES: Record<string, string> = {
  queued: 'queued', pending: 'queued', waiting: 'queued', scheduled: 'queued', created: 'queued',
  running: 'running', in_progress: 'running', processing: 'running', started: 'running', submitted: 'running',
  completed: 'completed', complete: 'completed', succeeded: 'completed', success: 'completed',
  done: 'completed', finished: 'completed',
  failed: 'failed', failure: 'failed', error: 'failed', rejected: 'failed',
  interrupted: 'interrupted', aborted: 'interrupted', unknown: 'interrupted', stalled: 'interrupted',
  cancelled: 'cancelled', canceled: 'cancelled', stopped: 'cancelled', expired: 'cancelled',
}

/** 与服务端 job_center.normalize_status 保持一致；空状态返回空串而不是伪造「排队中」。 */
export function normalizeJobStatus(value: unknown): string {
  const token = String(value ?? '').trim().toLowerCase().replace(/ /g, '_')
  if (!token) return ''
  return JOB_STATUS_ALIASES[token] || 'interrupted'
}

export function isJobActiveStatus(value: unknown): boolean {
  return JOB_ACTIVE_STATUSES.includes(normalizeJobStatus(value))
}

export function jobStatusLabel(value: unknown): string {
  return JOB_STATUS_LABELS[normalizeJobStatus(value)] || '未知'
}

function jobErrorMessage(message: unknown): string {
  const text = String(message ?? '').trim()
  if (!text) return ''
  if (/(cancelled|canceled|已取消|用户取消)/i.test(text)) return 'cancelled'
  if (/(invalid[ _-]?api[ _-]?key|unauthorized|forbidden|\b401\b|\b403\b|鉴权|认证失败)/i.test(text)) return 'auth'
  if (/(insufficient|quota|balance|billing|余额|额度|配额)/i.test(text)) return 'quota'
  if (/(rate.?limit|too many requests|\b429\b|限流)/i.test(text)) return 'rate_limit'
  if (/(timeout|timed out|超时)/i.test(text)) return 'timeout'
  if (/(connection (reset|refused|aborted|closed)|network|ssl|eof|网络|连接中断)/i.test(text)) return 'network'
  if (/(upstream|\b50[0234]\b|上游|服务异常)/i.test(text)) return 'upstream'
  if (/(invalid|unsupported|required|参数|不支持|无效)/i.test(text)) return 'input'
  return 'unknown'
}

function jobDurationSeconds(job: Record<string, any>): number {
  const started = Date.parse(String(job.started_at || job.created_at || ''))
  if (Number.isNaN(started)) return 0
  const finished = Date.parse(String(job.completed_at || ''))
  const end = Number.isNaN(finished) ? (isJobActiveStatus(job.status) ? Date.now() : started) : finished
  return Math.max(0, Math.round((end - started) / 1000))
}


class LocalRuntime implements StudioRuntime {
  readonly mode = 'local' as const

  constructor(private token: string, private readonly serverAuth: boolean = false) {}

  setToken(next: string) {
    this.token = next
  }

  private db?: ReturnType<typeof openStudioDatabase>

  private database() { return this.db ||= openStudioDatabase() }

  private async localKey(connection?: LocalConnection) {
    const ref = localBrowserKeyRef(connection)
    if (!ref) return ''
    try {
      const db = await this.database()
      return await decryptKey(db, await db.get('settings', 'local-key:' + ref))
    } catch {
      return ''
    }
  }

  private async settingsView(snapshot: any) {
    const connections = await Promise.all((snapshot.connections as LocalConnection[]).map(async (c) => {
      if (c.readonly || c.key_storage !== 'browser') return c
      const key = await this.localKey(c)
      return { ...c, key_configured: Boolean(key), key_source: key ? 'browser' : 'none',
        key_hint: key ? `••••${key.slice(-4)}` : '', persistent_secret_storage: true }
    }))
    const active = connections.find((c) => c.id === snapshot.active_connection_id) || snapshot.active_connection
    return { ...snapshot, connections, active_connection: active, keyring: localKeyring(connections),
      key_configured: active.key_configured, key_hint: active.key_hint, key_source: active.key_source,
      persistent_secret_storage: active.persistent_secret_storage, models: active.models }
  }

  private async saveMetadata(path: string, options: RequestInit, id = '', deleting = false) {
    const payload = { ...parseBody(options) }
    const key = payload.clear_api_key || deleting ? '' : validateApiKey(String(payload.api_key || '').trim())
    delete payload.api_key
    delete payload.key_storage
    delete payload.browser_key_ref
    validatePersonalBase(payload)
    const changing = Boolean(key || payload.clear_api_key || deleting)
    const before = changing && (id || path === '/api/settings') ? await this.rawRequest('/api/settings') : undefined
    const previous = before?.connections.find((c: LocalConnection) => c.id === (id || payload.connection_id || before.active_connection_id))
    const priorRef = localBrowserKeyRef(previous)
    let nextRef = ''
    if (changing && !deleting) {
      if (previous?.readonly) throw new Error('内置连接为只读配置')
      if (key && !payload.clear_api_key) {
        nextRef = randomId()
        const db = await this.database()
        const { key_cipher, key_iv } = await encryptKey(db, key)
        await db.put('settings', { key_cipher, key_iv }, 'local-key:' + nextRef)
      }
      payload.key_storage = 'browser'
      payload.browser_key_ref = nextRef
    } else if (!deleting && path === '/api/connections') {
      payload.key_storage = 'browser'
      payload.browser_key_ref = ''
    }
    // A lost response may follow a successful commit. Keep the candidate ciphertext in that case.
    const snapshot = await this.rawRequest(path, { ...options, body: JSON.stringify(payload) })
    if (nextRef && !snapshot.connections.some((c: LocalConnection) => (!id || c.id === id) && localBrowserKeyRef(c) === nextRef)) {
      throw new Error('本地服务未保存浏览器密钥引用，请重启工作台后再试')
    }
    if (priorRef && !snapshot.connections.some((c: LocalConnection) => localBrowserKeyRef(c) === priorRef)) {
      await (await this.database()).delete('settings', 'local-key:' + priorRef)
    }
    return this.settingsView(snapshot)
  }

  private async testConnection(path: string, options: RequestInit) {
    const payload = { ...parseBody(options) }
    delete payload.browser_key_ref
    const snapshot = payload.connection_id ? await this.rawRequest('/api/settings') : undefined
    const connection: LocalConnection | undefined = snapshot?.connections.find((c: LocalConnection) => c.id === payload.connection_id)
    if (payload.connection_id && !connection) throw new Error('连接配置不存在')
    if (connection?.readonly) {
      delete payload.api_key
    } else {
      validatePersonalBase(payload)
      if (!String(payload.api_key || '').trim() && connection?.key_storage === 'browser') {
        payload.api_key = await this.localKey(connection)
        if (!payload.api_key) throw new Error('请先在当前浏览器填写 API Key')
        payload.browser_key_ref = localBrowserKeyRef(connection)
      }
      if (payload.api_key) payload.api_key = validateApiKey(String(payload.api_key).trim())
    }
    const result = await this.rawRequest(path, { ...options, body: JSON.stringify(payload) })
    if (result.settings) result.settings = await this.settingsView(result.settings)
    return result
  }

  private async executionHeaders(path: string, payload: Record<string, any>, headers?: HeadersInit) {
    const result = new Headers(headers)
    const targets: Array<[unknown, unknown]> = []
    const approval = /^\/api\/agent\/sessions\/([A-Za-z0-9_-]+)\/approve$/.exec(path)
    if (approval) {
      if (payload.decision !== 'approve') return result
      const session = await this.rawRequest('/api/agent/sessions/' + approval[1])
      const pending = (session.messages || []).flatMap((msg: any) => msg.tool_calls || []).find((tc: any) =>
        tc.status === 'awaiting_approval' && (!payload.call_id || tc.id === payload.call_id))
      if (pending) {
        const args = { ...pending.arguments, ...payload.arguments }
        targets.push([args.connection_id, args.model])
      }
    } else if (path === '/api/agent/chat') {
      if (!payload.engine || payload.engine === 'api') targets.push([payload.connection_id, payload.model])
      if (payload.preferred_image_connection_id || payload.preferred_image_model) targets.push([payload.preferred_image_connection_id, payload.preferred_image_model])
      if (payload.preferred_video_connection_id || payload.preferred_video_model) targets.push([payload.preferred_video_connection_id, payload.preferred_video_model])
    } else {
      targets.push([payload.connection_id, payload.model])
    }
    if (!targets.length) return result
    const snapshot = await this.settingsView(await this.rawRequest('/api/settings'))
    const connections: LocalConnection[] = snapshot.connections
    const active: LocalConnection = snapshot.active_connection
    const selected = new Set<LocalConnection>()
    for (const [id, model] of targets) {
      const requested = id ? connections.find((c) => c.id === id) : active
      if (id && requested?.key_storage === 'browser' && !requested.key_configured) throw new Error('请先在当前浏览器填写 API Key')
      const modelId = String(model || '')
      let chosen = requested
      if (snapshot.auto_route_groups !== false && modelId && (!chosen?.key_configured
        || ![...(chosen.models || []), ...(chosen.chat_models || []), ...(chosen.video_models || [])].includes(modelId))) {
        const owner = snapshot.keyring.model_owners[modelId]
        chosen = connections.find((c) => c.id === owner?.id) || chosen
      }
      if (!id && !chosen?.key_configured) chosen = connections.find((c) => c.key_configured)
      if (chosen && localBrowserKeyRef(chosen) && chosen.key_configured) selected.add(chosen)
    }
    const keys: Record<string, string> = Object.create(null)
    const refs: Record<string, string> = Object.create(null)
    for (const c of selected) {
      const key = await this.localKey(c)
      if (!key) throw new Error('请先在当前浏览器填写 API Key')
      keys[c.id] = validateApiKey(key)
      refs[c.id] = localBrowserKeyRef(c)
    }
    if (selected.size) {
      const headerValue = (map: Record<string, string>) => btoa(Array.from(encoder.encode(JSON.stringify(map)), (b) => String.fromCharCode(b)).join(''))
      result.set('X-Studio-Browser-Keys', headerValue(keys))
      result.set('X-Studio-Browser-Key-Refs', headerValue(refs))
    }
    return result
  }

  async request(path: string, options: RequestInit = {}): Promise<any> {
    if (!path.startsWith('/api/') || new URL(path, location.href).pathname !== path.split(/[?#]/)[0]) throw new Error('本地 API 路径无效')
    const headers = new Headers(options.headers)
    headers.delete('X-Studio-Browser-Keys')
    headers.delete('X-Studio-Browser-Key-Refs')
    options = { ...options, headers }
    if (this.serverAuth) {
      return this.rawRequest(path, options)
    }
    const pathname = path.split(/[?#]/)[0]!
    const method = (options.method || 'GET').toUpperCase()
    if (method === 'POST') {
      const connection = /^\/api\/connections\/([A-Za-z0-9_-]{1,80})(?:\/(delete|activate))?$/.exec(pathname)
      if (pathname === '/api/settings/test') return this.testConnection(path, options)
      if (pathname === '/api/settings' || pathname === '/api/connections' || (connection && connection[2] !== 'activate')) {
        return this.saveMetadata(path, options, connection?.[1], connection?.[2] === 'delete')
      }
      if (['/api/jobs', '/api/agent/chat', '/api/prompts/assist', '/api/library/unlock'].includes(pathname) || /^\/api\/agent\/sessions\/[A-Za-z0-9_-]+\/approve$/.test(pathname)) {
        options = { ...options, headers: await this.executionHeaders(pathname, parseBody(options), options.headers) }
      }
    }
    const data = await this.rawRequest(path, options)
    if (pathname === '/api/settings' || pathname === '/api/settings/keyring' || /^\/api\/connections\/[A-Za-z0-9_-]+\/activate$/.test(pathname)) {
      return this.settingsView(data)
    }
    return data
  }

  private async refreshToken(): Promise<boolean> {
    try {
      const res = await fetch('/api/token', { cache: 'no-store' })
      if (res.ok) {
        const data = await res.json()
        if (data?.token) {
          this.token = String(data.token)
          return true
        }
      }
      const htmlRes = await fetch('/', { cache: 'no-store' })
      if (htmlRes.ok) {
        const html = await htmlRes.text()
        const matched = html.match(/name="xiaoan-token"\s+content="([^"]+)"/i)
        if (matched?.[1] && matched[1] !== '__KLONG_TOKEN__') {
          this.token = matched[1]
          return true
        }
      }
    } catch {}
    return false
  }

  private async rawRequest(path: string, options: RequestInit = {}, retried = false): Promise<any> {
    const headers = new Headers(options.headers)
    if (this.token) {
      headers.set('X-Klong-Token', this.token)
      headers.set('X-CSRF-Token', this.token)
    }
    const method = (options.method || 'GET').toUpperCase()
    if (this.serverAuth && method !== 'GET') {
      headers.set('X-Request-Timestamp', String(Date.now()))
    }
    const response = await fetch(path, {
      ...options,
      credentials: 'same-origin',
      redirect: 'error',
      headers,
    })
    const ctype = (response.headers.get('Content-Type') || '').toLowerCase()
    if (!ctype.includes('application/json')) {
      if (response.status === 401 && this.serverAuth) unauthorizedCallback?.()
      if (!response.ok) throw await responseError(response)
      const rawText = await response.text()
      try {
        return JSON.parse(rawText)
      } catch {
        throw new Error('本地服务返回了非 JSON 响应，请刷新页面重试')
      }
    }
    const data = await response.json()
    if (response.status === 401 && this.serverAuth) {
      if (!path.startsWith('/api/auth/')) unauthorizedCallback?.()
      throw new Error(data.error || '请先登录')
    }
    if (response.status === 403 && data.code === 'TOKEN_EXPIRED' && !retried && (await this.refreshToken())) {
      return this.rawRequest(path, options, true)
    }
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
    return data
  }

  async archive(payload: Record<string, unknown>, retried = false): Promise<Blob> {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (this.token) {
      headers['X-Klong-Token'] = this.token
      headers['X-CSRF-Token'] = this.token
    }
    if (this.serverAuth) {
      headers['X-Request-Timestamp'] = String(Date.now())
    }
    const response = await fetch('/api/gallery/archive', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify(payload),
    })
    const tokenError = response.status === 403 && !retried && (await response.clone().json().catch(() => null))?.code === 'TOKEN_EXPIRED'
    if (tokenError && (await this.refreshToken())) {
      return this.archive(payload, true)
    }
    if (response.status === 401 && this.serverAuth) unauthorizedCallback?.()
    if (!response.ok) throw await responseError(response)
    return response.blob()
  }

  promptPreview(item: { id: string; preview?: string }) {
    return item.preview || `/api/preview?id=${encodeURIComponent(item.id)}`
  }

  downloadUrl(url: string) {
    return `${url}${url.includes('?') ? '&' : '?'}download=1`
  }

  dispose() { void this.db?.then((db) => db.close(), () => undefined) }
}

class BrowserRuntime implements StudioRuntime {
  readonly mode = 'browser' as const
  private db!: IDBPDatabase
  private promptLibrary?: PromptLibrary
  private readonly catalogCacheBySite = new Map<string, {
    base_url: string
    fetched_at: number
    groups: Record<string, string>
    group_ratios: Record<string, number>
    models: CatalogModelEntry[]
  }>()
  private presetsCache?: { fetched_at: number; items: HydratedPreset[] }
  private readonly objectUrls = new Map<string, string>()
  private readonly activeJobs = new Set<string>()
  private readonly agentAborters = new Map<string, AbortController>()
  private readonly pendingApprovals = new Map<string, { sessionId: string; resolve: (val: any) => void }>()

  async initialize() {
    this.db = await openStudioDatabase()
    await this.failInterruptedJobs()
    void navigator.storage?.persist?.().catch(() => false)
    await this.catalogSnapshot(false).catch(() => null)
    return this
  }

  dispose() {
    for (const url of this.objectUrls.values()) URL.revokeObjectURL(url)
    this.objectUrls.clear()
    this.db?.close()
  }

  private async personalConnections(): Promise<StoredConnection[]> {
    const records = await this.db.getAll('connections') as StoredConnection[]
    return records.map(personalConnectionView)
  }

  promptPreview(item: { preview?: string }) {
    return item.preview || ''
  }

  downloadUrl(url: string) {
    return url
  }

  async request(path: string, options: RequestInit = {}) {
    const url = new URL(path, window.location.origin)
    const method = String(options.method || 'GET').toUpperCase()
    const payload = method === 'GET' ? {} : parseBody(options)

    if (method === 'GET' && url.pathname === '/api/health') return { ok: true, mode: 'browser' }
    if (url.pathname === '/api/agent/runtimes') {
      return {
        runtimes: this.browserAgentRuntimes(),
        setup_prompts: this.browserSetupPrompts(),
      }
    }
    if (method === 'GET' && url.pathname === '/api/catalog') {
      const qForce = url.searchParams.get('refresh') === '1'
      return this.requestedCatalog(qForce, Object.fromEntries(url.searchParams))
    }
    if (method === 'POST' && url.pathname === '/api/catalog/sync') {
      return this.requestedCatalog(true, payload)
    }
    if (method === 'GET' && url.pathname === '/api/settings') return this.settingsSnapshot()
    if (method === 'POST' && url.pathname === '/api/settings/keyring') return this.setKeyringOptions(payload)
    if (method === 'GET' && url.pathname === '/api/storage') return this.storageSnapshot()
    if (method === 'POST' && url.pathname === '/api/storage') return this.storageAction(payload)
    if (method === 'GET' && url.pathname === '/api/projects') return this.projectsSnapshot()
    if (method === 'POST' && url.pathname === '/api/projects') return this.mutateProjects(payload)
    if (method === 'GET' && url.pathname === '/api/library') return this.librarySnapshot()
    if (method === 'GET' && url.pathname === '/api/prompts/export') return this.exportPromptItems()
    if (method === 'GET' && url.pathname === '/api/prompts') return this.promptPage(url.searchParams)
    if (method === 'POST' && url.pathname === '/api/prompts') return this.createPromptItem(payload)
    if (method === 'POST' && url.pathname === '/api/prompts/update') return this.updatePromptItem(payload)
    if (method === 'POST' && url.pathname === '/api/prompts/delete') return this.deletePromptItems(payload)
    if (method === 'POST' && url.pathname === '/api/prompts/import') return this.importPromptItems(payload)
    if (method === 'POST' && url.pathname === '/api/prompts/reset-starters') return this.resetPromptStarters()
    if (method === 'POST' && (url.pathname === '/api/prompts/assist' || url.pathname === '/api/library/unlock')) {
      return this.assistPromptViaChat(payload)
    }
    if (method === 'POST' && url.pathname === '/api/refresh') return this.refreshLibrary()
    if (method === 'POST' && url.pathname === '/api/settings/test') return this.testConnection(payload)
    if (method === 'POST' && url.pathname === '/api/connections') return this.saveConnection('', payload)
    if (method === 'GET' && url.pathname === '/api/gallery') return this.galleryPage(url.searchParams)
    if (method === 'POST' && url.pathname === '/api/gallery/upload') return this.uploadGalleryImage(payload)
    if (method === 'POST' && url.pathname === '/api/gallery/action') return this.galleryAction(payload)
    if (method === 'GET' && url.pathname === '/api/jobs') return this.jobHistory(url.searchParams)
    if (method === 'POST' && url.pathname === '/api/jobs') return this.createJob(payload)
    if (method === 'GET' && url.pathname === '/api/agent/sessions') return this.agentSessions()
    if (method === 'POST' && url.pathname === '/api/agent/chat') return this.agentChat(payload)

    const agentMatch = url.pathname.match(/^\/api\/agent\/sessions\/([A-Za-z0-9_-]+)(?:\/(delete|cancel|approve))?$/)
    if (method === 'GET' && agentMatch && !agentMatch[2]) return this.getAgentSession(agentMatch[1])
    if (method === 'POST' && agentMatch?.[2] === 'delete') return this.deleteAgentSession(agentMatch[1])
    if (method === 'POST' && agentMatch?.[2] === 'cancel') return this.cancelAgentSession(agentMatch[1])
    if (method === 'POST' && agentMatch?.[2] === 'approve') return this.approveAgentSession(agentMatch[1], payload)

    const connectionMatch = url.pathname.match(/^\/api\/connections\/([A-Za-z0-9_-]+)(?:\/(activate|delete))?$/)
    if (method === 'POST' && connectionMatch) {
      const [, connectionId, action] = connectionMatch
      if (action === 'activate') return this.activateConnection(connectionId)
      if (action === 'delete') return this.deleteConnection(connectionId)
      return this.saveConnection(connectionId, payload)
    }
    const jobMatch = url.pathname.match(/^\/api\/jobs\/([A-Za-z0-9_-]+)(?:\/(delete|cancel|retry))?$/)
    if (method === 'GET' && url.pathname === '/api/jobs/center') return this.taskCenterSnapshot()
    if (method === 'GET' && jobMatch && !jobMatch[2]) return this.getJob(jobMatch[1])
    if (method === 'POST' && jobMatch?.[2] === 'delete') return this.deleteJobHistory(jobMatch[1])
    if (method === 'POST' && jobMatch?.[2] === 'cancel') return this.cancelJob(jobMatch[1])
    if (method === 'POST' && jobMatch?.[2] === 'retry') return this.retryJob(jobMatch[1])

    throw new Error(`浏览器运行时不支持 ${method} ${url.pathname}`)
  }

  private async requestedCatalog(force: boolean, payload: Record<string, unknown>) {
    const requested = String(payload.base_url || '').replace(/\/+$/, '')
    validatePersonalBase({ ...payload, base_url: undefined })
    if (!requested || isOfficialBase(requested)) return this.catalogSnapshot(force)
    const presets = await this.loadServerPresets()
    for (const preset of presets) {
      const site = preset.display_url.split(/\s+/)[0].replace(/\/+$/, '').replace(/\/v1$/i, '')
      if ((site === requested || preset.proxy_base === requested) && /^https:\/\//i.test(site)) {
        return this.catalogSnapshot(force, site)
      }
    }
    throw new Error('仅支持内置接口或管理员预设的模型目录')
  }

  private async catalogSnapshot(force = false, baseUrl = DEFAULT_BASE_URL) {
    const cached = this.catalogCacheBySite.get(baseUrl)
    if (cached && !force && Date.now() - cached.fetched_at < 3600_000) {
      return { ...cached, video_specs: BUILTIN_VIDEO_SPECS }
    }
    try {
      const resp = await fetch(baseUrl + '/api/pricing', { credentials: 'omit', redirect: 'error', headers: { Accept: 'application/json' } })
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const raw = await resp.json()
      const groups: Record<string, string> = {}
      if (plainRecord(raw?.usable_group)) {
        for (const [k, v] of Object.entries(raw.usable_group)) {
          if (k && k.toLowerCase() !== 'auto') groups[k.trim()] = String(v || '').trim()
        }
      }
      const group_ratios: Record<string, number> = {}
      if (plainRecord(raw?.group_ratio)) {
        for (const [k, v] of Object.entries(raw.group_ratio)) {
          const num = Number(v)
          if (k && Number.isFinite(num)) group_ratios[k.trim()] = num
        }
      }
      const models: CatalogModelEntry[] = []
      for (const item of Array.isArray(raw?.data) ? raw.data : []) {
        if (!plainRecord(item) || !item.model_name) continue
        const id = String(item.model_name).trim()
        const tags = String(item.tags || '').split(/[,，/]+/).map((s) => s.trim()).filter(Boolean)
        const endpoints = Array.isArray(item.supported_endpoint_types) ? item.supported_endpoint_types.map((s: any) => String(s).toLowerCase()) : []
        const enableGroups = Array.isArray(item.enable_groups) ? item.enable_groups.map((s: any) => String(s).trim()).filter(Boolean) : []
        for (const g of enableGroups) if (!(g in groups)) groups[g] = ''
        const desc = String(item.description || '').trim()
        const lowerId = id.toLowerCase()
        const textOnly = desc.includes('仅支持文本') || (lowerId.startsWith('gpt-') && !lowerId.startsWith('gpt-image-') && !endpoints.includes('image-generation'))
        const isVideo = !isImageModel(id) && (tags.some((t) => t.includes('视频')) || enableGroups.some((g) => g.includes('视频')) || classifyModelKind(id) === 'video')
        const isImage = isImageModel(id) || (!isVideo && !textOnly && (tags.some((t) => /画图|生图|绘图|图像生成/.test(t))
          || endpoints.includes('image-generation') || classifyModelKind(id) === 'image'))
        const kind = isVideo ? 'video' : isImage ? 'image' : 'chat'
        const protocol = isVideo ? 'openai-video' : isImage ? (imageModelProtocol(id) || 'image')
          : (endpoints.includes('anthropic') && !endpoints.includes('openai') ? 'anthropic' : 'openai')
        const variants = Array.isArray(item.billing_plugin_variants)
          ? item.billing_plugin_variants
              .filter((v: any) => plainRecord(v) && v.billing_expr)
              .slice(0, 4)
              .map((v: any) => ({
                plugin_key: String(v.plugin_key || '').trim(),
                plugin_name: String(v.plugin_name || '').trim(),
                billing_mode: String(v.billing_mode || '').trim(),
                billing_expr: String(v.billing_expr || '').trim(),
              }))
          : undefined
        models.push({
          id,
          kind,
          protocol,
          groups: enableGroups,
          endpoints,
          tags,
          description: String(item.description || '').trim(),
          quota_type: Number(item.quota_type || 0),
          model_price: Number(item.model_price || 0),
          model_ratio: Number(item.model_ratio || 0),
          completion_ratio: Number(item.completion_ratio || 0),
          billing_mode: String(item.billing_mode || '').trim(),
          billing_expr: String(item.billing_expr || '').trim(),
          ...(variants?.length ? { billing_plugin_variants: variants } : {}),
          ...(isVideo ? { video_spec: videoModelSpec(id) } : {}),
        })
      }
      updateDynamicModelCatalog(models)
      const visibleModels = models.filter((item) => item.kind !== 'image' || isImageModel(item.id))
      for (const id of IMAGE_MODELS) {
        if (!visibleModels.some((item) => item.id === id)) visibleModels.push(imageCatalogEntry(id))
      }
      if (baseUrl === DEFAULT_BASE_URL) {
        for (const vidId of ['happywan', ...JSON_VIDEO_MODELS, ...H3_VIDEO_MODELS]) {
          if (!visibleModels.some((m) => m.id.toLocaleLowerCase() === vidId.toLocaleLowerCase())) {
            const specKey = vidId.toLocaleLowerCase()
            visibleModels.push({
              id: vidId, kind: 'video', protocol: 'openai-video', groups: ['视频分组'],
              endpoints: ['/v1/videos'], tags: ['视频'],
              description: BUILTIN_VIDEO_SPECS[specKey]?.label || vidId,
              video_spec: BUILTIN_VIDEO_SPECS[specKey] || videoModelSpec(vidId),
            })
          }
        }
      }
      const entry = { base_url: baseUrl, fetched_at: Date.now(), groups, group_ratios, models: visibleModels }
      this.catalogCacheBySite.set(baseUrl, entry)
      return { ...entry, video_specs: BUILTIN_VIDEO_SPECS }
    } catch {
      const fallbackModels: CatalogModelEntry[] = Object.entries(BUILTIN_VIDEO_SPECS).map(([id, spec]) => ({
        id,
        kind: 'video',
        protocol: 'openai-video',
        groups: ['视频分组'],
        endpoints: ['openai'],
        tags: ['文生视频', '图生视频'],
        description: spec.label,
        video_spec: spec,
      }))
      return { base_url: baseUrl, fetched_at: 0, groups: {}, group_ratios: {}, models: [...IMAGE_MODELS.map(imageCatalogEntry), ...fallbackModels], video_specs: BUILTIN_VIDEO_SPECS }
    }
  }

  async archive(payload: Record<string, unknown>) {
    const selected = await this.selectedImages(payload)
    const zip = new JSZip()
    const names = new Set<string>()
    for (const image of selected) {
      let name = image.name
      let sequence = 2
      while (names.has(name.toLocaleLowerCase())) {
        const dot = image.name.lastIndexOf('.')
        const stem = dot > 0 ? image.name.slice(0, dot) : image.name
        const suffix = dot > 0 ? image.name.slice(dot) : ''
        name = `${stem}-${sequence}${suffix}`
        sequence += 1
      }
      names.add(name.toLocaleLowerCase())
      zip.file(name, image.blob)
    }
    return zip.generateAsync({ type: 'blob', compression: 'DEFLATE', compressionOptions: { level: 6 } })
  }

  private connectionPublic(connection: StoredConnection) {
    const configured = Boolean(connection.key_cipher && connection.key_iv)
    return {
      id: connection.id,
      name: connection.name,
      base_url: connection.base_url,
      ...visibleConnectionModels(connection, connection.base_url),
      detected_groups: connection.detected_groups || [],
      m2a_protocol: Boolean(connection.m2a_protocol),
      models_synced_at: connection.models_synced_at || '',
      key_configured: configured,
      key_source: configured ? 'browser' : 'none',
      key_hint: configured ? connection.key_hint : '',
      requires_new_key: Boolean(connection.requires_new_key),
      persistent_secret_storage: true,
      readonly: false,
    }
  }

  private presetConnectionPublic(preset: HydratedPreset) {
    return {
      id: preset.id,
      name: preset.name,
      base_url: preset.display_url,
      default_model: preset.default_model,
      models: preset.models,
      video_models: preset.video_models,
      chat_models: preset.chat_models,
      all_models: preset.all_models,
      detected_groups: preset.detected_groups,
      m2a_protocol: false,
      models_synced_at: preset.models_synced_at,
      key_configured: preset.all_models.length > 0 || true,
      key_source: 'preset',
      key_hint: '官方内置',
      persistent_secret_storage: true,
      readonly: true,
      is_preset: true,
      max_concurrency: preset.max_concurrency,
    }
  }

  private async loadServerPresets(force = false): Promise<HydratedPreset[]> {
    if (!force && this.presetsCache && Date.now() - this.presetsCache.fetched_at < 900_000) {
      return this.presetsCache.items
    }
    let rawPresets: ServerPresetEntry[] = []
    try {
      const res = await fetch('/api/presets', { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } })
      if (res.ok && (res.headers.get('Content-Type') || '').toLowerCase().includes('json')) {
        const body = await res.json()
        if (Array.isArray(body?.presets)) {
          rawPresets = body.presets
            .filter((p: any) => plainRecord(p) && p.id && p.proxy_base && isPresetProxyUrl(p.proxy_base))
            .map((p: any) => ({
              id: String(p.id).trim(),
              name: String(p.name || '官方福利').trim(),
              proxy_base: String(p.proxy_base).trim().replace(/\/+$/, ''),
              display_url: String(p.display_url || `${DEFAULT_BASE_URL} (服务端安全托管)`).trim(),
              allowed_models: Array.isArray(p.allowed_models) ? p.allowed_models.map((m: any) => String(m || '').trim()).filter(Boolean) : [],
              max_concurrency: Math.max(1, Math.min(8, Number(p.max_concurrency) || 1)),
            }))
        }
      }
    } catch {}

    if (!rawPresets.length) {
      this.presetsCache = { fetched_at: Date.now(), items: [] }
      return []
    }

    await this.catalogSnapshot(false).catch(() => null)
    const persistedMap = (!force ? (await this.db.get('settings', 'preset-models-v3') as Record<string, any> | undefined) : undefined) || {}
    const nextPersisted: Record<string, any> = {}

    const hydrated = await Promise.all(rawPresets.map(async (preset) => {
      const declaredImages = preset.allowed_models.length && preset.display_url.split(' ')[0]?.replace(/\/(?:v1\/?)?$/, '') === DEFAULT_BASE_URL
        ? IMAGE_MODELS.filter((id) => matchesAllowedModels(id, preset.allowed_models)) : []
      const declaredVideo = preset.display_url.split(' ')[0]?.replace(/\/(?:v1\/?)?$/, '') === DEFAULT_BASE_URL
        ? ['happywan', ...JSON_VIDEO_MODELS, ...H3_VIDEO_MODELS].filter((id) => matchesAllowedModels(id, preset.allowed_models))
        : []
      const sig = `${preset.id}|${preset.proxy_base}|${preset.allowed_models.join(',')}`
      const cached = persistedMap[sig]
      if (!force && cached && typeof cached.ts === 'number' && Date.now() - cached.ts < 900_000 && Array.isArray(cached.all_models) && cached.all_models.length) {
        nextPersisted[sig] = cached
        const visible = visibleConnectionModels(cached)
        return {
          ...preset,
          ...visible,
          models: [...new Set([...visible.models, ...declaredImages])],
          video_models: dedupeVideoModels([...visible.video_models, ...declaredVideo]),
          all_models: [...new Set([...visible.all_models, ...declaredImages, ...dedupeVideoModels(declaredVideo)])],
          detected_groups: cached.detected_groups || [],
          models_synced_at: cached.models_synced_at || nowIso(),
        } as HydratedPreset
      }
      try {
        const bundle = await this.fetchModelsBundle(preset.proxy_base, '__PRESET__', preset.allowed_models)
        bundle.image_models = [...new Set([...bundle.image_models, ...declaredImages])]
        bundle.video_models = dedupeVideoModels([...bundle.video_models, ...declaredVideo])
        bundle.all_models = [...new Set([...bundle.all_models, ...declaredImages, ...bundle.video_models])]
        const syncedAt = nowIso()
        const defModel = bundle.image_models[0] || bundle.video_models[0] || bundle.chat_models[0] || bundle.all_models[0] || DEFAULT_MODEL
        const snapEntry = {
          ts: Date.now(),
          default_model: defModel,
          models: bundle.image_models,
          video_models: bundle.video_models,
          chat_models: bundle.chat_models,
          all_models: bundle.all_models,
          detected_groups: bundle.detected_groups,
          models_synced_at: syncedAt,
        }
        nextPersisted[sig] = snapEntry
        return { ...preset, ...snapEntry } as HydratedPreset
      } catch {
        const fallbackModels = preset.allowed_models.filter((m) => !m.includes('*'))
        const bundle = partitionModels([...fallbackModels, ...declaredImages, ...declaredVideo])
        return {
          ...preset,
          default_model: bundle.image_models[0] || bundle.video_models[0] || bundle.chat_models[0] || DEFAULT_MODEL,
          models: bundle.image_models,
          video_models: bundle.video_models,
          chat_models: bundle.chat_models,
          all_models: bundle.all_models,
          detected_groups: bundle.detected_groups,
          models_synced_at: '',
        } as HydratedPreset
      }
    }))

    await this.db.put('settings', nextPersisted, 'preset-models-v3').catch(() => null)
    this.presetsCache = { fetched_at: Date.now(), items: hydrated }
    return hydrated
  }

  private async setKeyringOptions(payload: Record<string, any>) {
    if ('auto_route_groups' in payload) {
      await this.db.put('settings', Boolean(payload.auto_route_groups), 'auto-route-groups')
    }
    return this.settingsSnapshot()
  }

  private async settingsSnapshot(cachedPresetsOnly = false) {
    const stored = (await this.personalConnections())
      .sort((left, right) => left.created_at.localeCompare(right.created_at))

    const usedNames = new Set<string>(
      stored
        .map((c) => String(c.name || '').trim())
        .filter((n) => n && !/^(默认密钥|默认连接|密钥\s*\d+)$/.test(n)),
    )
    for (const rec of stored) {
      const allIds = [...(rec.all_models || []), ...(rec.models || []), ...(rec.video_models || []), ...(rec.chat_models || [])]
      if (!allIds.length) continue
      const inferred = rec.detected_groups?.length ? rec.detected_groups : inferDetectedGroups(allIds)
      let dirty = false
      if (inferred.length && !(rec.detected_groups?.length)) {
        rec.detected_groups = inferred
        dirty = true
      }
      const trimmedName = String(rec.name || '').trim()
      if (inferred[0] && /^(默认密钥|默认连接|密钥\s*\d+)$/.test(trimmedName)) {
        const baseGroup = inferred[0]
        let candidate = baseGroup
        let seq = 2
        while (usedNames.has(candidate)) {
          candidate = `${baseGroup} ${seq}`
          seq += 1
        }
        rec.name = candidate
        usedNames.add(candidate)
        dirty = true
      } else if (trimmedName) {
        usedNames.add(trimmedName)
      }
      if (dirty) {
        const tx = this.db.transaction('connections', 'readwrite')
        const latest = await tx.store.get(rec.id) as StoredConnection | undefined
        if (latest && !personalConnectionView(latest).requires_new_key) {
          await tx.store.put({ ...latest, name: rec.name, detected_groups: rec.detected_groups })
        }
        await tx.done
      }
    }

    const userConnections = stored.map((connection) => this.connectionPublic(connection))
    const serverPresets = cachedPresetsOnly ? this.presetsCache?.items || [] : await this.loadServerPresets(false)
    const presetConnections = serverPresets.map((p) => this.presetConnectionPublic(p))
    // User's own keys always precede server presets so personal keys win priority routing
    const connections = [...userConnections, ...presetConnections]
    let activeId = String(await this.db.get('settings', 'active-connection-id') || '')
    const savedAutoRoute = await this.db.get('settings', 'auto-route-groups')
    const autoRoute = savedAutoRoute === undefined ? true : Boolean(savedAutoRoute)
    if (!connections.some((connection) => connection.id === activeId)) {
      activeId = (userConnections.find((c) => c.key_configured) || connections[0])?.id || ''
      if (activeId) await this.db.put('settings', activeId, 'active-connection-id')
    }
    const fallback = {
      id: '', name: '未配置', base_url: DEFAULT_BASE_URL, default_model: DEFAULT_MODEL,
      models: [], video_models: [], chat_models: [], all_models: [], detected_groups: [],
      m2a_protocol: false, models_synced_at: '', key_configured: false, key_source: 'none', key_hint: '',
      persistent_secret_storage: true, readonly: false,
    }
    const active = connections.find((connection) => connection.id === activeId) || fallback

    const image_models: string[] = []
    const video_models: string[] = []
    const chat_models: string[] = []
    const model_owners: Record<string, { id: string; name: string }> = {}
    for (const c of connections) {
      if (!c.key_configured) continue
      for (const m of c.models || []) {
        if (!image_models.includes(m)) image_models.push(m)
        model_owners[m] ||= { id: c.id, name: c.name }
      }
      for (const m of c.video_models || []) {
        if (!video_models.includes(m)) video_models.push(m)
        model_owners[m] ||= { id: c.id, name: c.name }
      }
      for (const m of c.chat_models || []) {
        if (!chat_models.includes(m)) chat_models.push(m)
        model_owners[m] ||= { id: c.id, name: c.name }
      }
    }

    return {
      schema_version: 3,
      runtime: 'browser',
      auto_route_groups: autoRoute,
      active_connection_id: activeId,
      active_connection: active,
      connections,
      keyring: { image_models, video_models, chat_models, model_owners },
      base_url: active.base_url,
      default_model: active.default_model,
      key_configured: active.key_configured,
      key_source: active.key_source,
      key_hint: active.key_hint,
      persistent_secret_storage: true,
      models: active.models,
    }
  }

  private async saveConnection(connectionId: string, payload: Record<string, any>) {
    if (connectionId.startsWith('preset-')) throw new Error('官方内置福利通道不可修改')
    validatePersonalBase(payload)
    const current = connectionId ? (await this.personalConnections()).find((c) => c.id === connectionId) : undefined
    if (current?.requires_new_key && !String(payload.api_key || '').trim()) throw new Error('此连接原用于其他站点，请先填写本站 API Key 后保存')
    const name = String(payload.name || current?.name || '').trim()
    if (!name || name.length > 60) throw new Error('连接名称不能为空且不能超过 60 个字符')
    const defaultModel = String(payload.default_model || current?.default_model || DEFAULT_MODEL).trim()
    if (!defaultModel || defaultModel.length > 120) throw new Error('默认模型不能为空且不能超过 120 个字符')
    const uniq = (v: unknown, fb: string[] = []) => Array.isArray(v) ? [...new Set(v.map(String).filter(Boolean))] : fb
    const record: StoredConnection = {
      id: current?.id || randomId().slice(0, 12),
      name,
      base_url: DEFAULT_BASE_URL,
      default_model: defaultModel,
      models: uniq(payload.models, current?.models || []),
      video_models: uniq(payload.video_models, current?.video_models || []),
      chat_models: uniq(payload.chat_models, current?.chat_models || []),
      all_models: uniq(payload.all_models, current?.all_models || []),
      detected_groups: uniq(payload.detected_groups, current?.detected_groups || []),
      m2a_protocol: 'm2a_protocol' in payload ? Boolean(payload.m2a_protocol) : Boolean(current?.m2a_protocol),
      models_synced_at: Array.isArray(payload.models) || Array.isArray(payload.all_models) ? nowIso() : current?.models_synced_at || '',
      key_hint: current?.key_hint || '',
      key_cipher: current?.key_cipher,
      key_iv: current?.key_iv,
      created_at: current?.created_at || nowIso(),
    }
    Object.assign(record, visibleConnectionModels(record, record.base_url))
    if (payload.clear_api_key) {
      delete record.key_cipher
      delete record.key_iv
      record.key_hint = ''
    } else if (String(payload.api_key || '').trim()) {
      Object.assign(record, await encryptKey(this.db, validateApiKey(String(payload.api_key).trim())))
    }
    await this.db.put('connections', record)
    if (!connectionId || payload.activate) await this.db.put('settings', record.id, 'active-connection-id')
    return this.settingsSnapshot(true)
  }

  private async activateConnection(connectionId: string) {
    if (connectionId.startsWith('preset-')) {
      const presets = await this.loadServerPresets(false)
      if (!presets.some((p) => p.id === connectionId)) throw new Error('内置连接不存在')
      await this.db.put('settings', connectionId, 'active-connection-id')
      return this.settingsSnapshot()
    }
    const connection = await this.db.get('connections', connectionId)
    if (!connection) throw new Error('连接不存在')
    await this.db.put('settings', connectionId, 'active-connection-id')
    return this.settingsSnapshot()
  }

  private async deleteConnection(connectionId: string) {
    if (connectionId.startsWith('preset-')) throw new Error('官方内置福利通道不可删除')
    await this.db.delete('connections', connectionId)
    const activeId = await this.db.get('settings', 'active-connection-id')
    if (activeId === connectionId) await this.db.delete('settings', 'active-connection-id')
    return this.settingsSnapshot()
  }

  private presetToStoredConnection(preset: HydratedPreset): StoredConnection {
    return {
      id: preset.id,
      name: preset.name,
      base_url: preset.proxy_base,
      default_model: preset.default_model,
      models: preset.models,
      video_models: preset.video_models,
      chat_models: preset.chat_models,
      all_models: preset.all_models,
      detected_groups: preset.detected_groups,
      m2a_protocol: false,
      is_preset: true,
      max_concurrency: preset.max_concurrency,
      models_synced_at: preset.models_synced_at,
      key_hint: '官方内置',
      created_at: '',
    }
  }

  private async resolveConnection(connectionId: unknown, targetModel = '') {
    const stored = await this.personalConnections()
    const presets = (await this.loadServerPresets(false)).map((p) => this.presetToStoredConnection(p))
    const userReady = stored.filter((c) => Boolean(c.key_cipher && c.key_iv))
    const savedAutoRoute = await this.db.get('settings', 'auto-route-groups')
    const autoRoute = savedAutoRoute === undefined ? true : Boolean(savedAutoRoute)
    const explicitId = String(connectionId || '').trim()
    if (explicitId && stored.some((c) => c.id === explicitId && (!c.key_cipher || !c.key_iv))) {
      throw new Error('请先为此连接填写本站 API Key')
    }
    const activeId = explicitId || String(await this.db.get('settings', 'active-connection-id') || '')

    const allCandidates: StoredConnection[] = [...userReady, ...presets]
    let connection = allCandidates.find((item) => item.id === activeId)
    const lowerTarget = targetModel.trim().toLocaleLowerCase()
    const hasModel = (c: StoredConnection) => {
      if (c.base_url === DEFAULT_BASE_URL && (isImageModel(lowerTarget) || lowerTarget === 'happywan' || isJsonVideoModel(lowerTarget))) return true
      const list = [...(c.all_models || []), ...(c.models || []), ...(c.video_models || []), ...(c.chat_models || [])]
      return list.some((m) => m.toLocaleLowerCase() === lowerTarget)
    }
    if (lowerTarget) {
      // If user did NOT force a specific connection (or autoRoute is on and current lacks targetModel),
      // always prefer user's own personal key first, then fall back to built-in server presets.
      const synced = Boolean(connection && ((connection.all_models && connection.all_models.length) || connection.models.length))
      if (!explicitId && connection?.is_preset) {
        const personalMatch = userReady.find((c) => hasModel(c))
        if (personalMatch) connection = personalMatch
      }
      if (autoRoute && (!connection || (synced && !hasModel(connection)))) {
        const matched = userReady.find((c) => hasModel(c)) || presets.find((c) => hasModel(c))
        if (matched) connection = matched
      }
    }
    if (!connection) connection = userReady[0] || presets[0]
    if (!connection) throw new Error('请先配置一个有效连接')
    if (connection.is_preset) {
      return { connection, apiKey: '__PRESET__' }
    }
    const apiKey = await decryptKey(this.db, connection)
    if (!apiKey) throw new Error('当前连接没有可用的 API Key')
    return { connection, apiKey: validateApiKey(apiKey) }
  }

  private async fetchModelsBundle(baseUrl: string, apiKey: string, allowedPatterns: string[] = []) {
    await this.catalogSnapshot(false)
    const response = await fetch(apiUrl(baseUrl, '/v1/models'), {
      headers: authHeaders(baseUrl, apiKey, { Accept: 'application/json' }),
      credentials: authCredentials(baseUrl),
      redirect: 'error',
    })
    if (!response.ok) throw await responseError(response)
    const data = await response.json()
    const raw = Array.isArray(data) ? data : Array.isArray(data?.data) ? data.data : Array.isArray(data?.models) ? data.models : null
    if (!raw) throw new Error('模型接口响应中没有模型数组')
    const filtered = allowedPatterns.length
      ? raw.filter((item: any) => {
          const mid = String(typeof item === 'string' ? item : (item?.id || String(item?.name || '').replace(/^models\//i, '') || '')).trim()
          return mid && matchesAllowedModels(mid, allowedPatterns)
        })
      : raw
    const bundle = partitionModels(filtered)
    if (cleanBaseUrl(baseUrl) === DEFAULT_BASE_URL) {
      // The separate Seedream endpoint has a fixed catalog even when /v1/models omits it.
      bundle.image_models = [...IMAGE_MODELS]
      bundle.video_models = dedupeVideoModels([...bundle.video_models, 'happywan', ...JSON_VIDEO_MODELS, ...H3_VIDEO_MODELS])
      bundle.all_models = [...new Set([...bundle.all_models, ...IMAGE_MODELS, ...bundle.video_models])]
    } else {
      bundle.video_models = dedupeVideoModels(bundle.video_models)
    }
    return bundle
  }

  private async testConnection(payload: Record<string, any>) {
    const connId = String(payload.connection_id || '').trim()
    if (connId.startsWith('preset-')) {
      const presets = await this.loadServerPresets(true)
      const hit = presets.find((p) => p.id === connId)
      if (!hit) throw new Error('内置福利通道不存在')
      return {
        ok: true,
        models: hit.models,
        video_models: hit.video_models,
        chat_models: hit.chat_models,
        all_models: hit.all_models,
        detected_groups: hit.detected_groups,
        model_count: hit.models.length,
        total_model_count: hit.all_models.length,
        settings: await this.settingsSnapshot(),
      }
    }
    validatePersonalBase(payload)
    const current = connId ? (await this.personalConnections()).find((c) => c.id === connId) : undefined
    const key = String(payload.api_key || '').trim() || await decryptKey(this.db, current)
    if (!key) throw new Error('请填写 API Key')
    const bundle = await this.fetchModelsBundle(DEFAULT_BASE_URL, validateApiKey(key))
    let settings
    if (current && !String(payload.api_key || '').trim()) {
      const tx = this.db.transaction('connections', 'readwrite')
      const latest = await tx.store.get(connId) as StoredConnection | undefined
      if (latest && !personalConnectionView(latest).requires_new_key && current.key_iv && latest.key_iv
        && String(new Uint8Array(current.key_iv)) === String(new Uint8Array(latest.key_iv))) {
        await tx.store.put({ ...latest, models: bundle.image_models, video_models: bundle.video_models, chat_models: bundle.chat_models,
          all_models: bundle.all_models, detected_groups: bundle.detected_groups, models_synced_at: nowIso() })
      }
      await tx.done
      settings = await this.settingsSnapshot()
    }
    return {
      ok: true,
      settings,
      models: bundle.image_models,
      video_models: bundle.video_models,
      chat_models: bundle.chat_models,
      all_models: bundle.all_models,
      detected_groups: bundle.detected_groups,
      model_count: bundle.image_models.length,
      total_model_count: bundle.all_models.length,
    }
  }

  private async storedProjectFolders(): Promise<StoredProjectFolder[]> {
    const raw = await this.db.get('settings', 'project-folders')
    if (!Array.isArray(raw)) return []
    return raw
      .filter((p) => plainRecord(p) && typeof p.id === 'string' && p.id !== 'default' && typeof p.name === 'string' && p.name.trim())
      .map((p) => ({
        id: String(p.id),
        name: String(p.name).trim().slice(0, 36),
        created_at: String(p.created_at || nowIso()),
        updated_at: String(p.updated_at || p.created_at || nowIso()),
      }))
  }

  private async activeProjectId(): Promise<string> {
    const saved = String(await this.db.get('settings', 'active-project-id') || 'default').trim()
    if (!saved || saved === 'default') return 'default'
    const folders = await this.storedProjectFolders()
    return folders.some((f) => f.id === saved) ? saved : 'default'
  }

  private async projectsSnapshot() {
    const folders = await this.storedProjectFolders()
    const activeId = await this.activeProjectId()
    const allImages = await this.db.getAll('images') as StoredImage[]
    const counts = new Map<string, { img: number; vid: number }>()
    for (const item of allImages) {
      if (item.is_reference_only) continue
      const pid = item.project_id && folders.some((f) => f.id === item.project_id) ? item.project_id : 'default'
      const cur = counts.get(pid) || { img: 0, vid: 0 }
      if (item.media_type === 'video') cur.vid += 1
      else cur.img += 1
      counts.set(pid, cur)
    }
    const defCounts = counts.get('default') || { img: 0, vid: 0 }
    const sorted = [...folders].sort((a, b) => b.updated_at.localeCompare(a.updated_at))
    return {
      active_project_id: activeId,
      items: [
        { id: 'default', name: '默认项目', created_at: '', updated_at: '', image_count: defCounts.img, video_count: defCounts.vid },
        ...sorted.map((f) => {
          const c = counts.get(f.id) || { img: 0, vid: 0 }
          return { ...f, image_count: c.img, video_count: c.vid }
        }),
      ],
    }
  }

  private async mutateProjects(payload: Record<string, any>) {
    const action = String(payload.action || '').trim()
    const folders = await this.storedProjectFolders()
    if (action === 'create') {
      const name = String(payload.name || '').trim().slice(0, 36)
      if (!name) throw new Error('请输入文件夹名称')
      const now = nowIso()
      const created: StoredProjectFolder = {
        id: `proj_${randomId().slice(0, 10)}`,
        name,
        created_at: now,
        updated_at: now,
      }
      folders.unshift(created)
      await this.db.put('settings', folders, 'project-folders')
      await this.db.put('settings', created.id, 'active-project-id')
      return { ...(await this.projectsSnapshot()), created }
    }
    if (action === 'select') {
      const targetId = String(payload.id || 'default').trim()
      if (targetId !== 'default' && !folders.some((f) => f.id === targetId)) {
        throw new Error('项目文件夹不存在')
      }
      await this.db.put('settings', targetId, 'active-project-id')
      return this.projectsSnapshot()
    }
    if (action === 'rename') {
      const targetId = String(payload.id || '').trim()
      const name = String(payload.name || '').trim().slice(0, 36)
      if (!targetId || targetId === 'default') throw new Error('默认项目不可重命名')
      if (!name) throw new Error('文件夹名称不能为空')
      const hit = folders.find((f) => f.id === targetId)
      if (!hit) throw new Error('项目文件夹不存在')
      hit.name = name
      hit.updated_at = nowIso()
      await this.db.put('settings', folders, 'project-folders')
      return this.projectsSnapshot()
    }
    if (action === 'delete') {
      const targetId = String(payload.id || '').trim()
      if (!targetId || targetId === 'default') throw new Error('默认项目不可移除')
      const nextFolders = folders.filter((f) => f.id !== targetId)
      await this.db.put('settings', nextFolders, 'project-folders')
      const allImages = await this.db.getAll('images') as StoredImage[]
      const affectedImgs = allImages.filter((i) => i.project_id === targetId)
      if (affectedImgs.length) {
        const tx = this.db.transaction('images', 'readwrite')
        for (const img of affectedImgs) {
          tx.store.put({ ...img, project_id: 'default' })
        }
        await tx.done
      }
      const allJobs = await this.db.getAll('jobs') as Array<Record<string, any>>
      const affectedJobs = allJobs.filter((j) => j.project_id === targetId)
      if (affectedJobs.length) {
        const jtx = this.db.transaction('jobs', 'readwrite')
        for (const j of affectedJobs) {
          jtx.store.put({ ...j, project_id: 'default' })
        }
        await jtx.done
      }
      if ((await this.activeProjectId()) === targetId) {
        await this.db.put('settings', 'default', 'active-project-id')
      }
      return this.projectsSnapshot()
    }
    throw new Error(`不支持的项目文件夹操作：${action}`)
  }

  private computePromptSources(items: Array<Record<string, any>>) {
    let imageCount = 0
    let videoCount = 0
    for (const item of items) {
      const isVideo = String(item.media_type || '').toLowerCase() === 'video' || item.source_id === 'video'
      if (isVideo) videoCount += 1
      else imageCount += 1
    }
    return [
      { id: 'image', name: '生图提示词', count: imageCount, status: 'ready' },
      { id: 'video', name: '视频运镜词', count: videoCount, status: 'ready' },
    ]
  }

  private normalizePromptEntry(raw: Record<string, any>, fallbackId = ''): Record<string, any> {
    const title = String(raw.title || '').trim().slice(0, 120)
    const prompt = String(raw.prompt || '').trim().slice(0, 20000)
    if (!title || !prompt) throw new Error('提示词标题与正文不能为空')
    const mediaType = (String(raw.media_type || '').toLowerCase() === 'video' || raw.source_id === 'video') ? 'video' : 'image'
    const category = String(raw.category || '').trim().slice(0, 60)
    const subCategory = String(raw.sub_category || '').trim().slice(0, 60)
    let tags: string[] = []
    if (typeof raw.tags === 'string') {
      tags = raw.tags.split(/[,，、\n]+/).map((s) => s.trim()).filter(Boolean).slice(0, 10)
    } else if (Array.isArray(raw.tags)) {
      tags = raw.tags.map((s) => String(s || '').trim()).filter(Boolean).slice(0, 10)
    }
    const rawPreview = String(raw.cover_data_url || raw.preview || '').trim()
    const preview = (
      rawPreview.startsWith('https://')
      || rawPreview.startsWith('http://')
      || rawPreview.startsWith('data:image/')
      || rawPreview.startsWith('/api/gallery/image?')
      || rawPreview.startsWith('/api/prompts/cover?')
      || /^\/prompt-covers\/[A-Za-z0-9_.-]+$/.test(rawPreview)
    ) ? rawPreview : ''
    const now = nowIso()
    const id = String(raw.id || fallbackId || '').trim() || `prompt-${crypto.randomUUID().slice(0, 8)}`
    return {
      id,
      title,
      prompt,
      prompt_teaser: '',
      locked: false,
      media_type: mediaType,
      category,
      sub_category: subCategory,
      preview,
      source_id: mediaType,
      source_name: mediaType === 'video' ? '视频运镜词' : '生图提示词',
      tags,
      image_mode: String(raw.image_mode || 'generate'),
      image_model: String(raw.image_model || '').trim().slice(0, 60),
      aspect_ratio: String(raw.aspect_ratio || '').trim().slice(0, 24),
      created_at: String(raw.created_at || now),
      updated_at: String(raw.updated_at || now),
    }
  }

  private async fetchStarterItems(): Promise<Array<Record<string, any>>> {
    try {
      const response = await fetch(new URL('prompt-showcase.json', document.baseURI), { cache: 'reload' })
      if (!response.ok) return []
      const data = await response.json()
      const rawItems = Array.isArray(data?.items) ? data.items : []
      const parsed: Array<Record<string, any>> = []
      for (const entry of rawItems) {
        if (!plainRecord(entry)) continue
        try {
          parsed.push(this.normalizePromptEntry(entry))
        } catch {}
      }
      return parsed
    } catch {
      return []
    }
  }

  private async persistPromptLibrary(items: Array<Record<string, any>>) {
    const syncedAt = nowIso()
    const sources = this.computePromptSources(items)
    const snapshot: PromptLibrary = {
      items,
      sources,
      synced_at: syncedAt,
    }
    this.promptLibrary = snapshot
    await this.db.put('settings', { items, synced_at: syncedAt }, MY_PROMPTS_KEY)
    return snapshot
  }

  private async loadPromptLibrary(force = false) {
    if (!force && this.promptLibrary) return this.promptLibrary
    const stored = await this.db.get('settings', MY_PROMPTS_KEY) as { items?: Array<Record<string, any>>; synced_at?: string } | undefined
    if (stored && Array.isArray(stored.items)) {
      const items = stored.items.filter(plainRecord)
      const snapshot: PromptLibrary = {
        items,
        sources: this.computePromptSources(items),
        synced_at: String(stored.synced_at || nowIso()),
      }
      this.promptLibrary = snapshot
      return snapshot
    }
    const starters = await this.fetchStarterItems()
    return this.persistPromptLibrary(starters)
  }

  private async librarySnapshot() {
    const library = await this.loadPromptLibrary()
    return {
      sources: library.sources,
      syncing: false,
      synced_at: library.synced_at,
      prompt_count: library.items.length,
      encrypted_vault: false,
      custom_library: true,
    }
  }

  private async refreshLibrary() {
    await this.loadPromptLibrary(true)
    return { ok: true }
  }

  private async createPromptItem(payload: Record<string, any>) {
    const lib = await this.loadPromptLibrary()
    const item = this.normalizePromptEntry(payload)
    const next = [item, ...lib.items.filter((x) => x.id !== item.id)]
    await this.persistPromptLibrary(next)
    return { item, snapshot: await this.librarySnapshot() }
  }

  private async updatePromptItem(payload: Record<string, any>) {
    const id = String(payload.id || '').trim()
    if (!id) throw new Error('缺少提示词 ID')
    const lib = await this.loadPromptLibrary()
    const idx = lib.items.findIndex((x) => x.id === id)
    if (idx < 0) throw new Error('找不到要更新的提示词模板')
    const cur = lib.items[idx]!
    const merged: Record<string, any> = {
      ...cur,
      ...payload,
      id,
      created_at: cur.created_at || nowIso(),
      updated_at: nowIso(),
    }
    if (payload.clear_cover) {
      merged.preview = ''
      delete merged.cover_data_url
    }
    const updated = this.normalizePromptEntry(merged, id)
    const next = [...lib.items]
    next[idx] = updated
    await this.persistPromptLibrary(next)
    return { item: updated, snapshot: await this.librarySnapshot() }
  }

  private async deletePromptItems(payload: Record<string, any>) {
    const lib = await this.loadPromptLibrary()
    if (payload.clear_all) {
      const deleted = lib.items.length
      await this.persistPromptLibrary([])
      return { deleted, snapshot: await this.librarySnapshot() }
    }
    const targetIds = new Set(
      (Array.isArray(payload.ids) ? payload.ids : (payload.id ? [payload.id] : []))
        .map((x: unknown) => String(x || '').trim())
        .filter(Boolean),
    )
    if (!targetIds.size) throw new Error('缺少要删除的提示词 ID')
    const next = lib.items.filter((x) => !targetIds.has(String(x.id || '')))
    const deleted = lib.items.length - next.length
    if (!deleted) throw new Error('找不到要删除的提示词')
    await this.persistPromptLibrary(next)
    return { deleted, snapshot: await this.librarySnapshot() }
  }

  private async importPromptItems(payload: Record<string, any>) {
    const rawItems = Array.isArray(payload.items) ? payload.items : []
    if (!rawItems.length) throw new Error('导入 JSON 须包含非空 items 数组')
    const parsed: Array<Record<string, any>> = []
    for (const raw of rawItems.slice(0, 2000)) {
      if (!plainRecord(raw)) continue
      try {
        parsed.push(this.normalizePromptEntry(raw))
      } catch {}
    }
    if (!parsed.length) throw new Error('未找到有效提示词（每条须包含非空 title 与 prompt）')
    const lib = await this.loadPromptLibrary()
    const mode = String(payload.mode || 'merge').toLowerCase() === 'replace' ? 'replace' : 'merge'
    let next: Array<Record<string, any>>
    let imported = 0
    if (mode === 'replace') {
      next = parsed
      imported = parsed.length
    } else {
      const seen = new Set(lib.items.map((x) => `${x.title}\n${x.prompt}`))
      const seenIds = new Set(lib.items.map((x) => x.id))
      const additions: Array<Record<string, any>> = []
      for (const item of parsed) {
        const key = `${item.title}\n${item.prompt}`
        if (seen.has(key)) continue
        if (seenIds.has(item.id)) item.id = `prompt-${crypto.randomUUID().slice(0, 8)}`
        seen.add(key)
        seenIds.add(item.id)
        additions.push(item)
      }
      imported = additions.length
      next = [...additions, ...lib.items]
    }
    await this.persistPromptLibrary(next)
    return { imported, total: next.length, snapshot: await this.librarySnapshot() }
  }

  private async resetPromptStarters() {
    const lib = await this.loadPromptLibrary()
    const starters = await this.fetchStarterItems()
    const seen = new Set(lib.items.map((x) => `${x.title}\n${x.prompt}`))
    const additions = starters.filter((s) => !seen.has(`${s.title}\n${s.prompt}`))
    await this.persistPromptLibrary([...lib.items, ...additions])
    return { added: additions.length, snapshot: await this.librarySnapshot() }
  }

  private async exportPromptItems() {
    const lib = await this.loadPromptLibrary()
    return {
      version: 1,
      custom_library: true,
      exported_at: nowIso(),
      total: lib.items.length,
      items: lib.items,
    }
  }

  private async promptPage(params: URLSearchParams) {
    const library = await this.loadPromptLibrary()
    const offset = Math.max(0, Number(params.get('offset') || 0))
    const limit = Math.min(60, Math.max(1, Number(params.get('limit') || 24)))
    const keyword = String(params.get('keyword') || '').trim().toLocaleLowerCase()
    const source = String(params.get('source') || '')
    const category = String(params.get('category') || '')
    const sourceItems = library.items.filter((item) => !source || item.source_id === source)
    const categoryLabel = (item: Record<string, any>) => [item.category, item.sub_category]
      .map((value) => String(value || '').trim())
      .filter(Boolean)
      .join(' / ')
    const categories = [...new Set(sourceItems.map(categoryLabel).filter(Boolean))]
      .sort((left, right) => String(left).localeCompare(String(right), 'zh-CN'))
    const items = sourceItems.filter((item) => {
      const itemCategory = categoryLabel(item)
      if (category && itemCategory !== category) return false
      if (!keyword) return true
      return ['title', 'prompt', 'category', 'sub_category', 'source_name', 'image_model']
        .map((field) => String(item[field] || ''))
        .concat(Array.isArray(item.tags) ? item.tags.map(String) : [])
        .join(' ')
        .toLocaleLowerCase()
        .includes(keyword)
    })
    return {
      items: items.slice(offset, offset + limit), total: items.length, offset, limit,
      has_more: offset + limit < items.length, categories, encrypted_vault: false,
    }
  }

  private async assistPromptViaChat(payload: Record<string, any>) {
    const itemId = String(payload.item_id || '').trim()
    const query = String(payload.query || '').trim()
    const customTwist = String(payload.custom_twist || '').trim()
    const basePrompt = String(payload.base_prompt || '').trim()
    const mediaType = String(payload.media_type || 'image') === 'video' ? 'video' : 'image'
    const lib = await this.loadPromptLibrary().catch(() => null)
    const cardMeta = itemId && lib ? lib.items.find((x) => x.id === itemId) : null
    const sourcePrompt = basePrompt || String(cardMeta?.prompt || '').trim()
    if (!query && !sourcePrompt) throw new Error('请输入创作想法或选择已有提示词进行 AI 改写')

    const { connection, apiKey } = await this.resolveConnection(payload.connection_id)
    const requestedModel = String(payload.model || '').trim()
    const targetModel = requestedModel || connection.chat_models?.[0] || ''
    if (!targetModel) throw new Error('请先在「AI 配置」中为当前密钥同步或配置至少一个对话模型')

    const userInstruction = sourcePrompt
      ? [
          cardMeta?.title ? `原提示词标题：${cardMeta.title}` : '',
          `原提示词内容：${sourcePrompt}`,
          `目标载体：${mediaType === 'video' ? '视频运镜与动作提示词' : '高精度图像生成提示词'}`,
          `改写或扩写要求：${customTwist || query || '请保留核心意境，丰富光影、构图与质感细节。'}`,
        ].filter(Boolean).join('\n')
      : [
          `目标载体：${mediaType === 'video' ? '视频生成提示词（含主体动作、景别推拉摇移、节奏与光影）' : '图像生成提示词（含构图、主体细节、材质、光线与风格）'}`,
          `创作需求：${query}`,
          customTwist ? `补充要求：${customTwist}` : '',
        ].filter(Boolean).join('\n')

    const res = await fetch(apiUrl(connection.base_url, '/v1/chat/completions'), {
      method: 'POST',
      redirect: 'error',
      headers: authHeaders(connection.base_url, apiKey, { 'Content-Type': 'application/json' }),
      credentials: authCredentials(connection.base_url),
      body: JSON.stringify({
        model: targetModel,
        stream: false,
        temperature: 0.6,
        messages: [
          {
            role: 'system',
            content: '你是用户的 AI 提示词创作助手。请根据创作需求撰写或改写高质量、可直接用于 AI 生图/生视频的完整专业提示词，并在末尾附带 ```xiaoan-prompt {"title":"简短中文标题","category":"分类","tags":["标签1","标签2"],"prompt":"完整提示词正文","aspect_ratio":"1:1"} ``` 结构块。',
          },
          { role: 'user', content: userInstruction },
        ],
      }),
    })
    if (!res.ok) throw await responseError(res)
    const respData = await res.json()
    const rawText = String(respData?.choices?.[0]?.message?.content || '').trim()
    if (!rawText) throw new Error('对话模型未返回有效提示词内容')
    const extracted = parsePromptVaultCompletion(rawText, cardMeta?.title || 'AI 定制提示词')
    return {
      ok: true,
      cached: false,
      item_id: itemId,
      media_type: mediaType,
      ...extracted,
      model_used: targetModel,
      connection_name: connection.name,
      usage: respData?.usage || null,
    }
  }

  private async storageSnapshot() {
    const allImages = await this.db.getAll('images') as StoredImage[]
    const images = allImages.filter((i) => !i.is_reference_only)
    const estimate: StorageEstimate = await navigator.storage?.estimate?.().catch(() => ({})) || {}
    const persisted = await navigator.storage?.persisted?.().catch(() => false) || false
    const videoCount = images.filter((i) => i.media_type === 'video').length
    return {
      output_dir: '此浏览器 / 小安作品库',
      default_output_dir: '此浏览器 / 小安作品库',
      source: 'browser',
      locked: true,
      image_count: images.length,
      photo_count: images.length - videoCount,
      video_count: videoCount,
      total_bytes: images.reduce((sum, image) => sum + Number(image.bytes || image.blob?.size || 0), 0),
      browser_persisted: persisted,
      quota_bytes: Number(estimate.quota || 0),
      usage_bytes: Number(estimate.usage || 0),
    }
  }

  private async storageAction(payload: Record<string, any>) {
    if (payload.action === 'persist') {
      const persisted = await navigator.storage?.persist?.().catch(() => false) || false
      return { ...(await this.storageSnapshot()), browser_persisted: persisted }
    }
    if (payload.action === 'clear') {
      const transaction = this.db.transaction(['jobs', 'images'], 'readwrite')
      await Promise.all([transaction.objectStore('jobs').clear(), transaction.objectStore('images').clear(), transaction.done])
      for (const url of this.objectUrls.values()) URL.revokeObjectURL(url)
      this.objectUrls.clear()
      return this.storageSnapshot()
    }
    throw new Error('浏览器作品库不使用本地目录')
  }

  private async imageUrl(imageId: string) {
    const existing = this.objectUrls.get(imageId)
    if (existing) return existing
    const image = await this.db.get('images', imageId) as StoredImage | undefined
    if (!image) return ''
    if (!image.blob || !image.blob.size) return image.remote_url || ''
    const url = URL.createObjectURL(image.blob)
    this.objectUrls.set(imageId, url)
    return url
  }

  private async hydrateReferences(refIds: unknown, publicUrls?: unknown): Promise<Array<{ id: string; name: string; url: string }>> {
    const out: Array<{ id: string; name: string; url: string }> = []
    if (Array.isArray(publicUrls)) {
      for (const raw of publicUrls) {
        const u = String(raw || '').trim()
        if (u && !isDataImageUrl(u)) out.push({ id: '', name: '参考图 ' + (out.length + 1), url: u })
      }
    }
    if (Array.isArray(refIds) && refIds.length) {
      for (let i = 0; i < refIds.length; i += 1) {
        const rid = String(refIds[i] || '').trim()
        if (!rid) continue
        const url = await this.imageUrl(rid)
        if (url) out.push({ id: rid, name: `参考图 ${out.length + 1}`, url })
      }
    }
    return out
  }

  private imagePublic(image: StoredImage, url: string, references: Array<{ id: string; name: string; url: string }> = []) {
    const { blob: _blob, job_id: _jobId, is_reference_only: _refOnly, ...publicImage } = image
    return {
      ...publicImage,
      media_type: image.media_type || 'image',
      project_id: image.project_id || 'default',
      starred: Boolean(image.starred),
      relative_path: image.name,
      url,
      ...(references.length ? { references, reference_count: references.length } : {}),
    }
  }

  private async galleryRecords(keyword = '', mediaType = 'all', projectId = 'all', starredOnly = false) {
    const value = keyword.trim().toLocaleLowerCase()
    const folders = await this.storedProjectFolders()
    const validIds = new Set(folders.map((f) => f.id))
    const images = await this.db.getAll('images') as StoredImage[]
    return images.filter((image) => {
      if (image.is_reference_only) return false
      const kind = image.media_type || 'image'
      if (mediaType === 'image' && kind !== 'image') return false
      if (mediaType === 'video' && kind !== 'video') return false
      if (starredOnly && !image.starred) return false
      const itemProj = image.project_id && validIds.has(image.project_id) ? image.project_id : 'default'
      if (projectId && projectId !== 'all' && itemProj !== projectId) return false
      return !value || `${image.name} ${image.prompt} ${image.model}`.toLocaleLowerCase().includes(value)
    })
  }

  private async galleryPage(params: URLSearchParams) {
    const offset = Math.max(0, Number(params.get('offset') || 0))
    const limit = Math.min(80, Math.max(1, Number(params.get('limit') || 24)))
    const sort = String(params.get('sort') || 'created_desc')
    const mediaType = String(params.get('media_type') || 'all')
    const projectId = String(params.get('project_id') || 'all')
    const starredOnly = params.get('starred') === '1' || params.get('starred') === 'true'
    const records = await this.galleryRecords(String(params.get('keyword') || ''), mediaType, projectId, starredOnly)
    records.sort((left, right) => {
      let result = 0
      if (sort.startsWith('name_')) result = left.name.localeCompare(right.name, 'zh-CN')
      else if (sort.startsWith('size_')) result = left.bytes - right.bytes
      else result = left.created_at.localeCompare(right.created_at)
      return sort.endsWith('_desc') ? -result : result
    })
    const safeOffset = records.length && offset >= records.length ? Math.floor((records.length - 1) / limit) * limit : offset
    const pageRecords = records.slice(safeOffset, safeOffset + limit)
    const items = await Promise.all(pageRecords.map(async (image) => (
      this.imagePublic(image, await this.imageUrl(image.id), await this.hydrateReferences(image.reference_ids, image.reference_images))
    )))
    return {
      items, total: records.length, offset: safeOffset, limit,
      page: Math.floor(safeOffset / limit) + 1,
      page_count: Math.max(1, Math.ceil(records.length / limit)),
      has_previous: safeOffset > 0,
      has_more: safeOffset + items.length < records.length,
      sort,
      media_type: mediaType,
    }
  }

  private async selectedImages(payload: Record<string, any>) {
    const scope = String(payload.scope || 'ids')
    const mediaType = scope === 'query' ? String(payload.media_type || 'all') : 'all'
    const records = await this.galleryRecords(scope === 'query' ? String(payload.keyword || '') : '', mediaType)
    const ids = new Set(Array.isArray(payload.ids) ? payload.ids.map(String) : [])
    const excluded = new Set(Array.isArray(payload.exclude_ids) ? payload.exclude_ids.map(String) : [])
    const selected = scope === 'query' ? records.filter((image) => !excluded.has(image.id)) : records.filter((image) => ids.has(image.id))
    if (!selected.length) throw new Error('没有选中任何作品')
    if (selected.length > 1000) throw new Error('单次操作最多处理 1000 个作品')
    return selected
  }

  private async uploadGalleryImage(payload: Record<string, any>) {
    const dataUrl = String(payload.data_url || '').trim()
    if (!dataUrl.startsWith('data:image/')) throw new Error('仅支持上传 PNG、JPEG 或 WebP 图片')
    const resp = await fetch(dataUrl)
    const blob = await resp.blob()
    const id = randomId()
    const ext = blob.type === 'image/webp' ? '.webp' : blob.type === 'image/jpeg' ? '.jpg' : '.png'
    const rawName = String(payload.name || 'reference').replace(/\.[^.]+$/, '').slice(0, 40) || 'reference'
    const name = `${rawName}-${id.slice(0, 6)}${ext}`
    const createdAt = nowIso()
    const projectId = String(payload.project_id || await this.activeProjectId() || 'default')
    const record: StoredImage = {
      id,
      media_type: 'image',
      project_id: projectId,
      starred: false,
      name,
      bytes: blob.size,
      created_at: createdAt,
      blob,
      prompt: '',
      model: '',
      protocol: '',
      mode: 'upload',
      job_id: '',
    }
    await this.db.put('images', record)
    let url = this.objectUrls.get(id)
    if (!url) {
      url = URL.createObjectURL(blob)
      this.objectUrls.set(id, url)
    }
    return { id, media_type: 'image', project_id: projectId, starred: false, name, bytes: blob.size, created_at: createdAt, url }
  }

  private async galleryAction(payload: Record<string, any>) {
    const action = String(payload.action || '')
    if (action === 'star') {
      const images = await this.selectedImages(payload)
      const nextStar = payload.starred === undefined ? !images[0]?.starred : Boolean(payload.starred)
      const tx = this.db.transaction('images', 'readwrite')
      for (const img of images) {
        tx.store.put({ ...img, starred: nextStar })
      }
      await tx.done
      return { action: 'star', affected: images.length, starred: nextStar }
    }
    if (action === 'move_project') {
      const targetProj = String(payload.project_id || 'default').trim() || 'default'
      const images = await this.selectedImages(payload)
      const tx = this.db.transaction('images', 'readwrite')
      for (const img of images) {
        tx.store.put({ ...img, project_id: targetProj })
      }
      await tx.done
      return { action: 'move_project', affected: images.length, project_id: targetProj }
    }
    if (action !== 'delete') throw new Error('不支持的作品库操作')
    const images = await this.selectedImages(payload)
    const transaction = this.db.transaction('images', 'readwrite')
    for (const image of images) transaction.store.delete(image.id)
    await transaction.done
    for (const image of images) {
      const url = this.objectUrls.get(image.id)
      if (url) URL.revokeObjectURL(url)
      this.objectUrls.delete(image.id)
    }
    return { action: 'delete', affected: images.length, failed: 0, failures: [] }
  }

  private async failInterruptedJobs() {
    const jobs = await this.db.getAll('jobs') as Array<Record<string, any>>
    const interrupted = jobs.filter((job) => ['queued', 'running'].includes(job.status))
    if (interrupted.length) {
      const transaction = this.db.transaction('jobs', 'readwrite')
      for (const job of interrupted) {
        const completedAt = nowIso()
        transaction.store.put({
          ...job,
          status: 'failed',
          updated_at: completedAt,
          completed_at: completedAt,
          error: '页面在任务完成前关闭。' + (job.remote_task_id ? '已受理的任务 ID：' + job.remote_task_id : '浏览器任务已中断。'),
        })
      }
      await transaction.done
    }

    const sessions = await this.db.getAll('agent_sessions') as Array<Record<string, any>>
    const staleSessions = sessions.filter((s) => (
      ['running', 'awaiting_approval'].includes(String(s.status || ''))
      || (Array.isArray(s.messages) && s.messages.some((m: any) => m?.status === 'streaming'))
    ))
    if (staleSessions.length) {
      const sessTx = this.db.transaction('agent_sessions', 'readwrite')
      for (const s of staleSessions) {
        s.status = 'idle'
        s.updated_at = nowIso()
        for (const m of Array.isArray(s.messages) ? s.messages : []) {
          if (m?.status === 'streaming') {
            m.status = 'done'
            m.thinking_done = true
            if (!m.content && !(m.jobs?.length)) {
              m.content = '上次对话因页面刷新已中断，可重新发送或继续提问。'
            }
          }
          for (const tc of Array.isArray(m?.tool_calls) ? m.tool_calls : []) {
            if (tc?.status === 'running' || tc?.status === 'awaiting_approval') {
              tc.status = 'error'
              tc.output = tc.output || { error: '页面刷新中断了本次工具调用' }
            }
          }
        }
        sessTx.store.put(s)
      }
      await sessTx.done
    }
  }

  private async hydrateJob(job: Record<string, any>) {
    const result = job.result ? { ...job.result } : job.result
    const jobRefs = await this.hydrateReferences(job.reference_ids, job.reference_images)
    if (result?.images) {
      result.images = await Promise.all(result.images.map(async (image: Record<string, any>) => {
        const itemRefs = Array.isArray(image.reference_images) || (Array.isArray(image.reference_ids) && image.reference_ids.length)
          ? await this.hydrateReferences(image.reference_ids, image.reference_images)
          : jobRefs
        return {
          ...image,
          url: image.id ? await this.imageUrl(image.id) : '',
          ...(itemRefs.length ? { references: itemRefs, reference_count: itemRefs.length } : {}),
        }
      }))
    }
    if (result?.videos) {
      result.videos = await Promise.all(result.videos.map(async (video: Record<string, any>) => ({
        ...video,
        url: video.id ? await this.imageUrl(video.id) : '',
      })))
    }
    return {
      ...job,
      result,
      references: jobRefs,
      reference_count: jobRefs.length,
    }
  }

  private summary(job: Record<string, any>) {
    const result = job.result || {}
    const mediaType = job.media_type || result.media_type || (result.videos?.length ? 'video' : 'image')
    const image = result.images?.[0]
    const video = result.videos?.[0]
    const refCount = Array.isArray(job.references)
      ? job.references.length
      : (job.reference_images?.length ?? job.reference_ids?.length ?? 0)
    const status = normalizeJobStatus(job.status) || 'queued'
    const errorText = String(job.error || '')
    const errorKind = String(job.error_kind || '') || (errorText ? jobErrorMessage(errorText) : '')
    const attempts = Math.max(1, Number(job.attempts || 1))
    const maxAttempts = Math.max(1, Number(job.max_attempts || 1))
    const requested = Number(result.requested || job.count || 0)
    const succeeded = Number(result.succeeded || 0)
    let percent = isJobActiveStatus(status) ? 25 : 100
    if (status === 'queued') percent = 0
    else if (status === 'running') {
      const remote = String(job.remote_status || '').toLowerCase()
      if (remote === 'in_progress' || remote === 'running' || remote === 'processing') percent = 55
      else if (remote === 'queued' || remote === 'pending') percent = 8
      else if (requested > 0 && succeeded > 0) percent = 20 + Math.round(70 * Math.min(1, succeeded / requested))
    }
    return {
      id: job.id,
      media_type: mediaType,
      project_id: job.project_id || 'default',
      name: job.name,
      status,
      status_label: jobStatusLabel(status),
      created_at: job.created_at,
      started_at: job.started_at || '',
      updated_at: job.updated_at || job.completed_at || job.created_at,
      completed_at: job.completed_at || '',
      duration_seconds: Number(result.duration_seconds || 0) || jobDurationSeconds(job),
      progress: {
        percent: Math.max(0, Math.min(isJobActiveStatus(status) ? 99 : 100, percent)),
        stage: isJobActiveStatus(status) ? 'running' : status,
        remote_status: String(job.remote_status || ''),
        known: true,
      },
      queue_reason: String(job.queue_reason || ''),
      attempts,
      max_attempts: maxAttempts,
      error_kind: errorKind,
      error_label: errorKind ? (JOB_ERROR_LABELS[errorKind] || '未知错误') : '',
      retryable: Boolean(job.retryable),
      resumable: Boolean(job.remote_task_id),
      can_cancel: isJobActiveStatus(status),
      can_retry: !isJobActiveStatus(status) && status !== 'completed',
      model: job.model,
      prompt: String(job.prompt || '').slice(0, 140),
      full_prompt: String(job.prompt || ''),
      connection_id: job.connection_id,
      connection_name: job.connection_name,
      submitted_aspect_ratio: String(job.submitted_aspect_ratio || job.aspect_ratio || ''),
      submitted_image_size: String(job.submitted_image_size || job.image_size || ''),
      reference_count: refCount,
      count: result.requested || job.count,
      concurrency: job.concurrency,
      succeeded: result.succeeded || 0,
      failed: result.failed || 0,
      thumbnail_url: image?.url || '',
      video_url: video?.url || '',
      error: errorText.slice(0, 240),
    }
  }

  private async jobHistory(params: URLSearchParams) {
    const limit = Math.min(100, Math.max(1, Number(params.get('limit') || 50)))
    const offset = Math.max(0, Number(params.get('offset') || 0))
    const mediaType = String(params.get('media_type') || 'all')
    const projectId = String(params.get('project_id') || 'all')
    const statusFilter = normalizeJobStatus(params.get('status') || 'all')
    const keyword = String(params.get('keyword') || '').trim().toLowerCase()
    let jobs = await this.db.getAll('jobs') as Array<Record<string, any>>
    if (mediaType === 'image' || mediaType === 'video') {
      jobs = jobs.filter((j) => (j.media_type || 'image') === mediaType)
    }
    if (projectId && projectId !== 'all') {
      jobs = jobs.filter((j) => (j.project_id || 'default') === projectId)
    }
    if (statusFilter) {
      jobs = jobs.filter((j) => normalizeJobStatus(j.status) === statusFilter)
    }
    if (keyword) {
      jobs = jobs.filter((j) => (
        String(j.name || '').toLowerCase().includes(keyword)
        || String(j.prompt || '').toLowerCase().includes(keyword)
        || String(j.model || '').toLowerCase().includes(keyword)
        || String(j.connection_name || '').toLowerCase().includes(keyword)
      ))
    }
    jobs.sort((left, right) => String(right.updated_at || right.created_at).localeCompare(String(left.updated_at || left.created_at)))
    const counts: Record<string, number> = {}
    for (const status of JOB_STATUSES) counts[status] = 0
    for (const job of jobs) {
      const status = normalizeJobStatus(job.status) || 'queued'
      counts[status] = (counts[status] || 0) + 1
    }
    const window = jobs.slice(offset, offset + limit)
    const hydrated = await Promise.all(window.map((job) => this.hydrateJob(job)))
    return {
      items: hydrated.map((job) => this.summary(job)),
      total: jobs.length,
      offset,
      limit,
      counts,
      active: JOB_ACTIVE_STATUSES.reduce((sum, status) => sum + (counts[status] || 0), 0),
    }
  }

  private async taskCenterSnapshot() {
    const jobs = await this.db.getAll('jobs') as Array<Record<string, any>>
    const counts: Record<string, number> = {}
    for (const status of JOB_STATUSES) counts[status] = 0
    for (const job of jobs) {
      const status = normalizeJobStatus(job.status) || 'queued'
      counts[status] = (counts[status] || 0) + 1
    }
    return {
      statuses: JOB_STATUSES.map((status) => ({
        id: status,
        label: JOB_STATUS_LABELS[status],
        hint: '',
        active: JOB_ACTIVE_STATUSES.includes(status),
      })),
      counts,
      concurrency: {
        limits: { max_total: 1, max_per_model: 1, max_per_connection: 1 },
        in_flight: this.activeJobs.size,
        by_model: {},
        by_connection: {},
        available: Math.max(0, 1 - this.activeJobs.size),
      },
      retry_policy: { max_attempts: 1, note: '浏览器模式不自动重试' },
      processes: { running: 0, job_ids: [] },
      error_kinds: Object.entries(JOB_ERROR_LABELS).map(([kind, label]) => ({
        id: kind,
        label,
        retryable: ['timeout', 'network', 'upstream', 'rate_limit'].includes(kind),
      })),
    }
  }

  private async cancelJob(jobId: string) {
    const job = await this.db.get('jobs', jobId) as Record<string, any> | undefined
    if (!job) throw new Error('任务不存在')
    if (!isJobActiveStatus(job.status)) throw new Error('任务已结束，无法取消')
    const finishedAt = nowIso()
    const remoteTaskId = String(job.remote_task_id || '')
    // 浏览器模式没有服务端代理，无法调用上游取消接口；明确说明而不是假装成功。
    const note = remoteTaskId
      ? `已取消：浏览器模式仅本地停止，上游任务 ${remoteTaskId} 可能仍在生成`
      : '已取消：浏览器模式仅本地停止'
    const cancelled = {
      ...job,
      status: 'cancelled',
      cancel_requested: true,
      updated_at: finishedAt,
      completed_at: finishedAt,
      error: note,
      error_kind: 'cancelled',
      retryable: false,
    }
    await this.db.put('jobs', cancelled)
    this.activeJobs.delete(jobId)
    return {
      ...this.summary(cancelled),
      cancelled: true,
      note,
      process: { found: false, terminated: false, killed: false },
      remote: { attempted: false, supported: null, confirmed: false, detail: '浏览器模式无服务端代理，未尝试上游取消' },
    }
  }

  private async retryJob(jobId: string) {
    const job = await this.db.get('jobs', jobId) as Record<string, any> | undefined
    if (!job) throw new Error('任务不存在')
    const status = normalizeJobStatus(job.status)
    if (JOB_ACTIVE_STATUSES.includes(status)) throw new Error('任务仍在进行中，无需重试')
    if (status === 'completed') throw new Error('任务已完成，无需重试')
    const refCount = Number(job.reference_ids?.length || job.reference_images?.length || 0)
    if (refCount > 0) throw new Error('浏览器模式无法复用原参考图，请在创作台按原参数重新提交')
    const spec: Record<string, any> = {
      media_type: job.media_type || 'image',
      model: job.model,
      prompt: job.prompt,
      project_id: job.project_id,
      connection_id: job.connection_id,
      count: job.count,
    }
    if ((job.media_type || 'image') === 'video') {
      spec.resolution = job.resolution
      spec.seconds = job.seconds
      spec.aspect_ratio = job.aspect_ratio
      spec.task_mode = job.task_mode
    } else {
      spec.size = job.image_size || job.submitted_image_size || job.resolution
    }
    const created = await this.createJob(spec)
    await this.db.put('jobs', { ...job, retried_to: created.id })
    return { retried_from: jobId, job: created }
  }

  /**
   * 浏览器模式的取消只能「本地停止」：已发出的请求无法撤回，
   * 因此这里丢弃迟到的终态写入，避免把用户已取消的任务又写成完成/失败。
   */
  private async putJobRespectingCancel(jobId: string, job: Record<string, any>): Promise<boolean> {
    const latest = await this.db.get('jobs', jobId) as Record<string, any> | undefined
    if (latest?.cancel_requested && normalizeJobStatus(latest.status) === 'cancelled') return false
    await this.db.put('jobs', job)
    return true
  }

  private async getJob(jobId: string) {
    const job = await this.db.get('jobs', jobId) as Record<string, any> | undefined
    if (!job) throw new Error('任务不存在')
    return this.hydrateJob(job)
  }

  private async deleteJobHistory(jobId: string) {
    const job = await this.db.get('jobs', jobId) as Record<string, any> | undefined
    if (!job) throw new Error('任务不存在')
    if (this.activeJobs.has(jobId) || ['queued', 'running'].includes(String(job.status))) {
      throw new Error('生成中的任务不能删除')
    }
    await this.db.delete('jobs', jobId)
    return { id: jobId, deleted: true, images_preserved: true }
  }

  private async assertPresetConcurrencyAllowed() {
    if (!this.activeJobs.size) return
    for (const activeId of this.activeJobs) {
      const running = await this.db.get('jobs', activeId) as Record<string, any> | undefined
      if (!running || !['queued', 'running'].includes(String(running.status || ''))) continue
      const connId = String(running.connection_id || '')
      if (connId.startsWith('preset-') || running.is_preset) {
        throw new Error('免费体验通道同时仅限运行 1 个任务（单并发），请等待当前任务完成，或在右上角填入个人密钥解锁高并发与多模型并行')
      }
    }
  }

  private async createJob(payload: Record<string, any>): Promise<Record<string, any>> {
    const requestedKind = String(payload.media_type || '').toLowerCase()
    const model = String(payload.model || (requestedKind === 'video' ? 'seedance2.5' : DEFAULT_MODEL)).trim()
    const isVideo = requestedKind === 'video' || classifyModelKind(model) === 'video'
    if (isVideo) return this.createVideoJob(payload, model)

    const continueJobId = String(payload.continue_job_id || '').trim()
    const previousJob = continueJobId ? await this.db.get('jobs', continueJobId) as Record<string, any> | undefined : undefined
    if (continueJobId && !previousJob) throw new Error('要继续的任务不存在')
    if (previousJob && ['queued', 'running'].includes(previousJob.status)) throw new Error('请等待当前任务结束后再继续')

    const projectId = String(payload.project_id || previousJob?.project_id || await this.activeProjectId() || 'default')
    const execRefs: string[] = []
    const publicUrlsOnly: string[] = []
    const storedRefIds: string[] = []

    const persistBlobAsRef = async (blob: Blob, nameHint = 'reference') => {
      if (!['image/png', 'image/jpeg', 'image/webp'].includes(blob.type)) {
        throw new Error('参考图仅支持 PNG、JPEG、WebP')
      }
      if (!blob.size || blob.size > 32 * 1024 * 1024) {
        throw new Error('单张参考图大小不能超过 32 MiB')
      }
      const id = randomId()
      const ext = blob.type === 'image/webp' ? '.webp' : blob.type === 'image/jpeg' ? '.jpg' : '.png'
      const refRec: StoredImage = {
        id,
        media_type: 'image',
        project_id: projectId,
        is_reference_only: true,
        name: `${String(nameHint || 'reference').replace(/\.[^.]+$/, '').slice(0, 32) || 'reference'}${ext}`,
        blob,
        bytes: blob.size,
        created_at: nowIso(),
        job_id: '',
        prompt: '',
        model: '',
        protocol: '',
        mode: 'reference',
      }
      await this.db.put('images', refRec)
      storedRefIds.push(id)
    }

    if (Array.isArray(payload.ordered_reference_images)) {
      if (payload.ordered_reference_images.length > 14) throw new Error('最多支持 14 张参考图')
      for (const entry of payload.ordered_reference_images) {
        const kind = String(entry?.kind || 'url').toLowerCase()
        if (kind === 'url') {
          const [validated] = seedreamReferences([entry?.value])
          execRefs.push(validated!)
          publicUrlsOnly.push(validated!)
        } else if (kind === 'data_url') {
          const rawUrl = String(entry?.value || '').trim()
          if (!isDataImageUrl(rawUrl)) throw new Error('本地参考图格式须为 PNG、JPEG 或 WebP')
          const blob = await (await fetch(rawUrl)).blob()
          await persistBlobAsRef(blob, entry?.name)
          execRefs.push(rawUrl)
        } else if (kind === 'asset') {
          const assetId = String(entry?.asset_id || '').trim()
          const asset = assetId ? await this.db.get('images', assetId) as StoredImage | undefined : undefined
          if (!asset || (asset.media_type && asset.media_type !== 'image')) {
            throw new Error('引用的参考作品不存在或非图片类型')
          }
          if (asset.remote_url) {
            try {
              const [validated] = seedreamReferences([asset.remote_url])
              execRefs.push(validated!)
              publicUrlsOnly.push(validated!)
              continue
            } catch {}
          }
          if (!asset.blob || !asset.blob.size) throw new Error('该参考作品缺少可用图片内容')
          storedRefIds.push(asset.id)
          execRefs.push(await this.blobToDataUrl(asset.blob))
        }
      }
    } else if (Array.isArray(payload.reference_images)) {
      for (const item of payload.reference_images) {
        const raw = String(item || '').trim()
        if (!raw) continue
        if (isDataImageUrl(raw)) {
          const blob = await (await fetch(raw)).blob()
          await persistBlobAsRef(blob)
          execRefs.push(raw)
        } else {
          const [validated] = seedreamReferences([raw])
          execRefs.push(validated!)
          publicUrlsOnly.push(validated!)
        }
      }
    } else if (previousJob) {
      if (Array.isArray(previousJob.reference_images)) {
        for (const u of previousJob.reference_images) {
          execRefs.push(String(u))
          publicUrlsOnly.push(String(u))
        }
      }
      if (Array.isArray(previousJob.reference_ids)) {
        for (const rid of previousJob.reference_ids) {
          const asset = await this.db.get('images', String(rid)) as StoredImage | undefined
          if (asset?.blob?.size) {
            storedRefIds.push(asset.id)
            execRefs.push(await this.blobToDataUrl(asset.blob))
          }
        }
      }
    }

    const body = imageJobBody(model, { ...payload, reference_images: execRefs })
    const prompt = body.prompt || ''
    const { connection, apiKey } = await this.resolveConnection(payload.connection_id, model)
    if (connection.is_preset) await this.assertPresetConcurrencyAllowed()
    const count = body.n
    const concurrency = 1
    const { result: previousResult, batches: previousBatches } = continuationState(previousJob)
    const createdAt = nowIso()
    const batch = {
      id: randomId().slice(0, 16),
      status: 'queued',
      created_at: createdAt,
      completed_at: '',
      prompt,
      model,
      size: body.resolution,
      submitted_image_size: body.resolution,
      quality: body.provider_options?.quality || '',
      background: body.provider_options?.background || '',
      output_format: body.provider_options?.output_format || '',
      reference_images: publicUrlsOnly,
      reference_ids: storedRefIds,
      provider_options: body.provider_options,
      mode: body.provider_options?.layer ? 'layer' : execRefs.length ? 'image-to-image' : 'text-to-image',
      protocol: imageModelProtocol(model),
      connection_id: connection.id,
      connection_name: connection.name,
      count,
      concurrency,
    }
    const job = {
      id: continueJobId || randomId().slice(0, 16),
      media_type: 'image',
      project_id: projectId,
      batch_id: batch.id,
      name: previousJob
        ? deriveSmartJobTitle(prompt, previousJob.name, 'image')
        : deriveSmartJobTitle(prompt, payload.filename, 'image'),
      status: 'queued',
      created_at: previousJob?.created_at || createdAt,
      updated_at: createdAt,
      completed_at: '',
      prompt,
      model,
      connection_id: connection.id,
      connection_name: connection.name,
      is_preset: Boolean(connection.is_preset),
      protocol: batch.protocol,
      mode: batch.mode,
      size: batch.size,
      submitted_image_size: batch.submitted_image_size,
      quality: batch.quality,
      background: batch.background,
      output_format: batch.output_format,
      reference_images: publicUrlsOnly,
      reference_ids: storedRefIds,
      provider_options: batch.provider_options,
      count,
      concurrency,
      progress: [],
      result: mergeGenerationBatch(previousResult, previousBatches, batch, {}, 'queued'),
      error: '',
    }
    const transaction = this.db.transaction('jobs', 'readwrite')
    if (continueJobId) {
      const latest = await transaction.store.get(job.id)
      if (!latest || latest.updated_at !== previousJob?.updated_at || ['queued', 'running'].includes(latest.status)) {
        throw new Error('任务状态已更新，请刷新后再继续')
      }
    }
    await transaction.store.put(job)
    await transaction.done
    this.activeJobs.add(job.id)
    void this.runJob(job.id, body, connection.base_url, apiKey, String(payload.filename || ''), previousResult, previousBatches, batch).finally(() => this.activeJobs.delete(job.id))
    return this.hydrateJob(job)
  }

  private buildVideoSubmitBody(opts: {
    model: string
    prompt: string
    seconds: number
    resolution: string
    aspectRatio: string
    taskMode: string
    refImages: string[]
    refVideos: string[]
    refAudios: string[]
    lastFrame: string
    grokRefMode?: string
    style?: number
    seed?: number | null
  }): { body: Record<string, any>; effectiveRes: string; effectiveMode: string } {
    const spec = videoModelSpec(opts.model)
    const lowerModel = String(opts.model || '').toLowerCase()
    const isSeedance = lowerModel.startsWith('seedance')
    const effTaskMode = (isSeedance && ['generate', 'edit', 'extend'].includes(opts.taskMode)) ? opts.taskMode : 'generate'
    const safeLastFrame = spec.supports_last_frame ? String(opts.lastFrame || '').trim() : ''
    const refImages = opts.refImages || []
    const refVideos = opts.refVideos || []
    const refAudios = opts.refAudios || []
    const maxImgs = spec.max_reference_images ?? 10
    const maxVids = spec.max_reference_videos ?? 0
    const maxAuds = spec.max_reference_audios ?? 0
    const maxTotal = spec.max_total_references ?? 20

    if (refVideos.length && !spec.supports_reference_videos) {
      throw new Error(`模型 ${opts.model} 不支持参考视频（请改用 Seedance 系列、wan-3.0 或 magi2）`)
    }
    if (refAudios.length && !spec.supports_reference_audios) {
      throw new Error(`模型 ${opts.model} 不支持参考音频（请改用 Seedance 系列、wan-3.0、magi2 或 minimax-h3）`)
    }
    if (maxImgs && refImages.length > maxImgs) {
      throw new Error(`模型 ${opts.model} 最多支持 ${maxImgs} 张参考图片（当前传入 ${refImages.length} 张）`)
    }
    if (maxVids && refVideos.length > maxVids) {
      throw new Error(`模型 ${opts.model} 最多支持 ${maxVids} 段参考视频（当前传入 ${refVideos.length} 段）`)
    }
    if (maxAuds && refAudios.length > maxAuds) {
      throw new Error(`模型 ${opts.model} 最多支持 ${maxAuds} 段参考音频（当前传入 ${refAudios.length} 段）`)
    }
    if ((refImages.length + refVideos.length + refAudios.length) > maxTotal) {
      throw new Error(`模型 ${opts.model} 单次最多支持 ${maxTotal} 个多模态参考素材`)
    }

    let effectiveRes = String(opts.resolution || '720p').toLowerCase()
    if (isSeedance && (effTaskMode === 'edit' || effTaskMode === 'extend')) {
      if (refVideos.length !== 1 || refImages.length || refAudios.length || safeLastFrame) {
        throw new Error('Seedance 视频编辑与续拍延长模式必须且只能传入 1 段参考视频，不能同时混传图片或音频')
      }
      if (effectiveRes === '1080p' || effectiveRes === '4k') effectiveRes = '720p'
    } else if (isSeedance && refVideos.length && (effectiveRes === '1080p' || effectiveRes === '4k')) {
      effectiveRes = '720p'
    }

    const isGrok = lowerModel === 'grok-imagine-video-1.5'
    const grokRefMode = String(opts.grokRefMode || 'auto').toLowerCase()
    const grokSingleFirst = isGrok && refImages.length === 1 && !safeLastFrame && grokRefMode !== 'reference'
    if (isGrok && effectiveRes === '1080p' && (safeLastFrame || refImages.length > 1 || (refImages.length === 1 && grokRefMode === 'reference'))) {
      effectiveRes = '720p'
    }

    const cleanPrompt = String(opts.prompt || '').trim()
    if (!cleanPrompt && !grokSingleFirst) {
      throw new Error('请输入视频提示词（仅 grok-imagine-video-1.5 单张首帧模式可省略提示词）')
    }

    const body: Record<string, any> = {
      model: opts.model,
      ...(cleanPrompt ? { prompt: cleanPrompt } : {}),
      seconds: opts.seconds,
      resolution: effectiveRes,
      aspect_ratio: opts.aspectRatio,
    }

    if (lowerModel === 'muse-video') {
      if (refImages.length) body.reference_images = refImages
      return { body, effectiveRes, effectiveMode: refImages.length ? 'image-to-video' : 'text-to-video' }
    }

    if (lowerModel === 'minimax-h3') {
      const st = Number(opts.style || 0)
      if (st >= 1 && st <= 4) body.style = st
      if (opts.seed !== undefined && opts.seed !== null && Number.isInteger(Number(opts.seed)) && Number(opts.seed) >= 0 && Number(opts.seed) <= 2147483647) {
        body.seed = Number(opts.seed)
      }
      if (refImages.length) body.reference_images = refImages
      if (refAudios.length) body.reference_audios = refAudios
      const effectiveMode = (refImages.length && refAudios.length)
        ? 'reference-to-video'
        : refAudios.length
          ? 'audio-to-video'
          : refImages.length
            ? 'image-to-video'
            : 'text-to-video'
      return { body, effectiveRes, effectiveMode }
    }

    if (isGrok) {
      if (safeLastFrame) {
        body.last_frame = safeLastFrame
        if (refImages.length === 1) {
          body.input_reference = refImages[0]
        } else if (refImages.length > 1) {
          body.input_reference = refImages[0]
          body.reference_images = refImages.slice(1)
        }
      } else if (grokSingleFirst) {
        body.input_reference = refImages[0]
      } else if (refImages.length) {
        body.reference_images = refImages
      }
      return { body, effectiveRes, effectiveMode: (refImages.length || safeLastFrame) ? 'image-to-video' : 'text-to-video' }
    }

    if (isSeedance) {
      if (effTaskMode === 'edit' || effTaskMode === 'extend') {
        body.task_mode = effTaskMode
        body.references = [{ type: 'video', source: refVideos[0] }]
        return { body, effectiveRes, effectiveMode: effTaskMode }
      }
      if (safeLastFrame) {
        if (refVideos.length || refAudios.length) {
          throw new Error('使用尾帧（last_frame）过渡控制时不能同时混传参考视频或参考音频')
        }
        body.last_frame = safeLastFrame
        if (refImages.length === 1) {
          body.first_frame = refImages[0]
        } else if (refImages.length > 1) {
          throw new Error('Seedance 首尾帧过渡控制最多传入 1 张首帧图片 + 1 张尾帧图片')
        }
        return { body, effectiveRes, effectiveMode: 'image-to-video' }
      }
      if (refVideos.length || refAudios.length) {
        body.references = [
          ...refImages.map((source) => ({ type: 'image', role: 'reference', source })),
          ...refVideos.map((source) => ({ type: 'video', role: 'reference', source })),
          ...refAudios.map((source) => ({ type: 'audio', role: 'reference', source })),
        ]
        return { body, effectiveRes, effectiveMode: 'reference-to-video' }
      }
      if (refImages.length) {
        body.reference_images = refImages
        return { body, effectiveRes, effectiveMode: 'image-to-video' }
      }
      return { body, effectiveRes, effectiveMode: 'text-to-video' }
    }

    const activeModalities = (refImages.length ? 1 : 0) + (refVideos.length ? 1 : 0) + (refAudios.length ? 1 : 0)
    if (activeModalities >= 2) {
      body.references = [
        ...refImages.map((source) => ({ type: 'image', source })),
        ...refVideos.map((source) => ({ type: 'video', source })),
        ...refAudios.map((source) => ({ type: 'audio', source })),
      ]
      return { body, effectiveRes, effectiveMode: 'reference-to-video' }
    }
    if (refVideos.length) {
      body.reference_videos = refVideos
      return { body, effectiveRes, effectiveMode: 'reference-to-video' }
    }
    if (refAudios.length) {
      body.reference_audios = refAudios
      return { body, effectiveRes, effectiveMode: 'audio-to-video' }
    }
    if (refImages.length) {
      body.reference_images = refImages
      return { body, effectiveRes, effectiveMode: 'image-to-video' }
    }
    return { body, effectiveRes, effectiveMode: 'text-to-video' }
  }

  private parseDataUrlBlob(value: string, fallbackPrefix = 'item'): { blob: Blob; filename: string } | null {
    const raw = String(value || '').trim()
    if (raw.startsWith('blob-ref:')) {
      const hit = ephemeralMediaStore.get(raw)
      if (!hit) throw new Error('本地媒体文件句柄已失效，请重新选择文件后提交')
      return { blob: hit.blob, filename: hit.filename || `${fallbackPrefix}.bin` }
    }
    const match = raw.match(/^data:([a-z0-9.+-]+\/[a-z0-9.+-]+)(?:;[^,]*)?;base64,([\s\S]+)$/i)
    if (!match) return null
    const mime = match[1].toLowerCase()
    const bin = atob(match[2].replace(/\s+/g, ''))
    const bytes = new Uint8Array(bin.length)
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i)
    let ext = 'bin'
    if (mime.includes('jpeg') || mime.includes('jpg')) ext = 'jpg'
    else if (mime.includes('webp')) ext = 'webp'
    else if (mime.includes('gif')) ext = 'gif'
    else if (mime.startsWith('image/')) ext = 'png'
    else if (mime.includes('quicktime')) ext = 'mov'
    else if (mime.includes('webm')) ext = 'webm'
    else if (mime.startsWith('video/')) ext = 'mp4'
    else if (mime.includes('wav')) ext = 'wav'
    else if (mime.includes('m4a') || mime === 'audio/mp4') ext = 'm4a'
    else if (mime.includes('aac')) ext = 'aac'
    else if (mime.includes('ogg')) ext = 'ogg'
    else if (mime.includes('flac')) ext = 'flac'
    else if (mime.startsWith('audio/')) ext = 'mp3'
    return {
      blob: new Blob([bytes], { type: mime }),
      filename: `${fallbackPrefix}.${ext}`,
    }
  }

  private async tryBuildVideoMultipartFormData(opts: {
    model: string
    prompt: string
    seconds: number
    effectiveRes: string
    aspectRatio: string
    taskMode: string
    refImages: string[]
    refVideos: string[]
    refAudios: string[]
    lastFrame: string
    grokRefMode?: string
    style?: number
    seed?: number | null
  }): Promise<FormData | null> {
    const allRefs = [...opts.refImages, ...opts.refVideos, ...opts.refAudios, ...(opts.lastFrame ? [opts.lastFrame] : [])]
    const hasBinaryMedia = allRefs.some((v) => {
      const s = String(v || '').trim().toLowerCase()
      return s.startsWith('data:') || s.startsWith('blob-ref:')
    })
    if (!hasBinaryMedia) return null

    const lowerModel = String(opts.model || '').toLowerCase()
    const isSeedance = lowerModel.startsWith('seedance')
    const isGrok = lowerModel === 'grok-imagine-video-1.5'
    const effTaskMode = (isSeedance && ['generate', 'edit', 'extend'].includes(opts.taskMode)) ? opts.taskMode : 'generate'
    const spec = videoModelSpec(opts.model)
    const safeLastFrame = spec.supports_last_frame ? String(opts.lastFrame || '').trim() : ''
    const grokRefMode = String(opts.grokRefMode || 'auto').toLowerCase()
    const grokSingleFirst = isGrok && opts.refImages.length === 1 && !safeLastFrame && grokRefMode !== 'reference'

    const form = new FormData()
    form.append('model', opts.model)
    const cleanPrompt = String(opts.prompt || '').trim()
    if (cleanPrompt) form.append('prompt', cleanPrompt)
    form.append('seconds', String(opts.seconds))
    form.append('resolution', opts.effectiveRes)
    form.append('aspect_ratio', opts.aspectRatio)

    if (isSeedance && (effTaskMode === 'edit' || effTaskMode === 'extend')) {
      form.append('task_mode', effTaskMode)
    }

    const appendMediaItem = async (field: string, val: string, prefix: string): Promise<boolean> => {
      const parsed = this.parseDataUrlBlob(val, prefix)
      if (parsed) {
        form.append(field, parsed.blob, parsed.filename)
        return true
      }
      if (/^https?:\/\//i.test(val)) {
        try {
          const ctrl = new AbortController()
          const timer = window.setTimeout(() => ctrl.abort(), 12000)
          const res = await fetch(val, { signal: ctrl.signal, credentials: 'omit' }).finally(() => window.clearTimeout(timer))
          if (res.ok) {
            const b = await res.blob()
            if (b.size > 0) {
              const ext = (b.type.split('/')[1] || 'bin').split(';')[0].replace(/[^a-z0-9]/gi, '') || 'bin'
              form.append(field, b, `${prefix}.${ext}`)
              return true
            }
          }
        } catch {}
        if (lowerModel === 'muse-video') return false
        form.append(field, val)
        return true
      }
      return false
    }

    if (lowerModel === 'muse-video') {
      for (let i = 0; i < opts.refImages.length; i += 1) {
        if (!(await appendMediaItem('input_reference', opts.refImages[i], `ref-image-${i + 1}`))) return null
      }
      return form
    }

    if (isGrok) {
      if (safeLastFrame) {
        if (!(await appendMediaItem('last_frame', safeLastFrame, 'last-frame'))) return null
        if (opts.refImages.length >= 1) {
          if (!(await appendMediaItem('input_reference', opts.refImages[0], 'first-frame'))) return null
        }
        for (let i = 1; i < opts.refImages.length; i += 1) {
          if (!(await appendMediaItem('reference_images', opts.refImages[i], `ref-image-${i}`))) return null
        }
      } else if (grokSingleFirst) {
        if (!(await appendMediaItem('input_reference', opts.refImages[0], 'first-frame'))) return null
      } else {
        for (let i = 0; i < opts.refImages.length; i += 1) {
          if (!(await appendMediaItem('reference_images', opts.refImages[i], `ref-image-${i + 1}`))) return null
        }
      }
      return form
    }

    if (isSeedance && (effTaskMode === 'edit' || effTaskMode === 'extend')) {
      if (!(await appendMediaItem('reference_videos', opts.refVideos[0], 'source-video'))) return null
      return form
    }

    if (isSeedance && safeLastFrame) {
      if (!(await appendMediaItem('last_frame', safeLastFrame, 'last-frame'))) return null
      if (opts.refImages.length === 1) {
        if (!(await appendMediaItem('first_frame', opts.refImages[0], 'first-frame'))) return null
      }
      return form
    }

    for (let i = 0; i < opts.refImages.length; i += 1) {
      if (!(await appendMediaItem('reference_images', opts.refImages[i], `ref-image-${i + 1}`))) return null
    }
    for (let i = 0; i < opts.refVideos.length; i += 1) {
      if (!(await appendMediaItem('reference_videos', opts.refVideos[i], `ref-video-${i + 1}`))) return null
    }
    for (let i = 0; i < opts.refAudios.length; i += 1) {
      if (!(await appendMediaItem('reference_audios', opts.refAudios[i], `ref-audio-${i + 1}`))) return null
    }
    return form
  }

  private async createVideoJob(payload: Record<string, any>, model: string) {
    if (isH3VideoModel(model)) model = 'MiniMax-H3'
    const isSdj = isJsonVideoModel(model)
    const isH3 = isH3VideoModel(model)
    if ((model === 'happywan' || isSdj || isH3) && payload.resume_job_id) {
      const id = String(payload.resume_job_id)
      const job = await this.db.get('jobs', id) as Record<string, any> | undefined
      if (!job || String(job.model || '').toLocaleLowerCase() !== model.toLocaleLowerCase() || !job.remote_task_id || job.status !== 'failed' || job.remote_status === 'failed') throw new Error('该视频任务无法继续查询')
      const { connection, apiKey } = await this.resolveConnection(job.connection_id)
      if (connection.id !== job.connection_id) throw new Error('原连接已不可用')
      if (this.activeJobs.has(id)) throw new Error('任务正在查询中')
      this.activeJobs.add(id)
      job.error = ''
      job.completed_at = ''
      job.status = 'queued'
      job.result.failures = []
      job.result.failed = 0
      try {
        await this.db.put('jobs', job)
        void this.runVideoJob(id, connection, apiKey, {}).finally(() => this.activeJobs.delete(id))
      } catch (error) {
        this.activeJobs.delete(id)
        throw error
      }
      return job
    }
    const spec = videoModelSpec(model)
    const prompt = String(payload.prompt || '').trim()
    let lastFrame = String(payload.last_frame || '').trim()
    const internalBlobRefs: string[] = []
    if (!lastFrame && payload.last_frame_asset_id) {
      const lfAsset = await this.db.get('images', String(payload.last_frame_asset_id)) as StoredImage | undefined
      if (lfAsset?.blob) {
        lastFrame = registerEphemeralMediaBlob(lfAsset.blob, lfAsset.name || 'last-frame.png')
        internalBlobRefs.push(lastFrame)
      } else if (lfAsset?.remote_url) {
        lastFrame = lfAsset.remote_url
      }
    }
    const refs: string[] = []
    if (Array.isArray(payload.ordered_reference_images) && payload.ordered_reference_images.length) {
      for (const entry of payload.ordered_reference_images) {
        if (!plainRecord(entry)) continue
        const kindTag = String(entry.kind || '').toLowerCase()
        const rawVal = String(entry.value || '').trim()
        if (!rawVal) continue
        if (kindTag === 'asset') {
          const asset = await this.db.get('images', rawVal) as StoredImage | undefined
          if (!asset || asset.media_type === 'video') continue
          if (asset.blob) {
            const refToken = registerEphemeralMediaBlob(asset.blob, asset.name || 'ref-image.png')
            internalBlobRefs.push(refToken)
            refs.push(refToken)
          } else if (asset.remote_url) {
            refs.push(asset.remote_url)
          }
        } else {
          refs.push(rawVal)
        }
      }
    } else {
      if (Array.isArray(payload.reference_images)) {
        refs.push(...payload.reference_images.map(String).filter(Boolean))
      }
      if (Array.isArray(payload.reference_asset_ids)) {
        for (const id of payload.reference_asset_ids) {
          const asset = await this.db.get('images', String(id)) as StoredImage | undefined
          if (!asset) continue
          if (asset.media_type === 'video') continue
          if (asset.blob) {
            const refToken = registerEphemeralMediaBlob(asset.blob, asset.name || 'ref-image.png')
            internalBlobRefs.push(refToken)
            refs.push(refToken)
          } else if (asset.remote_url) {
            refs.push(asset.remote_url)
          }
        }
      }
    }

    const refVideos: string[] = []
    if (Array.isArray(payload.ordered_reference_videos) && payload.ordered_reference_videos.length) {
      for (const entry of payload.ordered_reference_videos) {
        if (!plainRecord(entry)) continue
        const kindTag = String(entry.kind || '').toLowerCase()
        const rawVal = String(entry.value || '').trim()
        if (!rawVal) continue
        if (kindTag === 'asset') {
          const asset = await this.db.get('images', rawVal) as StoredImage | undefined
          if (!asset || asset.media_type !== 'video') continue
          if (model === 'happywan' && asset.remote_url) refVideos.push(asset.remote_url)
          else if (asset.blob) {
            const vidToken = registerEphemeralMediaBlob(asset.blob, asset.name || 'ref-video.mp4')
            internalBlobRefs.push(vidToken)
            refVideos.push(vidToken)
          } else if (asset.remote_url) {
            refVideos.push(asset.remote_url)
          }
        } else {
          refVideos.push(rawVal)
        }
      }
    } else {
      if (Array.isArray(payload.reference_videos)) {
        refVideos.push(...payload.reference_videos.map(String).filter(Boolean))
      }
      if (Array.isArray(payload.reference_video_asset_ids)) {
        for (const id of payload.reference_video_asset_ids) {
          const asset = await this.db.get('images', String(id)) as StoredImage | undefined
          if (!asset || asset.media_type !== 'video') continue
          if (model === 'happywan' && asset.remote_url) refVideos.push(asset.remote_url)
          else if (asset.blob) {
            const vidToken = registerEphemeralMediaBlob(asset.blob, asset.name || 'ref-video.mp4')
            internalBlobRefs.push(vidToken)
            refVideos.push(vidToken)
          } else if (asset.remote_url) {
            refVideos.push(asset.remote_url)
          }
        }
      }
    }
    const refAudios: string[] = Array.isArray(payload.reference_audios) ? payload.reference_audios.map(String).filter(Boolean) : []
    const grokRefMode = String(payload.grok_ref_mode || 'auto').toLowerCase()
    const seconds = Math.max(spec.min_seconds || 1, Math.min(spec.max_seconds || 30, Number(payload.seconds || spec.default_seconds || 5)))
    const rawRes = String(payload.resolution || spec.resolutions?.[0] || '720p').toLowerCase()
    const allowedRes = (spec.resolutions || ['720p']).map((r) => r.toLowerCase())
    const normalizedRes = allowedRes.includes(rawRes)
      ? rawRes
      : (rawRes === '720p' && allowedRes.includes('768p')
          ? '768p'
          : (allowedRes.includes('720p') ? '720p' : allowedRes[0]))
    const allowedRatios = spec.ratios || ['16:9']
    const rawRatio = String(payload.aspect_ratio || allowedRatios[0] || '16:9')
    const aspectRatio = allowedRatios.includes(rawRatio) ? rawRatio : allowedRatios[0]
    const taskMode = String(payload.task_mode || 'generate')
    const h3Style = Number(payload.style || 0)
    const rawSeed = payload.seed
    const parsedSeed = (rawSeed !== undefined && rawSeed !== null && String(rawSeed).trim() !== '')
      ? Number(rawSeed)
      : null
    const seedVal = (parsedSeed !== null && Number.isInteger(parsedSeed) && parsedSeed >= 0 && parsedSeed <= 2147483647)
      ? parsedSeed
      : null

    let built: { body: Record<string, any>; effectiveRes: string; effectiveMode: string }
    let connection: StoredConnection
    let apiKey: string
    const relayUploads: Array<{ field: string; blob: Blob; filename: string }> = []
    const relayBlobTokens: string[] = [...internalBlobRefs]
    let relayPayload: Record<string, any> | undefined
    let cleanMedia: Record<string, any> = {}
    try {
      const stageManagedField = async (
        rawVal: string,
        category: 'image' | 'video' | 'audio',
        allowDataImage: boolean,
      ): Promise<{ probe: string; relay: string; clean: string }> => {
        const text = String(rawVal || '').trim()
        if (!text) return { probe: '', relay: '', clean: '' }
        if (text.startsWith('blob-ref:')) {
          relayBlobTokens.push(text)
          const hit = ephemeralMediaStore.get(text)
          if (!hit) throw new Error('参考文件已失效，请重新选择上传')
          if (allowDataImage) {
            if (hit.blob.size > 30_000_000) throw new Error('参考图文件超过 30 MB')
            const dataUrl = await this.blobToDataUrl(hit.blob)
            return { probe: dataUrl, relay: dataUrl, clean: dataUrl }
          }
          const field = `file_${relayUploads.length}`
          relayUploads.push({ field, blob: hit.blob, filename: hit.filename })
          const ext = category === 'image' ? '.png' : category === 'video' ? '.mp4' : '.mp3'
          return {
            probe: `https://placeholder.example/vref-${relayUploads.length}${ext}`,
            relay: `__upload__:${field}`,
            clean: '',
          }
        }
        return { probe: text, relay: text, clean: text }
      }

      const stageManagedList = async (
        items: string[],
        category: 'image' | 'video' | 'audio',
        allowDataImage: boolean,
      ) => {
        const probe: string[] = []
        const relay: string[] = []
        const clean: string[] = []
        for (const item of items) {
          const res = await stageManagedField(item, category, allowDataImage)
          if (res.probe) probe.push(res.probe)
          if (res.relay) relay.push(res.relay)
          if (res.clean) clean.push(res.clean)
        }
        return { probe, relay, clean }
      }

      // Validate request payload upfront before creating job record
      if (model === 'happywan' || isSdj || isH3) {
        const allowImgData = model === 'happywan'
        const ff = await stageManagedField(String(payload.first_frame || ''), 'image', allowImgData)
        const lf = await stageManagedField(lastFrame, 'image', allowImgData)
        const imgs = await stageManagedList(refs, 'image', allowImgData)
        const vids = await stageManagedList(refVideos, 'video', false)
        const auds = await stageManagedList(refAudios, 'audio', false)
        cleanMedia = {
          first_frame: ff.clean,
          last_frame: lf.clean,
          reference_images: imgs.clean,
          reference_videos: vids.clean,
          reference_audios: auds.clean,
        }
        if (model === 'happywan') {
          const body = happywanBody({
            ...payload,
            prompt,
            reference_images: imgs.probe,
            reference_videos: vids.probe,
            reference_audios: auds.probe,
            first_frame: ff.probe,
            last_frame: lf.probe,
          })
          built = { body, effectiveMode: taskMode, effectiveRes: body.resolution }
          if (relayUploads.length) {
            relayPayload = {
              ...payload,
              model: 'happywan',
              prompt,
              reference_images: imgs.relay,
              reference_videos: vids.relay,
              reference_audios: auds.relay,
              first_frame: ff.relay,
              last_frame: lf.relay,
            }
          }
        } else if (isSdj) {
          const isUpgrade = Boolean(String(payload.draft_task_id || '').trim())
          const sdjInput = isUpgrade
            ? {
                model,
                draft_task_id: String(payload.draft_task_id).trim(),
                resolution: payload.resolution || '1080p',
              }
            : {
                ...payload,
                model,
                prompt,
                reference_images: imgs.probe,
                reference_videos: vids.probe,
                reference_audios: auds.probe,
                first_frame: ff.probe,
                last_frame: lf.probe,
              }
          const body = sdjVideoBody(model, sdjInput)
          built = {
            body,
            effectiveMode: body.draft_task_id ? 'draft-upgrade' : taskMode,
            effectiveRes: body.resolution,
          }
          if (!isUpgrade && relayUploads.length) {
            relayPayload = {
              ...payload,
              model,
              prompt,
              reference_images: imgs.relay,
              reference_videos: vids.relay,
              reference_audios: auds.relay,
              first_frame: ff.relay,
              last_frame: lf.relay,
            }
          }
        } else {
          const body = h3VideoBody({
            ...payload,
            model: 'MiniMax-H3',
            prompt,
            duration: payload.duration ?? payload.seconds,
            resolution: payload.resolution,
            ratio: payload.ratio || payload.aspect_ratio,
            first_frame: ff.probe,
            last_frame: lf.probe,
            reference_images: imgs.probe,
            reference_videos: vids.probe,
            reference_audios: auds.probe,
          })
          const effMode = (ff.probe || lf.probe)
            ? 'image-to-video'
            : ((imgs.probe.length || vids.probe.length || auds.probe.length) ? 'reference-to-video' : 'text-to-video')
          built = {
            body,
            effectiveMode: effMode,
            effectiveRes: String(body.resolution),
          }
          if (relayUploads.length) {
            relayPayload = {
              ...payload,
              model: 'MiniMax-H3',
              prompt,
              duration: payload.duration ?? payload.seconds,
              resolution: payload.resolution,
              ratio: payload.ratio || payload.aspect_ratio,
              first_frame: ff.relay,
              last_frame: lf.relay,
              reference_images: imgs.relay,
              reference_videos: vids.relay,
              reference_audios: auds.relay,
            }
          }
        }
      } else built = this.buildVideoSubmitBody({
        model,
        prompt,
        seconds,
        resolution: normalizedRes,
        aspectRatio,
        taskMode,
        refImages: refs,
        refVideos,
        refAudios,
        lastFrame,
        grokRefMode,
        style: h3Style,
        seed: seedVal,
      })
      const resolved = await this.resolveConnection(payload.connection_id, model)
      connection = resolved.connection
      apiKey = resolved.apiKey
      if (connection.is_preset) {
        await this.assertPresetConcurrencyAllowed()
      }
    } catch (err) {
      releaseEphemeralMediaRefs([...relayBlobTokens, ...refs, String(payload.first_frame || ''), lastFrame])
      throw err
    }
    const projectId = String(payload.project_id || await this.activeProjectId() || 'default')
    const createdAt = nowIso()
    const job: Record<string, any> = {
      id: randomId().slice(0, 16),
      media_type: 'video',
      project_id: projectId,
      name: deriveSmartJobTitle(prompt || (isSdj && built.body.draft_task_id ? `样片升级 ${built.body.draft_task_id}` : ''), payload.filename, 'video'),
      status: 'queued',
      created_at: createdAt,
      updated_at: createdAt,
      completed_at: '',
      prompt,
      model,
      connection_id: connection.id,
      connection_name: connection.name,
      is_preset: Boolean(connection.is_preset),
      protocol: 'openai-video',
      mode: built.effectiveMode,
      task_mode: (model === 'happywan' || model.toLowerCase().startsWith('seedance') || isSdj) ? taskMode : 'generate',
      aspect_ratio: isSdj ? (built.body.ratio || built.body.aspect_ratio || '') : ((model === 'happywan' || isH3) ? (built.body.ratio || aspectRatio) : aspectRatio),
      resolution: built.effectiveRes,
      seconds: isH3 ? Number(built.body.duration) : ((isSdj && built.body.frames) ? Math.max(1, Math.round(built.body.frames / 24)) : seconds),
      ...(!isH3 && h3Style >= 1 && h3Style <= 4 ? { style: h3Style } : {}),
      ...(!isH3 && seedVal !== null ? { seed: seedVal } : {}),
      ...(model === 'happywan' ? {
        first_frame: cleanMedia.first_frame, last_frame: cleanMedia.last_frame, reference_images: cleanMedia.reference_images,
        reference_videos: cleanMedia.reference_videos, reference_audios: cleanMedia.reference_audios,
        seed: built.body.seed, generate_audio: built.body.generate_audio, watermark: built.body.watermark,
      } : {}),
      ...(isSdj ? {
        first_frame: cleanMedia.first_frame, last_frame: cleanMedia.last_frame, reference_images: cleanMedia.reference_images,
        reference_videos: cleanMedia.reference_videos, reference_audios: cleanMedia.reference_audios,
        seed: built.body.seed, generate_audio: built.body.generate_audio, return_last_frame: built.body.return_last_frame,
        watermark: built.body.watermark, camera_fixed: built.body.camera_fixed, prompt_extend: built.body.prompt_extend,
        negative_prompt: built.body.negative_prompt, frames: built.body.frames, fps: built.body.fps,
        service_tier: built.body.service_tier, execution_expires_after: built.body.execution_expires_after,
        priority: built.body.priority, output_format: built.body.output_format,
        draft: built.body.draft, draft_task_id: built.body.draft_task_id,
      } : {}),
      ...(isH3 ? {
        first_frame: cleanMedia.first_frame,
        last_frame: cleanMedia.last_frame,
        reference_images: cleanMedia.reference_images,
        reference_videos: cleanMedia.reference_videos,
        reference_audios: cleanMedia.reference_audios,
        use_context_ir: Boolean(built.body.use_context_ir),
        skill_id: String(built.body.skill_id || ''),
        mute_audio: Boolean(built.body.mute_audio),
        aigc_watermark: Boolean(built.body.aigc_watermark),
      } : {}),
      count: 1,
      concurrency: 1,
      progress: [],
      result: { media_type: 'video', model, requested: 1, succeeded: 0, failed: 0, videos: [], images: [], failures: [] },
      error: '',
    }
    await this.db.put('jobs', job)
    this.activeJobs.add(job.id)
    const multipartCandidate = {
      model,
      prompt,
      seconds,
      effectiveRes: built.effectiveRes,
      aspectRatio,
      taskMode,
      refImages: refs,
      refVideos,
      refAudios,
      lastFrame,
      grokRefMode,
      style: h3Style,
      seed: seedVal,
    }
    const relayOpts = relayPayload && relayUploads.length
      ? { payload: relayPayload, uploads: relayUploads, blobTokens: relayBlobTokens }
      : undefined
    if (!relayOpts && (model === 'happywan' || isSdj || isH3)) {
      releaseEphemeralMediaRefs([...relayBlobTokens, ...refs, String(payload.first_frame || ''), lastFrame])
    }
    void this.runVideoJob(
      job.id,
      connection,
      apiKey,
      built.body,
      (model === 'happywan' || isSdj || isH3) ? undefined : multipartCandidate,
      relayOpts,
    ).finally(() => this.activeJobs.delete(job.id))
    return job
  }

  private async runVideoJob(
    jobId: string,
    connection: StoredConnection,
    apiKey: string,
    submitBody: Record<string, any>,
    multipartOpts?: {
      model: string
      prompt: string
      seconds: number
      effectiveRes: string
      aspectRatio: string
      taskMode: string
      refImages: string[]
      refVideos: string[]
      refAudios: string[]
      lastFrame: string
      grokRefMode?: string
      style?: number
      seed?: number | null
    },
    relayOpts?: {
      payload: Record<string, any>
      uploads: Array<{ field: string; blob: Blob; filename: string }>
      blobTokens: string[]
    },
  ) {
    const started = performance.now()
    const job = await this.db.get('jobs', jobId) as Record<string, any>
    job.status = 'running'
    job.started_at = nowIso()
    await this.db.put('jobs', job)
    let taskId = String(job.remote_task_id || '')
    try {
      const happy = job.model === 'happywan'
      const sdj = isJsonVideoModel(job.model)
      const h3 = isH3VideoModel(job.model)
      const managed = happy || sdj || h3
      const signal = managed ? AbortSignal.timeout(30 * 60 * 1000) : undefined
      let state: Record<string, any> = { status: 'queued' }
      if (!managed || !taskId) {
        let submitRes: Response
        try {
          if (relayOpts && relayOpts.uploads.length) {
            const baseUrlObj = typeof window !== 'undefined' ? new URL(connection.base_url, window.location.origin) : null
            const isPresetProxy = Boolean(baseUrlObj && baseUrlObj.origin === window.location.origin && /^\/api\/preset\/\d{1,2}$/.test(baseUrlObj.pathname))
            const relayForm = new FormData()
            relayForm.append('payload', JSON.stringify({
              ...relayOpts.payload,
              ...(isPresetProxy && baseUrlObj ? { upstream_preset: baseUrlObj.pathname } : {}),
            }))
            for (const up of relayOpts.uploads) {
              relayForm.append(up.field, up.blob, up.filename)
            }
            submitRes = await fetch('/api/video-relay/submit', {
              method: 'POST',
              headers: authHeaders(connection.base_url, apiKey),
              body: relayForm,
              credentials: 'same-origin',
              redirect: 'error',
              signal,
            })
            if (submitRes.status === 404 || submitRes.status === 405) {
              throw new Error('当前部署未启用视频本地上传中继，请改用公网链接')
            }
          } else {
            const formBody = multipartOpts ? await this.tryBuildVideoMultipartFormData(multipartOpts) : null
            submitRes = await fetch(apiUrl(connection.base_url, '/v1/videos'), {
              method: 'POST',
              headers: formBody
                ? authHeaders(connection.base_url, apiKey)
                : authHeaders(connection.base_url, apiKey, { 'Content-Type': 'application/json' }),
              body: formBody || JSON.stringify(submitBody),
              redirect: 'error', signal,
              ...(isPresetProxyUrl(connection.base_url) ? { credentials: 'same-origin' as RequestCredentials } : { credentials: 'omit' as RequestCredentials }),
            })
          }
        } finally {
          if (relayOpts?.blobTokens?.length) {
            releaseEphemeralMediaRefs(relayOpts.blobTokens)
          }
          if (multipartOpts) {
            releaseEphemeralMediaRefs([
              ...multipartOpts.refImages,
              ...multipartOpts.refVideos,
              ...multipartOpts.refAudios,
              multipartOpts.lastFrame,
            ])
          }
        }
        if (!submitRes.ok) throw await responseError(submitRes)
        state = await submitRes.json()
        taskId = String(state?.id || state?.task_id || state?.data?.id || '')
        if (!taskId || (managed && !/^[A-Za-z0-9_.:-]+$/.test(taskId))) throw new Error('视频接口未返回任务 ID')
        job.remote_task_id = taskId
        if (managed) job.remote_status = state?.status || 'queued'
        job.progress = [`[submitted] task_id=${taskId}`]
        if (h3) {
          const initWarn = extractH3Warning(state)
          if (initWarn) {
            job.warning = initWarn
            job.progress.push(`[warning] ${initWarn.message}`)
          }
        }
        await this.db.put('jobs', job)
      }
      let pollErrors = 0
      for (let step = 0; step < 220; step += 1) {
        const museSt = String(state?.muse_status || '').trim().toLowerCase()
        if (museSt === 'unknown' || museSt === 'needs_review') {
          throw new Error(`Muse 视频任务状态待确认 (muse_status=${museSt}, task_id=${taskId})，上游仍在核实或审核中，请勿盲目重复提交以免重复扣费`)
        }
        const st = String(state?.status || state?.state || '').toLowerCase()
        const allowedStates = h3 ? ['queued', 'in_progress', 'unknown', 'completed', 'failed'] : ['queued', 'in_progress', 'completed', 'failed']
        if (managed && !allowedStates.includes(st)) throw new Error('未知任务状态：' + st)
        if (['completed', 'succeeded', 'success', 'done', 'finished'].includes(st)) break
        if (['failed', 'error', 'cancelled', 'canceled', 'expired', 'rejected'].includes(st)) {
          if (h3) throw new Error(extractH3Error(state, `视频生成失败 (${st})`))
          throw new Error(String(state?.error?.message || state?.error || state?.fail_reason || `视频生成失败 (${st})`))
        }
        await new Promise((r) => window.setTimeout(r, managed ? 5000 : 4000))
        try {
          const pollRes = await fetch(apiUrl(connection.base_url, `/v1/videos/${encodeURIComponent(taskId)}`), {
            headers: authHeaders(connection.base_url, apiKey, { Accept: 'application/json' }),
            credentials: authCredentials(connection.base_url),
            redirect: 'error', signal,
          })
          if (!pollRes.ok) {
            if (pollRes.status === 429 || pollRes.status >= 500) {
              pollErrors += 1
              if (pollErrors < 10) continue
            }
            throw await responseError(pollRes)
          }
          state = await pollRes.json()
          if (managed && state.id && state.id !== taskId) throw new Error('视频服务返回的任务 ID 不匹配')
          pollErrors = 0
        } catch (pollErr: any) {
          if (pollErr instanceof TypeError || String(pollErr?.message || '').includes('fetch')) {
            pollErrors += 1
            if (pollErrors < 10) continue
          }
          throw pollErr
        }
        const cur = await this.db.get('jobs', jobId) as Record<string, any>
        const pct = typeof state?.progress === 'number' ? ` progress=${state.progress}%` : ''
        const nextProgress = [...(cur.progress || []).slice(-40), `[polling] task_id=${taskId} status=${state?.status || 'running'}${pct}`]
        if (h3) {
          const h3Warn = extractH3Warning(state)
          if (h3Warn) {
            cur.warning = h3Warn
            if (cur.warning?.message && !nextProgress.some((line) => line === `[warning] ${h3Warn.message}`)) {
              nextProgress.push(`[warning] ${h3Warn.message}`)
            }
          }
        }
        cur.progress = nextProgress
        cur.updated_at = nowIso()
        if (managed) {
          cur.remote_status = state.status
          if (state.usage) cur.usage = state.usage
          if (state.error) cur.remote_error = state.error
        }
        await this.db.put('jobs', cur)
      }

      let directUrl = ''
      let dlRes: Response
      if (managed) {
        if (state.status !== 'completed') throw new Error('视频等待超时，可使用原任务 ID 继续查询')
        if (sdj) {
          const download = sdjVideoDownload(cleanBaseUrl(connection.base_url), taskId, state)
          directUrl = download.authenticate ? '' : download.url
          try {
            dlRes = await fetch(download.url, download.authenticate
              ? { headers: authHeaders(connection.base_url, apiKey), credentials: authCredentials(connection.base_url), redirect: 'error', signal }
              : { credentials: 'omit', redirect: 'follow', referrerPolicy: 'no-referrer', signal })
          } catch (dlErr) {
            if (!download.fallbackContentUrl) throw dlErr
            dlRes = await fetch(download.fallbackContentUrl, {
              headers: authHeaders(connection.base_url, apiKey),
              credentials: authCredentials(connection.base_url),
              redirect: 'error',
              signal,
            })
            directUrl = ''
          }
          if (!dlRes.ok && download.fallbackContentUrl) {
            dlRes = await fetch(download.fallbackContentUrl, {
              headers: authHeaders(connection.base_url, apiKey),
              credentials: authCredentials(connection.base_url),
              redirect: 'error',
              signal,
            })
            directUrl = ''
          }
        } else {
          const download = happy
            ? happywanDownload(cleanBaseUrl(connection.base_url), taskId, state.video_url)
            : h3VideoDownload(cleanBaseUrl(connection.base_url), taskId, state)
          directUrl = download.authenticate ? '' : download.url
          dlRes = await fetch(download.url, download.authenticate
            ? { headers: authHeaders(connection.base_url, apiKey), credentials: authCredentials(connection.base_url), redirect: 'error', signal }
            : { credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer', signal })
        }
      } else {
        directUrl = httpUrl(state?.video_url || state?.url || state?.output?.video_url || state?.data?.[0]?.url)
        const contentEndpoint = apiUrl(connection.base_url, `/v1/videos/${encodeURIComponent(taskId)}/content`)
        const presetMode = isPresetProxyUrl(connection.base_url)
        const directNeedsAuth = Boolean(directUrl && !presetMode && new URL(directUrl).origin === DEFAULT_BASE_URL)
        const presetContent = presetMode && directUrl && new URL(directUrl).pathname === `/v1/videos/${encodeURIComponent(taskId)}/content`
        if (presetMode && (!directUrl || presetContent)) {
          dlRes = await fetch(contentEndpoint, { headers: authHeaders(connection.base_url, apiKey), credentials: 'same-origin', redirect: 'error' })
        } else {
          dlRes = await fetch(
            directUrl || contentEndpoint,
            {
              headers: (!directUrl || directNeedsAuth) ? authHeaders(connection.base_url, apiKey) : {},
              credentials: (!directUrl || directNeedsAuth) ? authCredentials(connection.base_url) : 'omit',
              redirect: (!directUrl || directNeedsAuth) ? 'error' : 'follow',
            },
          )
          if (!dlRes.ok && directUrl && directUrl !== contentEndpoint) {
            dlRes = await fetch(contentEndpoint, { headers: authHeaders(connection.base_url, apiKey), credentials: authCredentials(connection.base_url), redirect: 'error' })
          }
        }
      }
      if (!dlRes.ok) throw await responseError(dlRes)
      const blob = await dlRes.blob()
      if (managed && (!blob.size || (!blob.type.startsWith('video/') && !['', 'application/octet-stream'].includes(blob.type)))) throw new Error('未收到有效的视频成片')
      const usage = managed && plainRecord(state.usage) ? state.usage : undefined
      const rawSdjVideoUrl = sdj ? httpUrl(extractSdjVideoUrl(state)) : ''
      const sdjContentPath = `/v1/videos/${encodeURIComponent(taskId)}/content`
      const sdjDirectVideoUrl = rawSdjVideoUrl && !rawSdjVideoUrl.includes(sdjContentPath) ? rawSdjVideoUrl : ''
      const jmVideoUrl = sdj ? httpUrl(state?.jm_video_url || state?.result?.jm_video_url) : ''
      const lastFrameUrl = sdj ? httpUrl(state?.last_frame_url) : ''
      const isDraft = sdj && state?.draft === true
      const upgradeExpiresAt = sdj ? state?.upgrade_expires_at : undefined
      const duration = Math.round((performance.now() - started) / 100) / 10
      const videoId = randomId()
      const name = `${job.name || 'video'}-${jobId.slice(0, 6)}.mp4`
      const stored: StoredImage = {
        id: videoId,
        media_type: 'video',
        project_id: job.project_id || 'default',
        starred: false,
        name,
        bytes: blob.size,
        created_at: nowIso(),
        blob,
        prompt: job.prompt,
        model: job.model,
        protocol: 'openai-video',
        mode: job.mode,
        remote_url: directUrl,
        ...(usage ? { usage } : {}),
        resolution: job.resolution,
        aspect_ratio: job.aspect_ratio,
        seconds: job.seconds,
        connection_id: connection.id,
        connection_name: connection.name,
        duration_seconds: duration,
        job_id: jobId,
      }
      await this.db.put('images', stored)
      const done = await this.db.get('jobs', jobId) as Record<string, any>
      done.status = 'completed'
      const h3Warn = h3 ? (extractH3Warning(state) || done.warning) : null
      if (managed) {
        done.remote_status = 'completed'
        if (usage) done.usage = usage
      }
      if (h3 && h3Warn) {
        done.warning = h3Warn
      }
      if (sdj) {
        if (sdjDirectVideoUrl) done.video_url = sdjDirectVideoUrl
        if (jmVideoUrl) done.jm_video_url = jmVideoUrl
        if (lastFrameUrl) done.last_frame_url = lastFrameUrl
        if (isDraft) done.draft = true
        if (upgradeExpiresAt) done.upgrade_expires_at = upgradeExpiresAt
      }
      done.completed_at = nowIso()
      done.updated_at = done.completed_at
      done.result = {
        media_type: 'video',
        model: job.model,
        requested: 1,
        succeeded: 1,
        failed: 0,
        duration_seconds: duration,
        ...(usage ? { usage } : {}),
        ...(h3 && h3Warn ? { warning: h3Warn } : {}),
        ...(sdjDirectVideoUrl ? { video_url: sdjDirectVideoUrl } : {}),
        ...(jmVideoUrl ? { jm_video_url: jmVideoUrl } : {}),
        ...(lastFrameUrl ? { last_frame_url: lastFrameUrl } : {}),
        ...(isDraft ? { draft: true } : {}),
        ...(upgradeExpiresAt ? { upgrade_expires_at: upgradeExpiresAt } : {}),
        videos: [{
          ...(usage ? { usage } : {}),
          ...(sdjDirectVideoUrl ? { video_url: sdjDirectVideoUrl } : {}),
          ...(jmVideoUrl ? { jm_video_url: jmVideoUrl } : {}),
          ...(lastFrameUrl ? { last_frame_url: lastFrameUrl } : {}),
          ...(isDraft ? { draft: true } : {}),
          ...(upgradeExpiresAt ? { upgrade_expires_at: upgradeExpiresAt } : {}),
          index: 1, id: videoId, bytes: blob.size, seconds: job.seconds, resolution: job.resolution, duration_seconds: duration, remote_url: directUrl,
        }],
        images: [],
        failures: [],
      }
      await this.putJobRespectingCancel(jobId, done)
    } catch (error: any) {
      const failedJob = await this.db.get('jobs', jobId) as Record<string, any>
      failedJob.status = 'failed'
      failedJob.completed_at = nowIso()
      failedJob.updated_at = failedJob.completed_at
      failedJob.error = String(error?.message || error).slice(0, 800)
      failedJob.result = { ...failedJob.result, failed: 1, failures: [{ error: failedJob.error }] }
      await this.putJobRespectingCancel(jobId, failedJob)
    } finally {
      if (relayOpts && taskId) {
        void fetch('/api/video-relay/revoke', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ task_id: taskId }),
          credentials: 'same-origin',
          keepalive: true,
        }).catch(() => {})
      }
    }
  }

  private async runJob(
    jobId: string, body: ReturnType<typeof imageJobBody>, baseUrl: string, apiKey: string, filename: string,
    previousResult: Record<string, any>, previousBatches: Array<Record<string, any>>, batch: Record<string, any>,
  ) {
    const started = performance.now()
    const job = await this.db.get('jobs', jobId) as Record<string, any>
    const images: Array<Record<string, any>> = []
    const failures: Array<Record<string, any>> = []
    const persist = async (status: string) => {
      job.status = status
      job.updated_at = nowIso()
      if (status !== 'running') job.completed_at = job.updated_at
      job.result = mergeGenerationBatch(previousResult, previousBatches,
        { ...batch, remote_task_id: job.remote_task_id, completed_at: job.completed_at },
        this.batchResult(job, images, failures, started), status)
      await this.putJobRespectingCancel(jobId, job)
    }
    const base = cleanBaseUrl(baseUrl)
    const authenticated: RequestInit = { headers: authHeaders(base, apiKey), credentials: authCredentials(base), redirect: 'error' }
    // Bound the whole transaction, including a stalled HTTP transfer.
    const signal = AbortSignal.timeout(20 * 60 * 1000)
    try {
      job.started_at = nowIso()
      await persist('running')
      const { taskId, items: outputs } = await requestImageOutputs(body, base, authenticated, signal, async (id) => {
        job.remote_task_id = id
        await persist('running')
      }, responseError)
      for (const [i, ref] of outputs.entries()) {
        const index = i + 1
        try {
          const { blob, remoteUrl } = await loadImageOutput(ref, batch.protocol === 'seedream', base, taskId, i, authenticated, signal)
          const ext = ({ 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/png': 'png', 'image/avif': 'avif', 'image/gif': 'gif', 'image/svg+xml': 'svg' } as Record<string, string>)[blob.type] || 'img'
          const stem = filename.replace(/[\\/:*?"<>|]+/g, '-').trim().slice(0, 60) || 'generated'
          const suffix = outputs.length > 1 ? '-' + String(index).padStart(3, '0') : ''
          const name = stem + '-' + batch.id.slice(0, 8) + suffix + '.' + ext
          const { width, height } = await imageDimensions(blob)
          const stored: StoredImage = {
            id: randomId(), media_type: 'image', project_id: job.project_id, name, blob, bytes: blob.size,
            created_at: nowIso(), job_id: jobId, batch_id: batch.id, prompt: job.prompt,
            model: body.model, protocol: batch.protocol, mode: batch.mode, size: ref.size || body.resolution,
            width, height, connection_id: batch.connection_id, connection_name: batch.connection_name,
            submitted_image_size: body.resolution,
            reference_images: Array.isArray(batch.reference_images) ? batch.reference_images : [],
            reference_ids: Array.isArray(batch.reference_ids) ? batch.reference_ids : [],
            ...(ref.layer ? { layer: ref.layer } : {}), ...(remoteUrl ? { remote_url: remoteUrl } : {}),
          }
          await this.db.put('images', stored)
          const { blob: _blob, ...details } = stored
          images.push({ ...details, index, status: 'success', output: name, attempts: 1 })
        } catch (error: any) {
          failures.push({ index, status: 'failed', error: String(error?.message || error), attempts: 1 })
        }
        await persist('running')
      }
    } catch (error: any) {
      failures.push({ status: 'failed', error: String(error?.message || error), attempts: 1 })
    }
    if (failures.length) job.error = (job.remote_task_id ? '任务 ' + job.remote_task_id + '：' : '')
      + failures.map((failure) => failure.error).join('；').slice(0, 1000)
    await persist(failures.length ? 'failed' : 'completed')
  }

  private batchResult(job: Record<string, any>, images: Array<Record<string, any>>, failures: Array<Record<string, any>>, started: number) {
    return {
      media_type: 'image',
      protocol: job.protocol || imageModelProtocol(job.model) || '',
      mode: job.mode,
      model: job.model,
      requested: job.count,
      concurrency: job.concurrency,
      succeeded: images.length,
      failed: failures.length,
      duration_seconds: Math.round((performance.now() - started) / 100) / 10,
      images: [...images].sort((left, right) => left.index - right.index),
      failures: [...failures].sort((left, right) => left.index - right.index),
    }
  }

  private browserSetupPrompts(): Record<string, string> {
    const guardrails = (
      '【安全与权限边界（请严格遵守）】\n'
      + '- 先向我列出将要创建的目录、软链路径与启动命令，经我确认后再执行，不要静默安装全局组件；\n'
      + '- 全程仅在当前个人用户目录操作，严禁使用 sudo 或管理员提权，不修改无关项目或系统全局配置；\n'
      + '- 仅监听本机回环地址 127.0.0.1:8765 供本机浏览器自用，严禁绑定 0.0.0.0 或配置公网反向代理、内网穿透（若当前为远程服务器，请停止 Python 部署并改用无宿主机命令权限的 Docker 镜像版）。\n\n'
    )
    const buildFor = (targetNote: string, linkCmd: string) => (
      `请帮我在当前个人电脑上部署「小安工作台」本地桌面联动版（${targetNote}）：\n\n`
      + guardrails
      + '【执行步骤】\n'
      + '1. 找到已解压的小安工作台定制版，在包含 skills 与 docker-compose.yml 的项目根目录执行后续步骤。\n'
      + `2. ${linkCmd}\n`
      + '3. 启动本地回环桥接服务：`python3 skills/xiaoan-image/scripts/prompt_studio.py --host 127.0.0.1 --port 8765`，确认 `http://127.0.0.1:8765/api/health` 正常后告知我本机访问地址。'
    )
    return {
      all: buildFor(
        '按需联动本机 Codex / Claude Code / Antigravity',
        '检查本机已安装的智能体目录，仅对已存在的目录建立软链接（`~/.codex/skills/xiaoan-image`、`~/.claude/skills/xiaoan-image`、`~/.gemini/antigravity/skills/xiaoan-image` -> `./skills/xiaoan-image`）。',
      ),
      agy: buildFor(
        '联动本机 Antigravity',
        '将 `./skills/xiaoan-image` 软链接到 `~/.gemini/antigravity/skills/xiaoan-image`（若缺少 `agy` 命令请先提示我确认是否安装官方桥接器）。',
      ),
      codex: buildFor(
        '联动本机 Codex',
        '将 `./skills/xiaoan-image` 软链接到 `~/.codex/skills/xiaoan-image`（若缺少 `codex` CLI 请先提示我确认后再安装）。',
      ),
      claude: buildFor(
        '联动本机 Claude Code',
        '将 `./skills/xiaoan-image` 软链接到 `~/.claude/skills/xiaoan-image`（若缺少 `claude` CLI 请先提示我确认后再安装）。',
      ),
    }
  }

  private browserAgentRuntimes() {
    const prompts = this.browserSetupPrompts()
    const cloudNote = '云端网页版运行在浏览器沙盒中（零本机终端权限）；如需联动本机 CLI 智能体，仅建议在你自己的个人电脑上按最小权限启动 127.0.0.1 本地回环版，切勿暴露到公网。'
    return [
      {
        id: 'api',
        name: '小安 Agent',
        badge: '云端内置',
        available: true,
        description: '直连对话模型，支持深度思考、网页读取、词库检索与生图/视频工具调度',
        ai_setup_prompt: prompts.all,
      },
      {
        id: 'agy',
        name: 'Antigravity',
        badge: '本地版专属',
        available: false,
        description: '在个人电脑启动本地版后可直连本机 Antigravity CLI',
        desktop_note: cloudNote,
        ai_setup_prompt: prompts.agy,
      },
      {
        id: 'codex',
        name: 'Codex',
        badge: '本地版专属',
        available: false,
        description: '在个人电脑启动本地版后可直连本机 Codex CLI 与 CC Switch',
        desktop_note: cloudNote,
        ai_setup_prompt: prompts.codex,
      },
      {
        id: 'claude',
        name: 'Claude Code',
        badge: '本地版专属',
        available: false,
        description: '在个人电脑启动本地版后可直连本机 Claude Code / Claude Desktop',
        desktop_note: cloudNote,
        ai_setup_prompt: prompts.claude,
      },
    ]
  }

  private async agentSessions() {
    const sessions = await this.db.getAll('agent_sessions') as Array<Record<string, any>>
    sessions.sort((a, b) => String(b.updated_at || b.created_at).localeCompare(String(a.updated_at || a.created_at)))
    return {
      sessions: sessions.map((s) => ({
        id: s.id,
        title: s.title || '新对话',
        engine: 'api',
        model: s.model || '',
        status: s.status || 'idle',
        created_at: s.created_at || '',
        updated_at: s.updated_at || '',
        message_count: (s.messages || []).length,
      })),
      runtimes: this.browserAgentRuntimes(),
      setup_prompts: this.browserSetupPrompts(),
    }
  }

  private async getAgentSession(sessionId: string) {
    const session = await this.db.get('agent_sessions', sessionId)
    if (!session) throw new Error('对话不存在')
    return session
  }

  private resolveBrowserImageJobArgs(rawArgs: Record<string, any>, preferredImg: string, preferredConn = '') {
    const model = String(rawArgs.model || preferredImg || DEFAULT_MODEL)
    const body = imageJobBody(model, rawArgs)
    return {
      media_type: 'image', model, prompt: body.prompt || '', size: body.resolution, count: body.n,
      connection_id: rawArgs.connection_id || (model === preferredImg ? preferredConn : ''),
      reference_images: body.reference_images, provider_options: body.provider_options,
    }
  }

  private async approveAgentSession(sessionId: string, payload: Record<string, any>) {
    const callId = String(payload.call_id || '')
    const hit = callId ? this.pendingApprovals.get(callId) : [...this.pendingApprovals.values()].find((v) => v.sessionId === sessionId)
    if (hit) {
      const preSession = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
      if (preSession) {
        preSession.status = 'running'
        preSession.updated_at = nowIso()
        await this.db.put('agent_sessions', preSession)
      }
      hit.resolve(payload)
      await new Promise((r) => window.setTimeout(r, 30))
      const latest = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
      if (!latest) throw new Error('对话不存在')
      return latest
    }

    // Offline fallback when pending approval promise is no longer in memory
    const session = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
    if (!session) throw new Error('对话不存在')
    const decision = String(payload.decision || 'approve').toLowerCase()
    const overrides = plainRecord(payload.arguments) ? payload.arguments : {}
    let handled = false
    for (const m of [...(session.messages || [])].reverse()) {
      if (m?.role !== 'assistant' || !Array.isArray(m.tool_calls)) continue
      for (const tc of m.tool_calls) {
        if (tc?.status === 'awaiting_approval' && (!callId || tc.id === callId)) {
          const mergedArgs = { ...(tc.arguments || {}), ...overrides }
          tc.arguments = mergedArgs
          if (decision === 'reject') {
            tc.status = 'rejected'
            tc.output = { rejected: true, note: '已取消本次工具调用' }
            m.content = m.content || '已取消本次工具调用，如需调整模型或方案请随时告诉我。'
          } else {
            try {
              const jobsArr = Array.isArray(m.jobs) ? [...m.jobs] : []
              if (tc.name === 'generate_video') {
                const job = await this.createJob({
                  media_type: 'video',
                  ...(mergedArgs.connection_id ? { connection_id: mergedArgs.connection_id } : {}),
                  model: mergedArgs.model || 'seedance2.5',
                  prompt: mergedArgs.prompt,
                  seconds: Number(mergedArgs.seconds ?? 5),
                  resolution: mergedArgs.resolution || '720p',
                  aspect_ratio: mergedArgs.aspect_ratio,
                  ...(mergedArgs.task_mode ? { task_mode: mergedArgs.task_mode } : {}),
                  ...(Array.isArray(mergedArgs.reference_asset_ids) ? { reference_asset_ids: mergedArgs.reference_asset_ids } : {}),
                  ...(Array.isArray(mergedArgs.reference_images) ? { reference_images: mergedArgs.reference_images } : {}),
                  ...(Array.isArray(mergedArgs.reference_video_asset_ids) ? { reference_video_asset_ids: mergedArgs.reference_video_asset_ids } : {}),
                  ...(Array.isArray(mergedArgs.reference_videos) ? { reference_videos: mergedArgs.reference_videos } : {}),
                  ...(Array.isArray(mergedArgs.reference_audios) ? { reference_audios: mergedArgs.reference_audios } : {}),
                  first_frame: mergedArgs.first_frame,
                  generate_audio: mergedArgs.generate_audio,
                  watermark: mergedArgs.watermark,
                  ...(mergedArgs.last_frame ? { last_frame: mergedArgs.last_frame } : {}),
                  ...(mergedArgs.style ? { style: Number(mergedArgs.style) } : {}),
                  ...(mergedArgs.seed !== undefined && mergedArgs.seed !== null ? { seed: Number(mergedArgs.seed) } : {}),
                })
                jobsArr.push({ id: job.id, media_type: 'video', model: job.model, connection_name: job.connection_name, prompt: mergedArgs.prompt, aspect_ratio: job.aspect_ratio, resolution: job.resolution, seconds: job.seconds })
                m.jobs = jobsArr
                tc.status = 'done'
                tc.output = { ok: true, job_id: job.id, model: job.model, connection_name: job.connection_name, status: job.status }
              } else {
                const jobSpec = this.resolveBrowserImageJobArgs(mergedArgs, String(mergedArgs.model || DEFAULT_MODEL))
                const job = await this.createJob(jobSpec)
                jobsArr.push({
                  id: job.id,
                  media_type: 'image',
                  model: job.model,
                  connection_name: job.connection_name,
                  prompt: jobSpec.prompt,
                  resolution: jobSpec.size,
                  count: jobSpec.count,
                })
                m.jobs = jobsArr
                tc.status = 'done'
                tc.output = { ok: true, job_id: job.id, model: job.model, connection_name: job.connection_name, resolution: jobSpec.size, status: job.status }
              }
            } catch (e: any) {
              tc.status = 'error'
              tc.output = { error: String(e?.message || e) }
            }
          }
          m.status = 'done'
          m.thinking_done = true
          handled = true
          break
        }
      }
      if (handled) break
    }
    session.status = 'idle'
    session.updated_at = nowIso()
    await this.db.put('agent_sessions', session)
    return session
  }

  private async cancelAgentSession(sessionId: string) {
    for (const [cid, pending] of this.pendingApprovals.entries()) {
      if (pending.sessionId === sessionId) {
        pending.resolve({ decision: 'cancel' })
        this.pendingApprovals.delete(cid)
      }
    }
    const aborter = this.agentAborters.get(sessionId)
    if (aborter) {
      aborter.abort()
      this.agentAborters.delete(sessionId)
    }
    const session = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
    if (!session) throw new Error('对话不存在')
    session.status = 'idle'
    session.updated_at = nowIso()
    const msgs = Array.isArray(session.messages) ? session.messages : []
    const last = msgs[msgs.length - 1]
    if (last && last.role === 'assistant' && last.status === 'streaming') {
      last.status = 'stopped'
      last.stopped = true
      last.thinking_done = true
      if (!last.content && !(last.jobs?.length)) last.content = '已停止生成'
    }
    await this.db.put('agent_sessions', session)
    return session
  }

  private async deleteAgentSession(sessionId: string) {
    const aborter = this.agentAborters.get(sessionId)
    if (aborter) {
      aborter.abort()
      this.agentAborters.delete(sessionId)
    }
    await this.db.delete('agent_sessions', sessionId)
    return { id: sessionId, deleted: true }
  }

  private async agentChat(payload: Record<string, any>) {
    const message = String(payload.message || '').trim()
    if (!message) throw new Error('请输入对话内容')
    const model = String(payload.model || '').trim()
    if (!model) throw new Error('请先选择一个对话模型')
    const sid = String(payload.session_id || '') || randomId().slice(0, 16)
    const now = nowIso()
    const existing = await this.db.get('agent_sessions', sid) as Record<string, any> | undefined
    const greetings = new Set(['你好', '您好', 'hi', 'hello', 'hey', '嗨', '在吗', '测试'])
    const cleanInput = message.replace(/[!！?？.。,，~～]+$/g, '').trim()
    const isGreeting = greetings.has(cleanInput.toLowerCase()) || cleanInput.length <= 2
    const autoTitle = isGreeting ? '新对话' : message.replace(/^(帮我|请帮我|请|我想|我要)\s*/, '').split(/[\n。！？!?；;]/)[0].trim().slice(0, 18) || message.slice(0, 18)
    const session: Record<string, any> = existing || {
      id: sid,
      title: autoTitle,
      has_topic: !isGreeting,
      engine: 'api',
      model,
      status: 'running',
      created_at: now,
      updated_at: now,
      messages: [],
    }
    if (existing && !existing.has_topic && !isGreeting) {
      session.title = autoTitle
      session.has_topic = true
    }
    const assistantId = randomId().slice(0, 12)
    session.model = model
    session.status = 'running'
    session.updated_at = now
    session.messages.push({ id: randomId().slice(0, 12), role: 'user', content: message, asset_ids: payload.asset_ids || [], created_at: now })
    session.messages.push({
      id: assistantId,
      role: 'assistant',
      engine: 'api',
      model,
      status: 'streaming',
      thinking: '',
      thinking_done: false,
      thinking_seconds: 0,
      content: '',
      tool_calls: [],
      jobs: [],
      stopped: false,
      created_at: now,
    })
    await this.db.put('agent_sessions', session)
    const controller = new AbortController()
    this.agentAborters.set(sid, controller)
    void this.runBrowserAgentTurn(sid, assistantId, model, payload.connection_id, controller, Boolean(payload.auto_approve), {
      reasoningEffort: String(payload.reasoning_effort || 'auto'),
      preferredImageModel: String(payload.preferred_image_model || ''),
      preferredImageConn: String(payload.preferred_image_connection_id || ''),
      preferredVideoModel: String(payload.preferred_video_model || ''),
      preferredVideoConn: String(payload.preferred_video_connection_id || ''),
    }).finally(() => {
      if (this.agentAborters.get(sid) === controller) this.agentAborters.delete(sid)
    })
    return session
  }

  private async blobToDataUrl(blob: Blob): Promise<string> {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result || ''))
      reader.onerror = () => reject(reader.error || new Error('读取图片失败'))
      reader.readAsDataURL(blob)
    })
  }

  private async runBrowserAgentTurn(
    sessionId: string,
    assistantId: string,
    model: string,
    connectionId: unknown,
    controller: AbortController,
    initialAutoApprove = false,
    extra: {
      reasoningEffort?: string
      preferredImageModel?: string
      preferredImageConn?: string
      preferredVideoModel?: string
      preferredVideoConn?: string
      attachedAssets?: string[]
    } = {},
  ) {
    const updateLive = async (patch: Record<string, any>) => {
      const s = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
      if (!s) return
      const target = (s.messages || []).find((m: any) => m.id === assistantId)
      if (target) Object.assign(target, patch)
      s.updated_at = nowIso()
      await this.db.put('agent_sessions', s)
    }

    try {
      const { connection, apiKey } = await this.resolveConnection(connectionId, model)
      const session = await this.db.get('agent_sessions', sessionId) as Record<string, any>
      const snap = await this.settingsSnapshot()
      const preferredImg = isImageModel(extra.preferredImageModel) ? extra.preferredImageModel
        : snap.keyring?.image_models?.find(isImageModel) || DEFAULT_MODEL
      const preferredVid = extra.preferredVideoModel || snap.keyring?.video_models?.[0] || 'seedance2.5'
      const tools = [
        {
          type: 'function',
          function: {
            name: 'fetch_webpage',
            description: '读取指定公网 http/https 网页的正文内容',
            parameters: {
              type: 'object',
              properties: { url: { type: 'string' } },
              required: ['url'],
            },
          },
        },
        {
          type: 'function',
          function: {
            name: 'search_prompt_library',
            description: '检索内置精选提示词库模板（如手绘地图、海报、摄影等）',
            parameters: {
              type: 'object',
              properties: { keyword: { type: 'string' }, limit: { type: 'integer' } },
            },
          },
        },
        {
          type: 'function',
          function: {
            name: 'generate_image',
            description: '使用 GPT Image、Gemini 或 Seedream 生图和编辑。Seedream 另支持拆分图层',
            parameters: {
              type: 'object',
              properties: {
                model: { type: 'string', enum: [...IMAGE_MODELS] },
                prompt: { type: 'string', description: '画面描述，拆层时可省略' },
                resolution: { type: 'string', description: 'GPT 支持 auto 或 1024x1024、1536x1024、1024x1536；Gemini 支持 auto、1K、2K、4K 且每次一张；Seedream 使用所选模型的分辨率档位。' },
                count: { type: 'integer', minimum: 1, maximum: 16 },
                reference_images: { type: 'array', maxItems: 14, items: { type: 'string' }, description: '可匿名下载的公网图片链接' },
                provider_options: { type: 'object', properties: {
                  layer: { type: 'boolean', description: '拆层需要一张参考图，count 为 1，Lite 不支持' },
                  layer_max_count: { type: 'integer', minimum: 2, maximum: 30, description: '仅 5.5 拆层可选' },
                } },
              },
            },
          },
        },
        {
          type: 'function',
          function: {
            name: 'generate_video',
            description: '提交视频生成、编辑或续拍延长任务（支持文生视频、参考图、首尾帧、参考视频与参考音频）',
            parameters: {
              type: 'object',
              properties: {
                prompt: { type: 'string', description: '视频运镜、动作与光影提示词（Seedance 支持 @图1/@视频1/@音频1；MiniMax-H3 纯文生必填且最多 7000 字，传入首尾帧或参考素材时可选）' },
                model: { type: 'string', description: '可选视频模型 ID（如 MiniMax-H3、sdj-2.5、happywan、seedance2.5、grok-imagine-video-1.5、wan-3.0、magi2、muse-video）' },
                task_mode: { type: 'string', enum: ['generate', 'reference', 'edit', 'extend'], description: 'HappyWan 支持自动、参考、编辑和延长，编辑可同时提供图片和视频。Seedance 编辑和延长仅接收一段视频。' },
                seconds: { type: 'integer', description: '视频时长秒数，HappyWan 支持 4–45 秒，MiniMax-H3 支持 4–30 秒（开启 use_context_ir 时限 4–15 秒），默认 5 秒' },
                resolution: { type: 'string', enum: ['480p', '720', '720p', '720P', '768p', '768P', '1080p', '1080P', '1088p', '1440p', '2k', '2K', '4k', '4K'] },
                aspect_ratio: { type: 'string', description: '画幅比例（如 adaptive、21:9、16:9、4:3、1:1、3:4、9:16）' },
                reference_asset_ids: { type: 'array', items: { type: 'string' }, description: '工作台图片作品 ID 列表' },
                reference_images: { type: 'array', items: { type: 'string' }, description: '公网 HTTPS 参考图片 URL 列表' },
                reference_video_asset_ids: { type: 'array', items: { type: 'string' }, description: '工作台视频作品 ID 列表（Seedance / Wan 3.0 / MAGI-2 支持）' },
                reference_videos: { type: 'array', items: { type: 'string' }, description: '公网 HTTPS 参考视频 URL 列表（MiniMax-H3 / Seedance / Wan 3.0 / MAGI-2 支持）' },
                reference_audios: { type: 'array', items: { type: 'string' }, description: '公网 HTTPS 参考音频 URL 列表（MiniMax-H3 / Seedance / Wan 3.0 / MAGI-2 支持；MiniMax-H3 需搭配图片或视频）' },
                first_frame: { type: 'string', description: 'MiniMax-H3 / HappyWan 首帧 URL，首尾帧须与参考素材分开' },
                generate_audio: { type: 'boolean', description: 'HappyWan 是否生成同步音频' },
                watermark: { type: 'boolean', description: 'HappyWan 是否添加水印' },
                use_context_ir: { type: 'boolean', description: 'MiniMax-H3 是否启用 Context IR（启用后时长限 4–15 秒）' },
                skill_id: { type: 'string', description: 'MiniMax-H3 可选 skill_id（需同时开启 use_context_ir）' },
                mute_audio: { type: 'boolean', description: 'MiniMax-H3 是否静音输出' },
                aigc_watermark: { type: 'boolean', description: 'MiniMax-H3 是否添加 AIGC 水印' },
                last_frame: { type: 'string', description: '可选尾帧图片 HTTPS URL（MiniMax-H3 / seedance2.0 / seedance2.5-flash-fixed / grok-imagine-video-1.5 支持）' },
                seed: { type: 'integer', description: 'HappyWan 随机种子' },
              },
              required: ['prompt'],
            },
          },
        },
      ]
      const rawHistory = (session.messages || [])
        .filter((m: any) => m.id !== assistantId && (String(m.content || '').trim() || (Array.isArray(m.asset_ids) && m.asset_ids.length)) && !m.is_error)
        .slice(-14)
      const historyMsgs: Array<Record<string, any>> = []
      for (const m of rawHistory) {
        if (m.role === 'user' && Array.isArray(m.asset_ids) && m.asset_ids.length) {
          const parts: Array<Record<string, any>> = []
          if (String(m.content || '').trim()) parts.push({ type: 'text', text: String(m.content) })
          for (const aid of m.asset_ids.slice(0, 4)) {
            const imgRec = await this.db.get('images', String(aid)) as StoredImage | undefined
            if (imgRec?.blob) {
              try {
                const durl = await this.blobToDataUrl(imgRec.blob)
                if (durl.startsWith('data:image/')) {
                  parts.push({ type: 'image_url', image_url: { url: durl } })
                }
              } catch {}
            }
          }
          historyMsgs.push({ role: 'user', content: parts.length > 1 ? parts : String(m.content || '') })
        } else {
          historyMsgs.push({ role: m.role === 'assistant' ? 'assistant' : 'user', content: String(m.content || '') })
        }
      }
      const messages: Array<Record<string, any>> = [
        {
          role: 'system',
          content: (
            '你是「小安 Agent」，小安工作台内置的多模态创作助手，可自然解答问题、读取网页、检索提示词库，并在用户需要时调用 generate_image 出图、调用 generate_video 出视频。\n'
            + '重要规则：\n'
            + '1. 当用户需要生成多张图片（如 2 张、4 张）时，通过 generate_image 的 count 参数指定该任务的生成张数；此时 prompt 只描述单张独立画面的主体与构图，切勿在 prompt 内写“生成4张图/四宫格拼图”（除非用户明确要求单张多宫格拼图）。\n'
            + '2. 参考图使用可匿名下载的公网图片链接；仅 Seedream 支持图层拆解。普通问答请用清晰简洁的 Markdown 排版。'
          ),
        },
        ...historyMsgs,
      ]
      const createdJobs: Array<Record<string, any>> = []
      const traces: Array<Record<string, any>> = []
      let accumulatedText = ''
      let accumulatedThinking = ''

      const effort = String(extra.reasoningEffort || 'auto').toLowerCase()
      for (let step = 0; step < 4; step += 1) {
        const reqBody: Record<string, any> = { model, messages, tools, stream: true }
        if (effort && effort !== 'auto') {
          reqBody.reasoning_effort = ['xhigh', 'max', 'ultra'].includes(effort) ? 'xhigh' : effort
        }
        const stepTimeoutCtrl = new AbortController()
        const onOuterAbort = () => stepTimeoutCtrl.abort()
        controller.signal.addEventListener('abort', onOuterAbort, { once: true })
        const stepTimer = window.setTimeout(() => stepTimeoutCtrl.abort(), 110_000)
        let res: Response
        try {
          const chatHeaders = authHeaders(connection.base_url, apiKey, { 'Content-Type': 'application/json', Accept: 'text/event-stream, application/json' })
          const chatCreds = authCredentials(connection.base_url)
          res = await fetch(apiUrl(connection.base_url, '/v1/chat/completions'), {
            method: 'POST',
            headers: chatHeaders,
            body: JSON.stringify(reqBody),
            credentials: chatCreds,
            redirect: 'error',
            signal: stepTimeoutCtrl.signal,
          })
          if (!res.ok && reqBody.reasoning_effort && [400, 422].includes(res.status)) {
            delete reqBody.reasoning_effort
            res = await fetch(apiUrl(connection.base_url, '/v1/chat/completions'), {
              method: 'POST',
              headers: chatHeaders,
              body: JSON.stringify(reqBody),
              credentials: chatCreds,
              redirect: 'error',
              signal: stepTimeoutCtrl.signal,
            })
          }
          if (!res.ok) {
            if (step >= 1 && (createdJobs.length || traces.length)) {
              window.clearTimeout(stepTimer)
              controller.signal.removeEventListener('abort', onOuterAbort)
              break
            }
            throw await responseError(res)
          }
        } catch (stepErr: any) {
          window.clearTimeout(stepTimer)
          controller.signal.removeEventListener('abort', onOuterAbort)
          if (step >= 1 && !controller.signal.aborted && (createdJobs.length || traces.length)) {
            break
          }
          throw stepErr
        }

        const ctype = (res.headers.get('Content-Type') || '').toLowerCase()
        let stepRaw = ''
        let stepReasoning = ''
        const toolAccum = new Map<number, { id: string; type: string; function: { name: string; arguments: string } }>()
        let thinkStart = 0

        if (ctype.includes('text/event-stream') && res.body) {
          const reader = res.body.getReader()
          let buf = ''
          let lastFlush = 0
          while (true) {
            const { value, done } = await reader.read()
            if (done) break
            buf += decoder.decode(value, { stream: true })
            const lines = buf.split('\n')
            buf = lines.pop() || ''
            for (const rawLine of lines) {
              const line = rawLine.trim()
              if (!line.startsWith('data:')) continue
              const dataStr = line.slice(5).trim()
              if (!dataStr || dataStr === '[DONE]') continue
              try {
                const chunk = JSON.parse(dataStr)
                const delta = chunk?.choices?.[0]?.delta || {}
                const rPiece = delta.reasoning_content || delta.reasoning || delta.thinking || ''
                if (typeof rPiece === 'string' && rPiece) {
                  if (!thinkStart) thinkStart = performance.now()
                  if (stepReasoning.trimEnd().endsWith('**') && rPiece.trimStart().startsWith('**')) {
                    stepReasoning = `${stepReasoning.trimEnd()}\n\n${rPiece.trimStart()}`
                  } else {
                    stepReasoning += rPiece
                  }
                }
                if (typeof delta.content === 'string' && delta.content) stepRaw += delta.content
                if (Array.isArray(delta.tool_calls)) {
                  for (const tc of delta.tool_calls) {
                    const idx = Number(tc?.index || 0)
                    const cur = toolAccum.get(idx) || { id: '', type: 'function', function: { name: '', arguments: '' } }
                    if (tc?.id) cur.id = String(tc.id)
                    if (tc?.function?.name) cur.function.name += String(tc.function.name)
                    if (tc?.function?.arguments) cur.function.arguments += String(tc.function.arguments)
                    toolAccum.set(idx, cur)
                  }
                }
              } catch {}
            }
            const nowMs = performance.now()
            if (nowMs - lastFlush > 90) {
              lastFlush = nowMs
              await updateLive({
                thinking: [accumulatedThinking, stepReasoning].filter(Boolean).join('\n\n'),
                thinking_seconds: thinkStart ? Math.round((nowMs - thinkStart) / 100) / 10 : 0,
                thinking_done: Boolean(stepRaw || toolAccum.size),
                content: [accumulatedText, stepRaw].filter(Boolean).join('\n\n'),
              })
            }
          }
        } else {
          const data = await res.json()
          const msg = data?.choices?.[0]?.message || {}
          stepReasoning = String(msg.reasoning_content || msg.reasoning || msg.thinking || '')
          stepRaw = String(msg.content || '')
          if (Array.isArray(msg.tool_calls)) {
            msg.tool_calls.forEach((tc: any, i: number) => toolAccum.set(i, tc))
          }
        }
        window.clearTimeout(stepTimer)
        controller.signal.removeEventListener('abort', onOuterAbort)

        if (stepReasoning) accumulatedThinking = [accumulatedThinking, stepReasoning].filter(Boolean).join('\n\n')
        if (stepRaw.trim()) accumulatedText = [accumulatedText, stepRaw.trim()].filter(Boolean).join('\n\n')
        const calls = [...toolAccum.entries()].sort((a, b) => a[0] - b[0]).map(([, v]) => ({
          ...v,
          id: v.id || `call_${randomId().slice(0, 8)}`,
        })).filter((c) => c.function?.name)

        if (!calls.length) break
        messages.push({ role: 'assistant', content: stepRaw || '', tool_calls: calls })
        let autoApprove = initialAutoApprove
        for (const call of calls) {
          const fnName = String(call?.function?.name || '')
          const callId = String(call?.id || `call_${randomId().slice(0, 8)}`)
          let args = (() => { try { return JSON.parse(call?.function?.arguments || '{}') } catch { return {} } })()
          if (fnName === 'generate_image' && !args.model) args.model = preferredImg
          if (fnName === 'generate_video' && !args.model) args.model = preferredVid
          const traceEntry: Record<string, any> = { id: callId, name: fnName, arguments: args, status: autoApprove ? 'running' : 'awaiting_approval', output: null }
          traces.push(traceEntry)

          if (!autoApprove && (fnName === 'generate_image' || fnName === 'generate_video')) {
            const waitingSess = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
            if (waitingSess) {
              waitingSess.status = 'awaiting_approval'
              const tMsg = (waitingSess.messages || []).find((m: any) => m.id === assistantId)
              if (tMsg) {
                tMsg.thinking_done = true
                tMsg.tool_calls = [...traces]
              }
              await this.db.put('agent_sessions', waitingSess)
            }
            const decisionPayload = await new Promise<any>((resolve) => {
              this.pendingApprovals.set(callId, { sessionId, resolve })
            })
            this.pendingApprovals.delete(callId)
            if (decisionPayload?.decision === 'cancel' || controller.signal.aborted) return
            if (decisionPayload?.auto_approve) autoApprove = true
            if (decisionPayload?.arguments && typeof decisionPayload.arguments === 'object') {
              args = { ...args, ...decisionPayload.arguments }
              traceEntry.arguments = args
            }
            const resumedSess = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
            if (resumedSess && resumedSess.status !== 'running') {
              resumedSess.status = 'running'
              resumedSess.updated_at = nowIso()
              await this.db.put('agent_sessions', resumedSess)
            }
            if (decisionPayload?.decision === 'reject') {
              traceEntry.status = 'rejected'
              const rejOut = { rejected: true, note: '用户取消了本次工具调用' }
              traceEntry.output = rejOut
              await updateLive({ tool_calls: [...traces] })
              messages.push({ role: 'tool', tool_call_id: callId, content: JSON.stringify(rejOut) })
              continue
            }
          }

          traceEntry.status = 'running'
          await updateLive({ thinking_done: true, tool_calls: [...traces] })
          let out: Record<string, any> = { error: 'unknown tool' }
          if (fnName === 'fetch_webpage' && args.url) {
            try {
              const r = await fetch(`https://r.jina.ai/${String(args.url).trim()}`, { credentials: 'omit', signal: controller.signal })
              const txt = (await r.text()).slice(0, 7000)
              out = { ok: true, url: args.url, content: txt }
            } catch (e: any) {
              out = { error: String(e?.message || e) }
            }
          } else if (fnName === 'search_prompt_library') {
            try {
              const lib = await this.loadPromptLibrary()
              const kw = String(args.keyword || '').trim().toLowerCase()
              const matched = (lib.items || [])
                .filter((it) => !kw || `${it.title} ${it.prompt} ${it.category || ''}`.toLowerCase().includes(kw))
                .slice(0, Math.max(1, Math.min(6, Number(args.limit) || 5)))
                .map((it) => ({ id: it.id, title: it.title, category: it.category || '', prompt: String(it.prompt || '').slice(0, 1500) }))
              out = { ok: true, keyword: kw, count: matched.length, prompts: matched }
            } catch (e: any) {
              out = { error: String(e?.message || e) }
            }
          } else if (fnName === 'generate_image') {
            try {
              const jobSpec = this.resolveBrowserImageJobArgs(args, preferredImg, extra.preferredImageConn || '')
              const job = await this.createJob(jobSpec)
              createdJobs.push({
                id: job.id,
                media_type: 'image',
                model: job.model,
                connection_id: job.connection_id,
                connection_name: job.connection_name,
                prompt: jobSpec.prompt,
                resolution: jobSpec.size,
                size: jobSpec.size,
                count: jobSpec.count,
              })
              out = {
                ok: true,
                job_id: job.id,
                model: job.model,
                connection_name: job.connection_name,
                resolution: jobSpec.size,
                count: jobSpec.count,
                status: job.status,
              }
            } catch (e: any) {
              out = { error: String(e?.message || e) }
            }
          } else if (fnName === 'generate_video' && (args.prompt || args.reference_asset_ids?.length || args.reference_images?.length)) {
            try {
              const latestUser = [...(session.messages || [])].reverse().find((m: any) => m.role === 'user')
              const rawAttached = Array.isArray(extra.attachedAssets) && extra.attachedAssets.length
                ? extra.attachedAssets
                : (Array.isArray(latestUser?.asset_ids) ? latestUser.asset_ids : [])
              const attachedIds = rawAttached.map(String).filter(Boolean)
              const autoImgIds: string[] = []
              const autoVidIds: string[] = []
              for (const aid of attachedIds) {
                const rec = await this.db.get('images', aid) as StoredImage | undefined
                if (rec?.media_type === 'video') autoVidIds.push(aid)
                else if (rec) autoImgIds.push(aid)
              }
              const job = await this.createJob({
                media_type: 'video',
                ...(args.connection_id ? { connection_id: args.connection_id } : (extra.preferredVideoConn ? { connection_id: extra.preferredVideoConn } : {})),
                model: args.model || preferredVid,
                prompt: args.prompt || '',
                seconds: Number(args.seconds ?? 5),
                resolution: args.resolution || '720p',
                aspect_ratio: args.aspect_ratio,
                ...(args.task_mode ? { task_mode: args.task_mode } : {}),
                reference_asset_ids: Array.isArray(args.reference_asset_ids) && args.reference_asset_ids.length ? args.reference_asset_ids : autoImgIds,
                ...(Array.isArray(args.reference_images) ? { reference_images: args.reference_images } : {}),
                reference_video_asset_ids: Array.isArray(args.reference_video_asset_ids) && args.reference_video_asset_ids.length ? args.reference_video_asset_ids : autoVidIds,
                ...(Array.isArray(args.reference_videos) ? { reference_videos: args.reference_videos } : {}),
                ...(Array.isArray(args.reference_audios) ? { reference_audios: args.reference_audios } : {}),
                first_frame: args.first_frame,
                generate_audio: args.generate_audio,
                watermark: args.watermark,
                ...(args.use_context_ir !== undefined ? { use_context_ir: args.use_context_ir } : {}),
                ...(args.skill_id ? { skill_id: String(args.skill_id) } : {}),
                ...(args.mute_audio !== undefined ? { mute_audio: args.mute_audio } : {}),
                ...(args.aigc_watermark !== undefined ? { aigc_watermark: args.aigc_watermark } : {}),
                ...(args.last_frame ? { last_frame: args.last_frame } : {}),
                ...(args.seed !== undefined && args.seed !== null ? { seed: Number(args.seed) } : {}),
              })
              createdJobs.push({
                id: job.id,
                media_type: 'video',
                model: job.model,
                connection_id: job.connection_id,
                connection_name: job.connection_name,
                prompt: args.prompt,
                aspect_ratio: job.aspect_ratio,
                resolution: job.resolution,
                seconds: job.seconds,
              })
              out = { ok: true, job_id: job.id, model: job.model, connection_name: job.connection_name, status: job.status }
            } catch (e: any) {
              out = { error: String(e?.message || e) }
            }
          }
          traceEntry.status = out.error ? 'error' : 'done'
          traceEntry.output = out
          await updateLive({ tool_calls: [...traces], jobs: [...createdJobs] })
          messages.push({ role: 'tool', tool_call_id: callId, content: JSON.stringify(out) })
        }

        const stepTraces = traces.slice(-calls.length)
        const onlyMediaTools = calls.every((c) => ['generate_image', 'generate_video'].includes(String(c?.function?.name || '')))
        const anyStepErrOrReject = stepTraces.some((t) => t.status === 'error' || t.status === 'rejected')
        if (onlyMediaTools && createdJobs.length > 0 && !anyStepErrOrReject) {
          break
        }
      }

      const updated = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
      if (!updated) return
      updated.status = 'idle'
      updated.updated_at = nowIso()
      const target = (updated.messages || []).find((m: any) => m.id === assistantId)
      if (target) {
        Object.assign(target, {
          status: 'done',
          thinking: accumulatedThinking,
          thinking_done: true,
          content: accumulatedText || (createdJobs.length ? '已为你提交创作任务，下方卡片可实时查看渲染进度。' : ''),
          tool_calls: traces,
          jobs: createdJobs,
        })
      }
      await this.db.put('agent_sessions', updated)
    } catch (error: any) {
      if (controller.signal.aborted || error?.name === 'AbortError') return
      const updated = await this.db.get('agent_sessions', sessionId) as Record<string, any> | undefined
      if (!updated) return
      updated.status = 'error'
      updated.updated_at = nowIso()
      const target = (updated.messages || []).find((m: any) => m.id === assistantId)
      if (target) {
        const errText = String(error?.message || error)
        if (Array.isArray(target.tool_calls)) {
          for (const tc of target.tool_calls) {
            if (tc?.status === 'running' || tc?.status === 'awaiting_approval') {
              tc.status = 'error'
              tc.output = tc.output || { error: errText }
            }
          }
        }
        Object.assign(target, {
          status: 'error',
          is_error: !target.content,
          thinking_done: true,
          content: target.content ? `${target.content}\n\n> 请求中断：${errText}` : `请求失败：${errText}`,
        })
      }
      await this.db.put('agent_sessions', updated)
    }
  }

}

export async function createStudioRuntime(token: string): Promise<StudioRuntime> {
  try {
    const healthRes = await fetch('/api/health', { cache: 'no-store', credentials: 'same-origin' })
    if (healthRes.ok) {
      const health = await healthRes.json()
      if (health?.ok && health?.auth_required) {
        activeServerRuntime = new LocalRuntime(token === '__KLONG_TOKEN__' ? '' : token, true)
        return activeServerRuntime
      }
    }
  } catch {}
  if (token && token !== '__KLONG_TOKEN__') {
    activeServerRuntime = new LocalRuntime(token, false)
    return activeServerRuntime
  }
  return new BrowserRuntime().initialize()
}
