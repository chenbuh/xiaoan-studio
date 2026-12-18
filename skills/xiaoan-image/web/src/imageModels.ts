import { geminiSupports8k } from './imageSizes'

export type ImageModelProtocol = 'seedream' | 'openai' | 'gemini'
export type ImageQuality = 'auto' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
export type OpenAiBackground = 'auto' | 'transparent' | 'opaque'
export type OpenAiOutputFormat = 'auto' | 'png' | 'jpeg' | 'webp' | 'gif' | 'svg'
export type ModelKind = 'image' | 'video' | 'chat'

export type VideoModelSpec = {
  label: string
  resolutions: string[]
  ratios: string[]
  min_seconds: number
  max_seconds: number
  default_seconds: number
  modes: string[]
  supports_reference_images: boolean
  max_reference_images?: number
  supports_reference_videos?: boolean
  max_reference_videos?: number
  supports_reference_audios?: boolean
  max_reference_audios?: number
  max_total_references?: number
  supports_last_frame?: boolean
  supports_style?: boolean
  supports_seed?: boolean
  supports_use_context_ir?: boolean
  context_ir_max_seconds?: number
  supports_mute_audio?: boolean
  supports_aigc_watermark?: boolean
  billing?: 'per_second' | 'per_request'
}

export type CatalogModelEntry = {
  id: string
  kind: ModelKind
  protocol: string
  groups: string[]
  endpoints: string[]
  tags: string[]
  description: string
  video_spec?: VideoModelSpec
  quota_type?: number
  model_price?: number
  model_ratio?: number
  completion_ratio?: number
  billing_mode?: string
  billing_expr?: string
  billing_plugin_variants?: Array<{
    plugin_key?: string
    plugin_name?: string
    billing_mode?: string
    billing_expr?: string
  }>
}

const MODEL_ID_PATTERN = /^[a-z0-9][a-z0-9._-]{0,119}$/
export const SEEDREAM_MODELS = ['seedream-5.0-flash', 'seedream-5.0-lite', 'seedream-5.0-pro', 'seedream-5.5'] as const
const GPT_MODELS = ['gpt-image-2', 'gpt-image-2.5-flare', 'gpt-image-2.5-sunburst', 'gpt-image-2.6-flare', 'gpt-image-2.6-sunburst'] as const
const GEMINI_MODELS = ['gemini-3.1-flash-lite-image', 'gemini-nano-banana-2.1', 'gemini-3-pro-image-preview', 'gemini-nano-banana-3'] as const
export const IMAGE_MODELS = [...SEEDREAM_MODELS, ...GPT_MODELS.map((id) => `[官渠]${id}` as const), ...GPT_MODELS, ...GEMINI_MODELS] as const
export const DEFAULT_IMAGE_MODEL = 'seedream-5.5'
export const SDJ_VIDEO_MODELS = ['sdj-2.0', 'sdj-2.0-fast', 'sdj-2.0-mini', 'sdj-2.5', 'sdj-2.5-flash', 'sdj-2.6-flash', 'sdj-2.6'] as const
export const KLING_PREVIEW = 'kling-4.5-preview'
export const GEMINI_OMNI = 'gemini-omni-1.2-flash'
export const JSON_VIDEO_MODELS = [...SDJ_VIDEO_MODELS, KLING_PREVIEW, GEMINI_OMNI] as const

export function isJsonVideoModel(value: unknown): boolean {
  const id = String(value || '').trim().toLowerCase()
  return JSON_VIDEO_MODELS.some((m) => m === id)
}

export function supportsVideoDraft(value: unknown): boolean {
  const id = String(value || '').trim().toLowerCase()
  return id === 'sdj-2.5' || id === KLING_PREVIEW
}

export function usesFixedVideoSpecs(value: unknown): boolean {
  const id = String(value || '').trim().toLowerCase()
  return id === KLING_PREVIEW || id === GEMINI_OMNI || id === 'sdj-2.6' || id === 'sdj-2.6-flash'
}
export const H3_VIDEO_MODELS = ['MiniMax-H3'] as const

export function isSdjVideoModel(value: unknown): boolean {
  const model = String(value || '').trim().toLocaleLowerCase()
  return SDJ_VIDEO_MODELS.some((m) => m === model)
}

export function isH3VideoModel(value: unknown): boolean {
  return String(value || '').trim().toLocaleLowerCase() === 'minimax-h3'
}

export function isSeedreamModel(value: unknown): value is typeof SEEDREAM_MODELS[number] {
  return SEEDREAM_MODELS.some((model) => model === value)
}

export function isImageModel(value: unknown): value is typeof IMAGE_MODELS[number] {
  return IMAGE_MODELS.some((model) => model === value)
}

export function baseOpenAiImageModel(value: unknown): string {
  const model = String(value || '').trim().toLocaleLowerCase()
  return model.startsWith('[官渠]') ? model.slice(4) : model
}

export function isGptImageModel(value: unknown): boolean {
  return imageModelProtocol(value) === 'openai'
}

export function isGptImage26Model(value: unknown): boolean {
  return isGptImageModel(value) && baseOpenAiImageModel(value).startsWith('gpt-image-2.6')
}

export function openAiQualityOptions(value: unknown): readonly ImageQuality[] {
  if (!isGptImageModel(value)) return []
  return baseOpenAiImageModel(value) === 'gpt-image-2'
    ? ['auto', 'low', 'medium', 'high']
    : ['auto', 'low', 'medium', 'high', 'xhigh', 'max']
}

export function openAiOutputFormatOptions(value: unknown): readonly OpenAiOutputFormat[] {
  if (!isGptImageModel(value)) return []
  return isGptImage26Model(value)
    ? ['auto', 'png', 'jpeg', 'webp', 'gif', 'svg']
    : ['auto', 'png', 'jpeg', 'webp']
}

export function supportsTransparentBackground(value: unknown): boolean {
  return isGptImageModel(value)
}

export function validateOpenAiSize(value: unknown): string {
  const raw = String(value ?? 'auto').trim()
  if (!raw || raw.toLowerCase() === 'auto') return 'auto'
  const dims = /^(\d+)\s*[xX×]\s*(\d+)$/.exec(raw)
  if (!dims) throw new Error('OpenAI 尺寸须为 auto 或宽x高像素（如 1024x1024、1280x720）')
  const width = Number(dims[1])
  const height = Number(dims[2])
  if (width <= 0 || height <= 0) throw new Error('宽高须为正整数')
  if (width % 16 !== 0 || height % 16 !== 0) {
    throw new Error('OpenAI 自定义尺寸的宽和高都必须为 16 的倍数')
  }
  if (Math.max(width, height) > 3840) {
    throw new Error('OpenAI 自定义尺寸单边不能超过 3840 像素')
  }
  const pixels = width * height
  if (pixels < 655_360 || pixels > 8_294_400) {
    throw new Error('OpenAI 自定义尺寸总像素须在 655,360 至 8,294,400 之间')
  }
  if (width > height * 3 || height > width * 3) {
    throw new Error('OpenAI 自定义尺寸宽高比须在 1:3 至 3:1 之间')
  }
  return `${width}x${height}`
}

export function validateGeminiSize(value: unknown, model?: unknown): string {
  const raw = String(value ?? 'auto').trim()
  if (!raw || raw.toLowerCase() === 'auto') return 'auto'
  const supports8k = geminiSupports8k(model)
  const allowedTiers = supports8k ? ['1K', '2K', '4K', '8K'] : ['1K', '2K', '4K']
  const maxEdge = supports8k ? 16384 : 8192
  const upper = raw.toUpperCase()
  if (allowedTiers.includes(upper)) return upper
  const dims = /^(\d+)\s*[xX×]\s*(\d+)$/.exec(raw)
  if (dims) {
    const width = Number(dims[1])
    const height = Number(dims[2])
    if (width >= 64 && width <= maxEdge && height >= 64 && height <= maxEdge && width <= height * 8 && height <= width * 8) {
      return `${width}x${height}`
    }
    throw new Error(`Gemini 自定义尺寸宽高须在 64–${maxEdge} 像素且比例在 1:8–8:1 之间`)
  }
  throw new Error(`Gemini 尺寸须为 auto、${allowedTiers.join('、')} 或宽x高像素（如 1920x1080）`)
}

export function imageSizeOptionsForModel(model: unknown): readonly string[] {
  if (isSeedreamModel(model)) return seedreamResolutions(model)
  if (imageModelProtocol(model) === 'gemini') {
    return geminiSupports8k(model) ? ['auto', '1K', '2K', '4K', '8K'] : ['auto', '1K', '2K', '4K']
  }
  return ['auto', '1024x1024', '1536x1024', '1024x1536']
}

export function imageSize(model: unknown, value: unknown, layer = false): string {
  if (isSeedreamModel(model)) return seedreamSize(model, value, layer)
  if (!isImageModel(model)) throw new Error('该模型不支持所选尺寸')
  if (imageModelProtocol(model) === 'openai') return validateOpenAiSize(value)
  if (imageModelProtocol(model) === 'gemini') return validateGeminiSize(value, model)
  const choices = imageSizeOptionsForModel(model)
  const size = String(value || 'auto').trim()
  const match = choices.find((choice) => choice.toLowerCase() === size.toLowerCase())
  if (!match) throw new Error('该模型不支持所选尺寸')
  return match
}

export function seedreamResolutions(model: unknown): readonly string[] {
  return model === 'seedream-5.0-lite' ? ['2K', '3K', '4K'] : ['1K', '1.5K', '2K']
}

export function seedreamSize(model: unknown, value: unknown, layer = false): string {
  if (!isSeedreamModel(model)) throw new Error('请选择支持的 Seedream 生图模型')
  const presets = seedreamResolutions(model)
  const size = String(value ?? '').trim()
  if (!size) return presets[0]!
  if (presets.includes(size.toUpperCase())) return size.toUpperCase()
  if (layer && model === 'seedream-5.5') {
    if (size.toLowerCase() === 'auto') return 'auto'
    throw new Error('Seedream 5.5 拆层尺寸支持 auto、1K、1.5K、2K')
  }
  const dims = /^(\d+)\s*[xX×]\s*(\d+)$/.exec(size)
  if (!dims) throw new Error('尺寸须为模型支持的档位或宽x高')
  const width = Number(dims[1]), height = Number(dims[2])
  const [min, max] = model === 'seedream-5.0-lite' ? [3686400, 16777216] : [921600, 4624220]
  if (!(width * height >= min! && width * height <= max!)) throw new Error('自定义尺寸超出该模型支持的总像素范围')
  if (width > height * 16 || height > width * 16) throw new Error('宽高比须在 1:16 至 16:1 之间')
  return String(width) + 'x' + height
}

export function publicImageHost(host: string): boolean {
  host = host.toLowerCase().replace(/\.$/, '')
  if (host.startsWith('[')) {
    // Public IPv6 unicast addresses are in 2000::/3.
    return /^\[[23][0-9a-f]{3}:/.test(host) && !host.startsWith('[2001:db8:')
  }
  if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) {
    const [a, b] = host.split('.').map(Number)
    return !(a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127)
      || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
      || (a === 198 && (b === 18 || b === 19)))
  }
  return host.includes('.') && !/\.(localhost|local|internal|lan|home)$/.test(host)
}

const DATA_IMAGE_URL_RE = /^data:image\/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=\r\n]+$/i

export function isDataImageUrl(value: unknown): boolean {
  return typeof value === 'string' && DATA_IMAGE_URL_RE.test(value.trim())
}

export function imageReferences(input: unknown, allowDataUrl = false): string[] {
  if (input == null) return []
  if (!Array.isArray(input) || input.length > 14) throw new Error('参考图须为最多 14 张图片组成的数组')
  return input.map((value, i) => {
    if (typeof value === 'string') {
      const trimmed = value.trim()
      if (allowDataUrl && isDataImageUrl(trimmed)) return trimmed
      try {
        const url = new URL(trimmed)
        if (/^https?:$/.test(url.protocol) && !url.username && !url.password && publicImageHost(url.hostname)) return trimmed
      } catch {}
    }
    throw new Error(
      allowDataUrl
        ? '第 ' + (i + 1) + ' 张参考图须为公开 HTTP(S) 图片链接或本地 PNG/JPEG/WebP 图片'
        : '第 ' + (i + 1) + ' 张参考图须使用可匿名下载的公网 HTTP(S) 图片链接',
    )
  })
}

export function seedreamReferences(input: unknown): string[] {
  return imageReferences(input, false)
}

export const BUILTIN_VIDEO_SPECS: Record<string, VideoModelSpec> = {
  'seedance2.5': {
    label: 'Seedance 2.5',
    resolutions: ['480p', '720p', '1080p', '4k'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 30,
    supports_reference_videos: true,
    max_reference_videos: 10,
    supports_reference_audios: true,
    max_reference_audios: 10,
    max_total_references: 50,
    billing: 'per_second',
  },
  'seedance2.5-flash': {
    label: 'Seedance 2.5 Flash',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 30,
    supports_reference_videos: true,
    max_reference_videos: 10,
    supports_reference_audios: true,
    max_reference_audios: 10,
    max_total_references: 50,
    billing: 'per_second',
  },
  'seedance2.5-flash-fixed': {
    label: 'Seedance 2.5 Flash Fixed',
    resolutions: ['720p'],
    ratios: ['16:9', '9:16', '4:3', '3:4', '1:1'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: true,
    max_reference_videos: 5,
    supports_reference_audios: true,
    max_reference_audios: 5,
    max_total_references: 20,
    supports_last_frame: true,
    billing: 'per_request',
  },
  'seedance2.0': {
    label: 'Seedance 2.0',
    resolutions: ['480p', '720p', '1080p', '4k'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 12,
    supports_last_frame: true,
    billing: 'per_second',
  },
  'seedance2.0-fast': {
    label: 'Seedance 2.0 Fast',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 12,
    billing: 'per_second',
  },
  'seedance2.0-mini': {
    label: 'Seedance 2.0 Mini',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 12,
    billing: 'per_second',
  },
  'seedance2.0-fixed': {
    label: 'Seedance 2.0 Fixed',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 12,
    supports_last_frame: true,
    billing: 'per_request',
  },
  'seedance2.0-fast-fixed': {
    label: 'Seedance 2.0 Fast Fixed',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 12,
    billing: 'per_request',
  },
  'happywan': {
    label: 'HappyWan',
    resolutions: ['480p', '720p', '1080p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 45,
    default_seconds: 5,
    modes: ['generate', 'reference', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 50,
    supports_reference_videos: true,
    max_reference_videos: 10,
    supports_reference_audios: true,
    max_reference_audios: 10,
    max_total_references: 70,
    supports_last_frame: true,
    supports_seed: true,
    billing: 'per_second',
  },
  'happywan-fixed': {
    label: 'HappyWan Fixed',
    resolutions: ['480p', '720p', '1080p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 2,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: true,
    max_reference_videos: 5,
    supports_reference_audios: true,
    max_reference_audios: 5,
    max_total_references: 20,
    billing: 'per_request',
  },
  'sdj-2.6-flash': {
    label: 'SDJ 2.6 Flash',
    resolutions: ['720p', '1080p'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate', 'reference', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: true,
    max_reference_videos: 5,
    supports_reference_audios: true,
    max_reference_audios: 5,
    max_total_references: 20,
    supports_last_frame: true,
    supports_seed: false,
    billing: 'per_second',
  },
  'sdj-2.6': {
    label: 'SDJ 2.6',
    resolutions: ['720p', '1080p', '4k'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 30,
    supports_reference_videos: true,
    max_reference_videos: 10,
    supports_reference_audios: true,
    max_reference_audios: 10,
    max_total_references: 50,
    supports_last_frame: true,
    supports_seed: false,
    billing: 'per_second',
  },
  'kling-4.5-preview': {
    label: 'Kling 4.5 Preview',
    resolutions: ['1080p', '480p'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 45,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: false,
    max_reference_images: 0,
    supports_reference_videos: false,
    max_reference_videos: 0,
    supports_reference_audios: false,
    max_reference_audios: 0,
    max_total_references: 0,
    supports_last_frame: true,
    supports_seed: false,
    billing: 'per_second',
  },
  'gemini-omni-1.2-flash': {
    label: 'Gemini Omni 1.2 Flash',
    resolutions: ['720p', '360p', '1080p', '4k'],
    ratios: ['16:9', '9:16'],
    min_seconds: 3,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 7,
    supports_reference_videos: false,
    max_reference_videos: 0,
    supports_reference_audios: false,
    max_reference_audios: 0,
    max_total_references: 7,
    supports_last_frame: false,
    supports_seed: false,
    billing: 'per_second',
  },
  'sdj-2.0': {
    label: 'SDJ 2.0',
    resolutions: ['480p', '720p', '1080p', '4k'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 15,
    supports_last_frame: true,
    supports_seed: true,
    billing: 'per_second',
  },
  'sdj-2.0-fast': {
    label: 'SDJ 2.0 Fast',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 15,
    supports_last_frame: true,
    supports_seed: true,
    billing: 'per_second',
  },
  'sdj-2.0-mini': {
    label: 'SDJ 2.0 Mini',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 15,
    supports_last_frame: true,
    supports_seed: true,
    billing: 'per_second',
  },
  'sdj-2.5': {
    label: 'SDJ 2.5',
    resolutions: ['480p', '720p', '1080p', '4k'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate', 'reference', 'edit', 'extend'],
    supports_reference_images: true,
    max_reference_images: 30,
    supports_reference_videos: true,
    max_reference_videos: 10,
    supports_reference_audios: true,
    max_reference_audios: 10,
    max_total_references: 50,
    supports_last_frame: true,
    supports_seed: true,
    billing: 'per_second',
  },
  'sdj-2.5-flash': {
    label: 'SDJ 2.5 Flash',
    resolutions: ['480p', '720p'],
    ratios: ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 30,
    supports_reference_videos: true,
    max_reference_videos: 5,
    supports_reference_audios: true,
    max_reference_audios: 10,
    max_total_references: 40,
    supports_last_frame: true,
    supports_seed: true,
    billing: 'per_second',
  },
  'grok-imagine-video-1.5': {
    label: 'Grok Imagine Video 1.5',
    resolutions: ['480p', '720p', '1080p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3'],
    min_seconds: 1,
    max_seconds: 15,
    default_seconds: 6,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 14,
    supports_reference_videos: false,
    max_reference_videos: 0,
    supports_reference_audios: false,
    max_reference_audios: 0,
    max_total_references: 14,
    supports_last_frame: true,
    billing: 'per_second',
  },
  'wan-3.0': {
    label: 'Wan 3.0',
    resolutions: ['480p', '720p', '1080p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 2,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: true,
    max_reference_videos: 5,
    supports_reference_audios: true,
    max_reference_audios: 5,
    max_total_references: 20,
    billing: 'per_second',
  },
  'magi2': {
    label: 'MAGI-2',
    resolutions: ['1080p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: true,
    max_reference_videos: 5,
    supports_reference_audios: true,
    max_reference_audios: 5,
    max_total_references: 20,
    billing: 'per_request',
  },
  'minimax-h3': {
    label: 'MiniMax-H3',
    resolutions: ['720p', '1080P', '2K', '4K'],
    ratios: ['adaptive', '21:9', '16:9', '4:3', '1:1', '3:4', '9:16'],
    min_seconds: 4,
    max_seconds: 30,
    default_seconds: 5,
    modes: ['generate'],
    supports_last_frame: true,
    supports_reference_images: true,
    max_reference_images: 9,
    supports_reference_videos: true,
    max_reference_videos: 3,
    supports_reference_audios: true,
    max_reference_audios: 3,
    max_total_references: 12,
    supports_use_context_ir: true,
    context_ir_max_seconds: 15,
    supports_mute_audio: true,
    supports_aigc_watermark: true,
    supports_seed: false,
    billing: 'per_second',
  },
  'muse-video': {
    label: 'Muse Video',
    resolutions: ['720p', '1080p'],
    ratios: ['16:9', '9:16'],
    min_seconds: 1,
    max_seconds: 30,
    default_seconds: 6,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: false,
    max_reference_videos: 0,
    supports_reference_audios: false,
    max_reference_audios: 0,
    max_total_references: 10,
    billing: 'per_request',
  },
}

const dynamicCatalog = new Map<string, CatalogModelEntry>()

export function updateDynamicModelCatalog(entries: CatalogModelEntry[]) {
  dynamicCatalog.clear()
  for (const entry of entries) {
    if (entry?.id) dynamicCatalog.set(entry.id.toLocaleLowerCase(), entry)
  }
}

export function getCatalogModel(value: unknown): CatalogModelEntry | undefined {
  const key = String(value || '').trim().toLocaleLowerCase()
  return key ? dynamicCatalog.get(key) : undefined
}

export function classifyModelKind(value: unknown): ModelKind | null {
  const model = String(value || '').trim().toLocaleLowerCase()
  if (isImageModel(model)) return 'image'
  if (!MODEL_ID_PATTERN.test(model)) return null
  const catalogHit = dynamicCatalog.get(model)
  if (catalogHit?.kind === 'video') return 'video'
  if (catalogHit?.kind === 'image' || /^(seedream|nano-banana|nana-banana|grok-imagine-image|dall-e|flux[-.])/.test(model)
      || (model.startsWith('gpt-image-') && !model.includes('-codex'))
      || (model.startsWith('gemini-') && /image|banana/.test(model))) return null
  if (model in BUILTIN_VIDEO_SPECS || ['seedance', 'sdj-', 'grok-imagine-video', 'wan-', 'magi', 'minimax-h', 'muse-video', 'sora', 'veo', 'kling', 'vidu'].some((p) => model.startsWith(p))) {
    return 'video'
  }
  return 'chat'
}

export function imageModelProtocol(value: unknown): ImageModelProtocol | null {
  if (isSeedreamModel(value)) return 'seedream'
  if (!isImageModel(value)) return null
  return GEMINI_MODELS.some((model) => model === value) ? 'gemini' : 'openai'
}

export function videoModelSpec(value: unknown): VideoModelSpec {
  const raw = String(value || '').trim()
  const model = raw.toLocaleLowerCase()
  if (model in BUILTIN_VIDEO_SPECS) return BUILTIN_VIDEO_SPECS[model]
  const catalogHit = dynamicCatalog.get(model)
  if (catalogHit?.video_spec) return catalogHit.video_spec
  if (model.startsWith('seedance2.5')) return BUILTIN_VIDEO_SPECS['seedance2.5']
  if (model.startsWith('seedance')) return BUILTIN_VIDEO_SPECS['seedance2.0']
  if (model.startsWith('sdj-2.5')) return BUILTIN_VIDEO_SPECS['sdj-2.5']
  if (model.startsWith('sdj-')) return BUILTIN_VIDEO_SPECS['sdj-2.0']
  if (model.startsWith('grok-imagine-video')) return BUILTIN_VIDEO_SPECS['grok-imagine-video-1.5']
  if (model.startsWith('wan-')) return BUILTIN_VIDEO_SPECS['wan-3.0']
  return {
    label: raw || 'Video Model',
    resolutions: ['480p', '720p', '1080p'],
    ratios: ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'],
    min_seconds: 4,
    max_seconds: 15,
    default_seconds: 5,
    modes: ['generate'],
    supports_reference_images: true,
    max_reference_images: 10,
    supports_reference_videos: false,
    max_reference_videos: 0,
    supports_reference_audios: false,
    max_reference_audios: 0,
    max_total_references: 10,
  }
}

export function fallbackModelGroups(value: unknown): string[] {
  const model = String(value || '').trim().toLocaleLowerCase()
  if (!model) return []
  if (isSeedreamModel(model)) return ['Seedream官方']
  if (imageModelProtocol(model) === 'openai') return ['GPT Image']
  if (model in BUILTIN_VIDEO_SPECS || ['seedance', 'sdj-', 'grok-imagine-video', 'wan-', 'magi', 'minimax-h', 'muse-video', 'sora', 'veo', 'kling', 'vidu'].some((p) => model.startsWith(p))) {
    return ['视频分组']
  }
  if (model.startsWith('gpt-6') || model.startsWith('gpt-5')) {
    return ['codex-pro-max', 'codex-pro']
  }
  if (model.startsWith('claude-')) {
    return ['cc max', 'kiro']
  }
  if (model.startsWith('gemini-')) {
    return ['gemini']
  }
  return []
}

export function inferDetectedGroups(rawModels: string[]): string[] {
  const groupVotes = new Map<string, number>()
  const groupTotals = new Map<string, number>()

  for (const entry of dynamicCatalog.values()) {
    for (const g of entry.groups || []) {
      groupTotals.set(g, (groupTotals.get(g) || 0) + 1)
    }
  }

  const seen = new Set<string>()
  const validModels: string[] = []
  let knownCatalogCount = 0
  for (const raw of rawModels) {
    const model = String(raw || '').trim()
    if (!model || seen.has(model)) continue
    seen.add(model)
    validModels.push(model)
    const hit = dynamicCatalog.get(model.toLocaleLowerCase())
    if (hit) knownCatalogCount += 1
    const groups = hit?.groups?.length ? hit.groups : fallbackModelGroups(model)
    for (const g of groups) {
      groupVotes.set(g, (groupVotes.get(g) || 0) + 1)
    }
  }

  // Prefer exact single-group Jaccard matches so superset groups (like gpt-image) don't match smaller subset groups
  const exactMatches: Array<{ jaccard: number; hits: number; name: string }> = []
  if (knownCatalogCount > 0 && groupTotals.size > 0) {
    for (const [name, hits] of groupVotes.entries()) {
      const gTotal = groupTotals.get(name) || 0
      if (!gTotal) continue
      const union = gTotal + knownCatalogCount - hits
      const jaccard = union > 0 ? hits / union : 0
      if (jaccard >= 0.88) {
        exactMatches.push({ jaccard, hits, name })
      }
    }
  }
  if (exactMatches.length) {
    exactMatches.sort((a, b) => (b.jaccard - a.jaccard) || (b.hits - a.hits) || a.name.localeCompare(b.name, 'zh-CN'))
    return exactMatches.slice(0, 4).map((s) => s.name)
  }

  const scored: Array<{ coverage: number; hits: number; name: string }> = []
  for (const [name, hits] of groupVotes.entries()) {
    const total = Math.max(1, groupTotals.get(name) || validModels.length || 1)
    const coverage = hits / total
    if (coverage >= 0.45 || (hits >= 2 && hits >= validModels.length * 0.5) || (!groupTotals.has(name) && hits >= Math.max(1, Math.ceil(validModels.length * 0.5)))) {
      scored.push({ coverage, hits, name })
    }
  }
  scored.sort((a, b) => (b.coverage - a.coverage) || (b.hits - a.hits) || a.name.localeCompare(b.name, 'zh-CN'))
  const detected = scored.slice(0, 4).map((s) => s.name)
  if (!detected.length && groupVotes.size) {
    let bestName = ''
    let bestHits = -1
    for (const [name, hits] of groupVotes.entries()) {
      if (hits > bestHits) {
        bestHits = hits
        bestName = name
      }
    }
    if (bestName) detected.push(bestName)
  }
  return detected
}

export function partitionModels(items: unknown[]) {
  const image_models: string[] = []
  const video_models: string[] = []
  const chat_models: string[] = []
  const all_models: string[] = []
  const seen = new Set<string>()
  for (const item of items) {
    const rawObj = item as Record<string, unknown> | null
    const rawModel = String(
      typeof item === 'string'
        ? item
        : (rawObj?.id || String(rawObj?.name || '').replace(/^models\//i, '') || ''),
    ).trim()
    const model = isH3VideoModel(rawModel) ? 'MiniMax-H3' : rawModel
    if (!model || seen.has(model.toLocaleLowerCase())) continue
    const kind = classifyModelKind(model)
    if (!kind || (!isImageModel(model) && (kind === 'image' || rawObj?.kind === 'image' || rawObj?.type === 'image'))) continue
    seen.add(model.toLocaleLowerCase())
    all_models.push(model)
    if (kind === 'image') image_models.push(model)
    else if (kind === 'video') video_models.push(model)
    else chat_models.push(model)
  }
  const detected_groups = inferDetectedGroups(all_models)
  return { all_models, image_models, video_models, chat_models, detected_groups }
}

export function imageModelIds(items: unknown[]): string[] {
  return partitionModels(items).image_models
}
