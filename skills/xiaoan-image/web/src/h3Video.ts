import { happywanDownload } from './happywan'
import { isH3VideoModel, publicImageHost } from './imageModels'

export const H3_VIDEO_MODEL = 'MiniMax-H3'
export const H3_RESOLUTIONS = ['720p', '1080P', '2K', '4K'] as const
export const H3_RATIOS = ['adaptive', '21:9', '16:9', '4:3', '1:1', '3:4', '9:16'] as const

const H3_RESOLUTION_ALIASES: Record<string, string> = {
  '720': '720p',
  '720p': '720p',
  '768p': '720p',
  '1080p': '1080P',
  '2k': '2K',
  '4k': '4K',
}

export type H3Warning = {
  code: string
  message: string
}

export type H3ContentItem =
  | { type: 'text'; text: string }
  | { type: 'image_url'; image_url: { url: string }; role: 'first_frame' | 'last_frame' | 'reference_image' }
  | { type: 'video_url'; video_url: { url: string }; role: 'reference_video' }
  | { type: 'audio_url'; audio_url: { url: string }; role: 'reference_audio' }

export type H3SubmitInput = {
  model?: string
  prompt?: string
  duration?: number
  seconds?: number
  resolution?: string
  ratio?: string
  aspect_ratio?: string
  first_frame?: string
  last_frame?: string
  reference_images?: string[]
  reference_videos?: string[]
  reference_audios?: string[]
  use_context_ir?: boolean
  skill_id?: string
  mute_audio?: boolean
  aigc_watermark?: boolean
  metadata?: Record<string, unknown>
  callback_url?: unknown
  callback_token?: unknown
}

export function normalizeH3Resolution(value: unknown): string {
  const raw = String(value ?? '720p').trim() || '720p'
  const mapped = H3_RESOLUTION_ALIASES[raw.toLocaleLowerCase()]
  if (!mapped) throw new Error(`MiniMax-H3 仅支持分辨率: ${H3_RESOLUTIONS.join(' / ')}`)
  return mapped
}

export function h3MediaUrl(value: unknown, label = '素材链接'): string {
  const raw = String(value || '').trim()
  if (!raw) return ''
  if (/^data:/i.test(raw)) {
    throw new Error(`MiniMax-H3 ${label}不支持 data: URL 或本地文件上传，请填写公网 http/https 链接`)
  }
  let parsed: URL
  try {
    parsed = new URL(raw)
  } catch {
    throw new Error(`MiniMax-H3 ${label}必须是有效的公网 http/https 链接`)
  }
  if (!/^https?:$/i.test(parsed.protocol) || parsed.username || parsed.password || !publicImageHost(parsed.hostname)) {
    throw new Error(`MiniMax-H3 ${label}仅支持可公开访问的 http/https 链接，不能使用内网或本机地址`)
  }
  return raw
}

function parseBoolOption(val: unknown, name: string, fallback = false): boolean {
  if (val === undefined || val === null || val === '') return fallback
  if (typeof val === 'boolean') return val
  if (typeof val === 'string') {
    const low = val.trim().toLocaleLowerCase()
    if (low === 'true' || low === '1') return true
    if (low === 'false' || low === '0') return false
  }
  throw new Error(`${name} 必须是布尔值`)
}

export function h3VideoBody(input: H3SubmitInput): Record<string, unknown> {
  if (input.model && !isH3VideoModel(input.model)) {
    throw new Error(`不支持的 MiniMax-H3 模型: ${input.model}`)
  }
  if (input.callback_url != null && input.callback_url !== '') {
    throw new Error('MiniMax-H3 接口不支持 callback_url')
  }
  if (input.callback_token != null && input.callback_token !== '') {
    throw new Error('MiniMax-H3 接口不支持 callback_token')
  }
  const meta = input.metadata && typeof input.metadata === 'object' ? input.metadata : {}
  if (meta.callback_url != null && meta.callback_url !== '') {
    throw new Error('MiniMax-H3 metadata 不支持 callback_url')
  }
  if (meta.callback_token != null && meta.callback_token !== '') {
    throw new Error('MiniMax-H3 metadata 不支持 callback_token')
  }

  const pickOption = <K extends 'use_context_ir' | 'skill_id' | 'mute_audio' | 'aigc_watermark'>(key: K) => {
    const top = input[key]
    return top !== undefined && top !== null && top !== '' ? top : meta[key]
  }

  const useContextIr = parseBoolOption(pickOption('use_context_ir'), 'use_context_ir', false)
  const skillId = String(pickOption('skill_id') || '').trim()
  if (skillId && !useContextIr) {
    throw new Error('skill_id 仅在开启 use_context_ir 时可用')
  }
  const muteAudio = parseBoolOption(pickOption('mute_audio'), 'mute_audio', false)
  const aigcWatermark = parseBoolOption(pickOption('aigc_watermark'), 'aigc_watermark', false)

  const hasDuration = input.duration !== undefined && input.duration !== null
  const hasSeconds = input.seconds !== undefined && input.seconds !== null
  if (hasDuration && hasSeconds && Number(input.duration) !== Number(input.seconds)) {
    throw new Error('duration 与 seconds 同时传入时必须一致')
  }
  const rawDuration = hasDuration ? input.duration : (hasSeconds ? input.seconds : 5)
  const duration = Number(rawDuration)
  const maxDuration = useContextIr ? 15 : 30
  if (!Number.isInteger(duration) || duration < 4 || duration > maxDuration) {
    throw new Error(
      useContextIr
        ? '开启 use_context_ir 时，MiniMax-H3 视频时长仅支持 4–15 秒整数'
        : 'MiniMax-H3 视频时长仅支持 4–30 秒整数',
    )
  }

  const resolution = normalizeH3Resolution(input.resolution)
  const ratio = String(input.ratio || input.aspect_ratio || '16:9').trim()
  if (!H3_RATIOS.some((r) => r === ratio)) {
    throw new Error(`MiniMax-H3 仅支持画幅比例: ${H3_RATIOS.join(' / ')}`)
  }

  const firstFrame = input.first_frame ? h3MediaUrl(input.first_frame, '首帧图片') : ''
  const lastFrame = input.last_frame ? h3MediaUrl(input.last_frame, '尾帧图片') : ''
  const refImages = (input.reference_images || []).map((v) => String(v || '').trim()).filter(Boolean).map((v) => h3MediaUrl(v, '参考图片'))
  const refVideos = (input.reference_videos || []).map((v) => String(v || '').trim()).filter(Boolean).map((v) => h3MediaUrl(v, '参考视频'))
  const refAudios = (input.reference_audios || []).map((v) => String(v || '').trim()).filter(Boolean).map((v) => h3MediaUrl(v, '参考音频'))

  if (refImages.length > 9) throw new Error('MiniMax-H3 最多支持 9 张参考图片')
  if (refVideos.length > 3) throw new Error('MiniMax-H3 最多支持 3 段参考视频')
  if (refAudios.length > 3) throw new Error('MiniMax-H3 最多支持 3 段参考音频')
  if (refImages.length + refVideos.length + refAudios.length > 12) {
    throw new Error('MiniMax-H3 参考素材总数（图片 + 视频 + 音频）最多 12 个')
  }
  if ((firstFrame || lastFrame) && (refImages.length || refVideos.length || refAudios.length)) {
    throw new Error('首尾帧（first_frame / last_frame）不能与参考素材混用')
  }
  if (refAudios.length && !refImages.length && !refVideos.length) {
    throw new Error('MiniMax-H3 不支持单独使用参考音频，请至少搭配 1 张参考图片或 1 段参考视频')
  }

  const prompt = String(input.prompt || '').trim()
  if (prompt.length > 7000) {
    throw new Error('MiniMax-H3 提示词长度不能超过 7000 字符')
  }
  const hasMedia = Boolean(firstFrame || lastFrame || refImages.length || refVideos.length || refAudios.length)
  if (!prompt && !hasMedia) {
    throw new Error('纯文生视频模式下提示词必填')
  }

  const out: Record<string, unknown> = {
    model: H3_VIDEO_MODEL,
    duration,
    resolution,
    ratio,
  }
  if (useContextIr) out.use_context_ir = true
  if (skillId) out.skill_id = skillId
  if (muteAudio) out.mute_audio = true
  if (aigcWatermark) out.aigc_watermark = true

  if (hasMedia) {
    const content: H3ContentItem[] = []
    if (prompt) content.push({ type: 'text', text: prompt })
    if (firstFrame) content.push({ type: 'image_url', image_url: { url: firstFrame }, role: 'first_frame' })
    if (lastFrame) content.push({ type: 'image_url', image_url: { url: lastFrame }, role: 'last_frame' })
    for (const url of refImages) content.push({ type: 'image_url', image_url: { url }, role: 'reference_image' })
    for (const url of refVideos) content.push({ type: 'video_url', video_url: { url }, role: 'reference_video' })
    for (const url of refAudios) content.push({ type: 'audio_url', audio_url: { url }, role: 'reference_audio' })
    out.content = content
  } else {
    out.prompt = prompt
  }

  return out
}

export function extractH3Warning(raw: unknown): H3Warning | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const meta = obj.metadata && typeof obj.metadata === 'object' ? (obj.metadata as Record<string, unknown>) : undefined
  const w = obj.warning ?? meta?.warning
  if (!w) return null
  if (typeof w === 'string' && w.trim()) return { code: '', message: w.trim() }
  if (typeof w === 'object') {
    const wObj = w as Record<string, unknown>
    const code = String(wObj.code || '').trim()
    const message = String(wObj.message || wObj.msg || '').trim()
    if (code || message) return { code, message: message || code }
  }
  return null
}

function formatErrorValue(val: unknown): string {
  if (typeof val === 'string') return val.trim()
  if (Array.isArray(val)) return val.map(formatErrorValue).filter(Boolean).join('; ')
  if (val && typeof val === 'object') {
    const o = val as Record<string, unknown>
    for (const k of ['message', 'msg', 'detail', 'error', 'reason'] as const) {
      const inner = formatErrorValue(o[k])
      if (inner) return inner
    }
    try { return JSON.stringify(o) } catch { return '' }
  }
  return ''
}

export function extractH3Error(raw: unknown, fallback = ''): string {
  if (!raw || typeof raw !== 'object') return formatErrorValue(raw) || fallback
  const obj = raw as Record<string, unknown>
  for (const k of ['error', 'errors', 'detail', 'fail_reason', 'message'] as const) {
    const formatted = formatErrorValue(obj[k])
    if (formatted) return formatted
  }
  return fallback
}

export function extractH3VideoUrl(raw: unknown): string {
  if (typeof raw === 'string') return raw.trim()
  if (!raw || typeof raw !== 'object') return ''
  const obj = raw as Record<string, unknown>
  const meta = obj.metadata && typeof obj.metadata === 'object' ? (obj.metadata as Record<string, unknown>) : undefined
  const res = obj.result && typeof obj.result === 'object' ? (obj.result as Record<string, unknown>) : undefined
  for (const cand of [obj.video_url, obj.url, meta?.url, res?.video_url, res?.url]) {
    const s = String(cand || '').trim()
    if (s) return s
  }
  return ''
}

export function h3VideoDownload(
  base: string,
  id: string,
  rawPayloadOrUrl?: unknown,
) {
  const cleanBase = base.replace(/\/+$/, '')
  const expected = '/v1/videos/' + encodeURIComponent(id) + '/content'
  const rawUrl = extractH3VideoUrl(rawPayloadOrUrl)
  if (!rawUrl) {
    return { url: cleanBase + expected, authenticate: true }
  }
  if (rawUrl.startsWith('/')) {
    if (rawUrl === expected || rawUrl.startsWith(expected + '?')) {
      return { url: cleanBase + rawUrl, authenticate: true }
    }
    return happywanDownload(cleanBase, id, rawUrl)
  }
  return happywanDownload(cleanBase, id, rawUrl)
}
