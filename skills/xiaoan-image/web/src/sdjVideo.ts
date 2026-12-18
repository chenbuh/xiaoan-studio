import { BUILTIN_VIDEO_SPECS, GEMINI_OMNI, JSON_VIDEO_MODELS, KLING_PREVIEW, isJsonVideoModel, publicImageHost, supportsVideoDraft, usesFixedVideoSpecs, videoModelSpec } from './imageModels'

const SDJ_RATIOS = ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'] as const

type SdjRule = {
  resolutions: readonly string[]
  minSeconds: number
  maxSeconds: number
  minSecondsWithVideo: number
  maxImages: number
  maxVideos: number
  maxAudios: number
  modes: readonly string[]
  supportsDraft: boolean
}

const SDJ_RULES: Record<string, SdjRule> = {
  'sdj-2.0': {
    resolutions: ['480p', '720p', '1080p', '4k'],
    minSeconds: 4, maxSeconds: 15, minSecondsWithVideo: 4,
    maxImages: 9, maxVideos: 3, maxAudios: 3,
    modes: ['generate'], supportsDraft: false,
  },
  'sdj-2.0-fast': {
    resolutions: ['480p', '720p'],
    minSeconds: 4, maxSeconds: 15, minSecondsWithVideo: 4,
    maxImages: 9, maxVideos: 3, maxAudios: 3,
    modes: ['generate'], supportsDraft: false,
  },
  'sdj-2.0-mini': {
    resolutions: ['480p', '720p'],
    minSeconds: 4, maxSeconds: 15, minSecondsWithVideo: 5,
    maxImages: 9, maxVideos: 3, maxAudios: 3,
    modes: ['generate'], supportsDraft: false,
  },
  'sdj-2.5': {
    resolutions: ['480p', '720p', '1080p', '4k'],
    minSeconds: 4, maxSeconds: 30, minSecondsWithVideo: 4,
    maxImages: 30, maxVideos: 10, maxAudios: 10,
    modes: ['generate', 'reference', 'edit', 'extend'], supportsDraft: true,
  },
  'sdj-2.5-flash': {
    resolutions: ['480p', '720p'],
    minSeconds: 4, maxSeconds: 30, minSecondsWithVideo: 4,
    maxImages: 30, maxVideos: 5, maxAudios: 10,
    modes: ['generate'], supportsDraft: false,
  },
}

for (const model of JSON_VIDEO_MODELS.filter(usesFixedVideoSpecs)) {
  const spec = videoModelSpec(model)
  SDJ_RULES[model] = {
    resolutions: spec.resolutions,
    minSeconds: spec.min_seconds, maxSeconds: spec.max_seconds, minSecondsWithVideo: spec.min_seconds,
    maxImages: spec.max_reference_images ?? 0, maxVideos: spec.max_reference_videos ?? 0,
    maxAudios: spec.max_reference_audios ?? 0,
    modes: spec.modes, supportsDraft: supportsVideoDraft(model),
  }
}

const FIRST_FRAME_ALIASES = ['first_frame', 'first_image', 'start_frame', 'image'] as const
const LAST_FRAME_ALIASES = ['last_frame', 'last_image', 'end_frame'] as const
const REF_IMAGE_ALIASES = ['reference_images', 'referenceImages'] as const
const REF_VIDEO_ALIASES = ['reference_videos', 'referenceVideos'] as const
const REF_AUDIO_ALIASES = ['reference_audios', 'referenceAudios'] as const
const SHORTCUT_MEDIA_KEYS = [
  ...FIRST_FRAME_ALIASES,
  ...LAST_FRAME_ALIASES,
  ...REF_IMAGE_ALIASES,
  ...REF_VIDEO_ALIASES,
  ...REF_AUDIO_ALIASES,
] as const

function firstPresent(payload: Record<string, any>, keys: readonly string[]): unknown {
  for (const key of keys) {
    if (key in payload && payload[key] !== undefined && payload[key] !== null) {
      const val = payload[key]
      if (typeof val === 'string' && !val.trim()) continue
      if (Array.isArray(val) && !val.length) continue
      return val
    }
  }
  return undefined
}

function hasAnyPresent(payload: Record<string, any>, keys: readonly string[]): boolean {
  return firstPresent(payload, keys) !== undefined
}

function publicMediaUrl(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) throw new Error('参考素材地址为空')
  const raw = value.trim()
  if (raw.toLowerCase().startsWith('data:')) {
    throw new Error('xiaoan-sdj 参考素材仅支持可匿名下载的公网 HTTP(S) 直链')
  }
  try {
    const url = new URL(raw)
    if (['https:', 'http:'].includes(url.protocol) && publicImageHost(url.hostname) && !url.username && !url.password) {
      return raw
    }
  } catch {}
  throw new Error('xiaoan-sdj 参考素材须使用可匿名下载的公网 HTTP(S) 直链')
}

function mediaList(value: unknown, kindLabel: string): string[] {
  if (value == null) return []
  if (!Array.isArray(value)) throw new Error(`${kindLabel}须为链接数组`)
  return value.map((item) => publicMediaUrl(item))
}

function resolutionTier(raw: string): string {
  const low = raw.trim().toLowerCase()
  if (['480p', '720p', '1080p', '4k'].includes(low)) return low
  const dims = /^([1-9]\d{1,4})[xX×]([1-9]\d{1,4})$/.exec(low)
  if (!dims) throw new Error('分辨率须为 480p、720p、1080p、4k 或 宽x高 像素（如 1280x720）')
  const height = Number(dims[2])
  if (height <= 480) return '480p'
  if (height <= 720) return '720p'
  if (height <= 1080) return '1080p'
  return '4k'
}

function extractContentMediaUrl(entry: Record<string, any>, field: string): string {
  const nested = entry[field]
  if (nested && typeof nested === 'object' && nested.url !== undefined) {
    return publicMediaUrl(nested.url)
  }
  if (typeof nested === 'string') {
    return publicMediaUrl(nested)
  }
  if (entry.url !== undefined) {
    return publicMediaUrl(entry.url)
  }
  throw new Error(`content 中 ${field} 缺少有效的 url 字段`)
}

function extractDraftTaskId(entry: Record<string, any>): string {
  const raw = entry.draft_task
  if (raw && typeof raw === 'object') {
    return String(raw.id || raw.task_id || '').trim()
  }
  if (typeof raw === 'string') return raw.trim()
  return String(entry.draft_task_id || entry.id || '').trim()
}

function validateUpgradeRequest(
  model: string,
  rules: SdjRule,
  resolution: string,
  tier: string,
  draftTaskId: string,
  payload: Record<string, any>,
  normalizedContent?: Record<string, any>[],
) {
  if (!rules.supportsDraft) throw new Error(`${model} 不支持样片升级，请使用 sdj-2.5`)
  if (!/^[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,119}$/.test(draftTaskId)) throw new Error('样片任务 ID 格式无效')
  if (model === KLING_PREVIEW && tier !== '1080p') throw new Error('Kling 样片只能升级为 1080p')
  if (tier !== '1080p' && tier !== '4k') throw new Error('样片升级正片仅支持 1080p 或 4k 分辨率')
  if (payload.draft) throw new Error('样片升级请求不能同时开启生成样片')
  const rawTaskMode = String(payload.task_mode || '').trim().toLowerCase()
  if (String(payload.omni_reference_task_type || '').trim() || (rawTaskMode && rawTaskMode !== 'generate')) {
    throw new Error('样片升级请求不能传 omni_reference_task_type')
  }
  const rawRatio = String(payload.ratio || payload.aspect_ratio || '').trim()
  if (rawRatio && rawRatio.toLowerCase() !== 'auto') {
    throw new Error('样片升级请求会继承样片画幅，不能传入 ratio')
  }
  if (!normalizedContent && Array.isArray(payload.content) && payload.content.length) {
    throw new Error('样片升级请求不能同时传入 draft_task_id 与 content')
  }
  if (
    String(payload.prompt || '').trim()
    || hasAnyPresent(payload, SHORTCUT_MEDIA_KEYS)
    || payload.duration !== undefined && payload.duration !== null
    || payload.seconds !== undefined && payload.seconds !== null
    || (payload.frames !== undefined && payload.frames !== null && String(payload.frames).trim() !== '')
    || firstPresent(payload, ['generate_audio', 'generateAudio', 'audio']) !== undefined
  ) {
    throw new Error('样片升级请求会继承样片参数，不能同时传入提示词、素材、时长、画幅或音频开关')
  }
  if (normalizedContent) {
    return { model, content: normalizedContent, resolution }
  }
  return { model, draft_task_id: draftTaskId, resolution }
}

export function sdjVideoBody(modelInput: string, payload: Record<string, any>) {
  const model = String(modelInput || payload.model || '').trim().toLowerCase()
  if (!isJsonVideoModel(model) || !(model in SDJ_RULES)) throw new Error(`不支持的 xiaoan-sdj 模型：${modelInput}`)
  const rules = SDJ_RULES[model]!

  for (const forbidden of ['callback_url', 'metadata', 'extra', 'tools', 'size']) {
    const val = payload[forbidden]
    if (val !== undefined && val !== null && val !== '' && (!Array.isArray(val) || val.length) && (typeof val !== 'object' || Object.keys(val).length)) {
      throw new Error(`xiaoan-sdj 接口不开放 ${forbidden} 字段`)
    }
  }

  const fixed = usesFixedVideoSpecs(model)
  const defaultRes = model === KLING_PREVIEW ? (payload.draft ? '480p' : '1080p') : '720p'
  const rawRes = String(payload.resolution || defaultRes).trim()
  const tier = fixed ? rawRes.toLowerCase() : resolutionTier(rawRes)
  if (!rules.resolutions.includes(tier)) {
    throw new Error(`${model} 支持的分辨率为 ${rules.resolutions.join('、')}`)
  }
  const resolution = ['480p', '720p', '1080p', '4k'].includes(rawRes.toLowerCase()) ? tier : rawRes.toLowerCase()

  const rawOmni = String(payload.omni_reference_task_type || '').trim()
  if (fixed) {
    const unsupported = ['seed', 'frames', 'fps', 'camera_fixed', 'prompt_extend', 'service_tier',
      'execution_expires_after', 'priority', 'output_format', 'video_format']
    if (model !== GEMINI_OMNI) unsupported.push('negative_prompt')
    if (model !== KLING_PREVIEW) unsupported.push('generate_audio', 'generateAudio', 'audio', 'return_last_frame', 'watermark')
    for (const field of unsupported) {
      if (firstPresent(payload, [field]) !== undefined) throw new Error(`${model} 不支持 ${field}`)
    }
    if (model === GEMINI_OMNI && payload.content?.length) throw new Error('Gemini Omni 请使用提示词与首帧或参考图')
    if (model === 'sdj-2.6-flash' && rawOmni && !['reference', 'edit', 'extend'].includes(rawOmni)) {
      throw new Error('Flash 只支持 reference、edit、extend')
    }
  }
  if (rawOmni && model !== 'sdj-2.5' && model !== 'sdj-2.6-flash') {
    throw new Error(`${model} 不支持 omni_reference_task_type 参数`)
  }

  const rawContent = payload.content
  const hasContent = rawContent !== undefined && rawContent !== null && (!Array.isArray(rawContent) || rawContent.length > 0)

  const draftTaskId = String(payload.draft_task_id || '').trim()
  if (draftTaskId) {
    return validateUpgradeRequest(model, rules, resolution, tier, draftTaskId, payload)
  }

  const images: string[] = []
  const videos: string[] = []
  const audios: string[] = []
  let firstFrame = ''
  let lastFrame = ''
  let prompt = ''
  const normalizedContent: Record<string, any>[] = []

  if (hasContent) {
    if (!Array.isArray(rawContent)) throw new Error('content 须为对象数组')
    if (typeof payload.prompt === 'string' && payload.prompt.trim()) {
      throw new Error('prompt 与 content 不能同时传入')
    }
    if (hasAnyPresent(payload, SHORTCUT_MEDIA_KEYS)) {
      throw new Error('同一份素材不要同时使用 content 与快捷字段')
    }
    const draftItems: Record<string, any>[] = []
    const textParts: string[] = []
    for (const entry of rawContent) {
      if (!entry || typeof entry !== 'object') throw new Error('content 数组元素须为 JSON 对象')
      const itemType = String(entry.type || '').trim()
      if (itemType === 'draft_task') {
        const dtId = extractDraftTaskId(entry)
        if (!dtId) throw new Error('content 中 draft_task 缺少有效的任务 ID')
        draftItems.push({ type: 'draft_task', draft_task: { id: dtId } })
      } else if (itemType === 'text') {
        const txt = typeof entry.text === 'string' ? entry.text.trim() : ''
        if (!txt) throw new Error('content 中 text 元素不能为空')
        textParts.push(txt)
        normalizedContent.push({ type: 'text', text: txt })
      } else if (itemType === 'image_url') {
        const url = extractContentMediaUrl(entry, 'image_url')
        const rawRole = String(entry.role || 'reference_image').trim()
        if (rawRole === 'first_frame') {
          if (firstFrame) throw new Error('首帧图片最多只能传入 1 张')
          firstFrame = url
          normalizedContent.push({ type: 'image_url', role: 'first_frame', image_url: { url } })
        } else if (rawRole === 'last_frame') {
          if (lastFrame) throw new Error('尾帧图片最多只能传入 1 张')
          lastFrame = url
          normalizedContent.push({ type: 'image_url', role: 'last_frame', image_url: { url } })
        } else if (rawRole === 'reference_image' || !rawRole) {
          images.push(url)
          normalizedContent.push({ type: 'image_url', role: 'reference_image', image_url: { url } })
        } else {
          throw new Error(`不支持的 image_url role：${rawRole}`)
        }
      } else if (itemType === 'video_url') {
        const url = extractContentMediaUrl(entry, 'video_url')
        const rawRole = String(entry.role || 'reference_video').trim()
        if (rawRole && rawRole !== 'reference_video') throw new Error(`不支持的 video_url role：${rawRole}`)
        videos.push(url)
        normalizedContent.push({ type: 'video_url', role: 'reference_video', video_url: { url } })
      } else if (itemType === 'audio_url') {
        const url = extractContentMediaUrl(entry, 'audio_url')
        const rawRole = String(entry.role || 'reference_audio').trim()
        if (rawRole && rawRole !== 'reference_audio') throw new Error(`不支持的 audio_url role：${rawRole}`)
        audios.push(url)
        normalizedContent.push({ type: 'audio_url', role: 'reference_audio', audio_url: { url } })
      } else {
        throw new Error(`content 不支持的元素类型：${itemType}`)
      }
    }
    if (draftItems.length) {
      if (rawContent.length !== 1) throw new Error('draft_task 样片升级请求不能与其他 content 元素混传')
      return validateUpgradeRequest(
        model,
        rules,
        resolution,
        tier,
        draftItems[0]!.draft_task.id,
        payload,
        draftItems,
      )
    }
    prompt = textParts.join('\n').trim()
    if (!prompt || [...prompt].length > 20000) {
      throw new Error('xiaoan-sdj content 中需要 1 至 20,000 字符的 text 描述')
    }
  } else {
    prompt = typeof payload.prompt === 'string' ? payload.prompt.trim() : ''
    if (!prompt || [...prompt].length > 20000) throw new Error('xiaoan-sdj 需要 1 至 20,000 字符的提示词')

    images.push(...mediaList(firstPresent(payload, REF_IMAGE_ALIASES), '参考图'))
    videos.push(...mediaList(firstPresent(payload, REF_VIDEO_ALIASES), '参考视频'))
    audios.push(...mediaList(firstPresent(payload, REF_AUDIO_ALIASES), '参考音频'))
    const rawFirst = firstPresent(payload, FIRST_FRAME_ALIASES)
    const rawLast = firstPresent(payload, LAST_FRAME_ALIASES)
    firstFrame = rawFirst ? publicMediaUrl(rawFirst) : ''
    lastFrame = rawLast ? publicMediaUrl(rawLast) : ''
  }

  const draft = payload.draft === true
  if (payload.draft !== undefined && payload.draft !== null && typeof payload.draft !== 'boolean') {
    throw new Error('draft 须为布尔值')
  }
  if (draft) {
    if (!rules.supportsDraft) throw new Error(`${model} 不支持生成样片，请使用 sdj-2.5`)
    if (tier !== '480p') throw new Error(`${model} 生成样片必须选择 480p 分辨率`)
  }

  const hasDuration = payload.duration !== undefined && payload.duration !== null || payload.seconds !== undefined && payload.seconds !== null
  const hasFrames = payload.frames !== undefined && payload.frames !== null && String(payload.frames).trim() !== ''
  if (hasDuration && hasFrames) throw new Error('frames 与 duration 不能同时传入')

  let mode = String(payload.task_mode || rawOmni || 'generate').trim().toLowerCase()
  if (mode === 'auto') mode = 'generate'
  if (!rules.modes.includes(mode)) throw new Error(`${model} 不支持 ${mode} 任务模式`)

  if (model === KLING_PREVIEW && tier === '480p' && !draft) throw new Error('Kling 480p 仅用于样片')
  if (model === GEMINI_OMNI && lastFrame) throw new Error('Gemini Omni 不支持尾帧')
  if (fixed && firstFrame && (videos.length || audios.length)) throw new Error('首尾帧和参考素材不能混用')
  if (model === 'sdj-2.6-flash' && mode !== 'generate' && !(images.length || videos.length || audios.length)) {
    throw new Error('参考、编辑或延长需要参考素材')
  }
  const allUrls = [...images, ...videos, ...audios, ...(firstFrame ? [firstFrame] : []), ...(lastFrame ? [lastFrame] : [])]
  if (new Set(allUrls).size !== allUrls.length) throw new Error('同一请求内不能重复提交相同的素材链接')
  if (lastFrame && !firstFrame) throw new Error('提供尾帧时必须同时提供首帧')
  if ((firstFrame || lastFrame) && images.length) throw new Error('首帧 / 首尾帧模式不能与参考图混用')

  const ratioRaw = String(payload.ratio || payload.aspect_ratio || (fixed ? '16:9' : '')).trim()
  if (fixed && !videoModelSpec(model).ratios.includes(ratioRaw)) throw new Error(`${model} 不支持画幅 ${ratioRaw}`)
  const ratio = ratioRaw.toLowerCase() === 'auto' ? '' : ratioRaw
  if (ratio === 'adaptive') throw new Error('xiaoan-sdj 不支持 adaptive 画幅，请选择固定画幅')
  if (ratio && !(SDJ_RATIOS as readonly string[]).includes(ratio)) {
    throw new Error(`xiaoan-sdj 支持的画幅为 ${SDJ_RATIOS.join('、')}`)
  }
  if (!ratio && (firstFrame || lastFrame)) throw new Error('首帧 / 首尾帧模式必须显式选择画幅')

  const [imgLimit, vidLimit, audLimit] = model === 'sdj-2.5-flash'
    ? (videos.length ? [10, 5, 5] : [30, 0, 10])
    : [rules.maxImages, rules.maxVideos, rules.maxAudios]

  if (images.length > imgLimit) throw new Error(`${model} 当前模式最多支持 ${imgLimit} 张参考图`)
  if (videos.length > vidLimit) throw new Error(`${model} 当前模式最多支持 ${vidLimit} 段参考视频`)
  if (audios.length > audLimit) throw new Error(`${model} 当前模式最多支持 ${audLimit} 段参考音频`)
  if (['edit', 'extend'].includes(mode) && !videos.length) throw new Error(`${model} 视频编辑或延长模式需要至少 1 段参考视频`)

  const body: Record<string, any> = {
    model,
    ...(hasContent ? { content: normalizedContent } : { prompt }),
    resolution,
    ...(ratio ? { ratio } : {}),
    ...(draft ? { draft: true } : {}),
    ...(model === 'sdj-2.5' ? { omni_reference_task_type: mode === 'generate' ? 'auto' : mode } : {}),
  }

  if (hasFrames) {
    const frames = Number(payload.frames)
    if (!Number.isInteger(frames) || frames <= 0) throw new Error('frames 须为正整数')
    body.frames = frames
  } else {
    const duration = Number(payload.duration ?? payload.seconds ?? 5)
    const minSec = videos.length ? rules.minSecondsWithVideo : rules.minSeconds
    if (!Number.isInteger(duration) || duration < minSec || duration > rules.maxSeconds) {
      if (model === 'sdj-2.0-mini' && videos.length && duration === 4) {
        throw new Error('sdj-2.0-mini 携带参考视频时时长须为 5 至 15 秒')
      }
      throw new Error(`${model} 视频时长须为 ${minSec} 至 ${rules.maxSeconds} 秒的整数`)
    }
    body.duration = duration
  }

  if (!hasContent) {
    if (images.length) body.reference_images = images
    if (videos.length) body.reference_videos = videos
    if (audios.length) body.reference_audios = audios
    if (firstFrame) body.first_frame = firstFrame
    if (lastFrame) body.last_frame = lastFrame
  }

  const genAudio = firstPresent(payload, ['generate_audio', 'generateAudio', 'audio'])
  if (genAudio !== undefined) {
    if (typeof genAudio !== 'boolean') throw new Error('generate_audio 须为布尔值')
    body.generate_audio = genAudio
  }

  for (const flag of ['return_last_frame', 'watermark', 'camera_fixed', 'prompt_extend']) {
    if (payload[flag] !== undefined && payload[flag] !== null && payload[flag] !== '') {
      if (typeof payload[flag] !== 'boolean') throw new Error(`${flag} 须为布尔值`)
      body[flag] = payload[flag]
    }
  }
  if (payload.seed !== undefined && payload.seed !== null && String(payload.seed).trim() !== '') {
    const seed = Number(payload.seed)
    if (!Number.isSafeInteger(seed)) throw new Error('随机种子须为整数')
    body.seed = seed
  }
  if (payload.negative_prompt !== undefined && payload.negative_prompt !== null && String(payload.negative_prompt).trim() !== '') {
    const neg = String(payload.negative_prompt).trim()
    if ([...neg].length > 2000) throw new Error('反向提示词最多 2000 字符')
    body.negative_prompt = neg
  }
  for (const [intField, low, high, label] of [
    ['fps', 1, 120, '帧率须为 1 至 120 的整数'],
    ['execution_expires_after', 1, 86400, '超时秒数须为 1 至 86400 的整数'],
    ['priority', 0, 1000, '优先级须为 0 至 1000 的整数'],
  ] as const) {
    if (payload[intField] !== undefined && payload[intField] !== null && String(payload[intField]).trim() !== '') {
      const val = Number(payload[intField])
      if (!Number.isInteger(val) || val < low || val > high) throw new Error(label)
      body[intField] = val
    }
  }
  if (payload.service_tier !== undefined && payload.service_tier !== null && String(payload.service_tier).trim() !== '') {
    const tierVal = String(payload.service_tier).trim()
    if (tierVal.length > 32) throw new Error('service_tier 最多 32 字符')
    body.service_tier = tierVal
  }
  const rawFmt = firstPresent(payload, ['output_format', 'video_format'])
  if (rawFmt !== undefined && String(rawFmt).trim() !== '') {
    const fmt = String(rawFmt).trim().toLowerCase()
    if (fmt !== 'mp4') throw new Error('output_format 目前仅支持 mp4')
    body.output_format = fmt
  }

  if (model === GEMINI_OMNI) {
    body.seconds = body.duration
    body.aspect_ratio = body.ratio
    if (firstFrame) body.input_reference = firstFrame
    delete body.duration
    delete body.ratio
    delete body.first_frame
  } else if (model === 'sdj-2.6' || model === 'sdj-2.6-flash') {
    if (mode !== 'generate') body.omni_reference_task_type = mode
    if (!hasContent) {
      body.content = [{ type: 'text', text: body.prompt }]
      delete body.prompt
      for (const [field, kind] of [
        ['first_frame', 'image'], ['last_frame', 'image'], ['reference_images', 'image'],
        ['reference_videos', 'video'], ['reference_audios', 'audio'],
      ] as const) {
        if (!body[field]) continue
        const type = kind + '_url'
        for (const url of [body[field]].flat()) body.content.push({ type, role: field.replace(/s$/, ''), [type]: { url } })
        delete body[field]
      }
    }
  }
  return body
}

export function extractSdjVideoUrl(stateOrLink: unknown): string {
  if (typeof stateOrLink === 'string') return stateOrLink.trim()
  if (stateOrLink && typeof stateOrLink === 'object') {
    const obj = stateOrLink as Record<string, any>
    for (const key of ['video_url', 'url'] as const) {
      if (typeof obj[key] === 'string' && obj[key].trim()) {
        return obj[key].trim()
      }
    }
  }
  return ''
}

export function sdjVideoDownload(base: string, taskId: string, stateOrLink: unknown) {
  const cleanBase = base.replace(/\/+$/, '')
  const expected = '/v1/videos/' + encodeURIComponent(taskId) + '/content'
  const fallbackContentUrl = cleanBase + expected
  const link = extractSdjVideoUrl(stateOrLink) || expected
  if (/[\\\s\u0000-\u001f]/.test(link)) throw new Error('xiaoan-sdj 成片下载地址无效')
  if (link === expected || link.startsWith(expected + '?')) {
    return { url: cleanBase + link, authenticate: true, fallbackContentUrl: '' }
  }
  if (!link.startsWith('https://')) throw new Error('xiaoan-sdj 成片地址与任务不符')
  const parsed = new URL(link)
  if (parsed.username || parsed.password || parsed.hash) throw new Error('xiaoan-sdj 成片下载地址无效')
  const sameContent = !cleanBase.startsWith('/') && parsed.origin + parsed.pathname === fallbackContentUrl
  if (sameContent) {
    return { url: link, authenticate: true, fallbackContentUrl: '' }
  }
  return { url: link, authenticate: false, fallbackContentUrl }
}

export { BUILTIN_VIDEO_SPECS }
