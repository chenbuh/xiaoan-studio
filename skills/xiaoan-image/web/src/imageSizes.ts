export type ImageResolution = 'auto' | '1K' | '2K' | '4K'
export type GeminiSizeTier = '1K' | '2K' | '4K' | '8K'
export type GeminiResolution = 'auto' | GeminiSizeTier
export type SeedreamStandardTier = '1K' | '1.5K' | '2K'
export type SeedreamLiteTier = '2K' | '3K' | '4K'
export type SeedreamResolutionTier = SeedreamStandardTier | SeedreamLiteTier

export function geminiSupports8k(model: unknown): boolean {
  return String(model || '').trim().toLowerCase() === 'gemini-nano-banana-3'
}
export type ImageRatio =
  | 'auto'
  | '1:1'
  | '16:9'
  | '9:16'
  | '4:3'
  | '3:4'
  | '3:2'
  | '2:3'
  | '21:9'
  | '5:4'
  | '4:5'
  | '3:1'
  | '1:3'

export type ImageSizePreset = {
  value: string
  ratio: ImageRatio
  resolution: ImageResolution
  width?: number
  height?: number
  limited?: boolean
}

export const MAX_IMAGE_EDGE = 3840
export const MAX_IMAGE_PIXELS = 8_294_400

const OFFICIAL_IMAGE_SIZE_MATRIX: Record<Exclude<ImageRatio, 'auto'>, Record<Exclude<ImageResolution, 'auto'>, readonly [number, number]>> = {
  '1:1': { '1K': [1024, 1024], '2K': [2048, 2048], '4K': [2880, 2880] },
  '16:9': { '1K': [1280, 720], '2K': [2048, 1152], '4K': [3840, 2160] },
  '9:16': { '1K': [720, 1280], '2K': [1152, 2048], '4K': [2160, 3840] },
  '4:3': { '1K': [1024, 768], '2K': [2048, 1536], '4K': [3312, 2480] },
  '3:4': { '1K': [768, 1024], '2K': [1536, 2048], '4K': [2480, 3312] },
  '3:2': { '1K': [1152, 768], '2K': [2304, 1536], '4K': [3520, 2352] },
  '2:3': { '1K': [768, 1152], '2K': [1536, 2304], '4K': [2352, 3520] },
  '21:9': { '1K': [1344, 576], '2K': [2688, 1152], '4K': [3840, 1648] },
  '5:4': { '1K': [1152, 928], '2K': [2048, 1632], '4K': [3200, 2560] },
  '4:5': { '1K': [928, 1152], '2K': [1632, 2048], '4K': [2560, 3200] },
  '3:1': { '1K': [1536, 512], '2K': [3072, 1024], '4K': [3840, 1280] },
  '1:3': { '1K': [512, 1536], '2K': [1024, 3072], '4K': [1280, 3840] },
}

const GEMINI_BASE_IMAGE_SIZES: Record<Exclude<ImageRatio, 'auto'>, readonly [number, number]> = {
  '1:1': [1024, 1024],
  '16:9': [1376, 768],
  '9:16': [768, 1376],
  '4:3': [1200, 896],
  '3:4': [896, 1200],
  '3:2': [1264, 848],
  '2:3': [848, 1264],
  '21:9': [1584, 672],
  '5:4': [1152, 928],
  '4:5': [928, 1152],
  '3:1': [1536, 512],
  '1:3': [512, 1536],
}

const RESOLUTION_MULTIPLIERS: Record<Exclude<ImageResolution, 'auto'>, number> = {
  '1K': 1,
  '2K': 2,
  '4K': 4,
}

const GEMINI_RESOLUTION_MULTIPLIERS: Record<GeminiSizeTier, number> = {
  '1K': 1,
  '2K': 2,
  '4K': 4,
  '8K': 8,
}

export const IMAGE_RATIOS: ImageRatio[] = [
  'auto',
  '1:1',
  '16:9',
  '9:16',
  '4:3',
  '3:4',
  '3:2',
  '2:3',
  '21:9',
  '5:4',
  '4:5',
  '3:1',
  '1:3',
]
export const IMAGE_RESOLUTIONS: ImageResolution[] = ['auto', '1K', '2K', '4K']

export function constrainImageDimensions(width: number, height: number) {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    throw new Error('Image dimensions must be positive numbers')
  }
  const scale = Math.min(
    1,
    MAX_IMAGE_EDGE / Math.max(width, height),
    Math.sqrt(MAX_IMAGE_PIXELS / (width * height)),
  )
  const constrainedWidth = Math.max(1, Math.floor(width * scale))
  const constrainedHeight = Math.max(1, Math.floor(height * scale))
  return {
    width: constrainedWidth,
    height: constrainedHeight,
    limited: scale < 1,
  }
}

export function constrainImageSizeValue(value: string): string {
  const normalized = String(value || '').trim()
  if (!normalized || normalized === 'auto') return ''
  const match = normalized.match(/^(\d+)\s*[xX×]\s*(\d+)$/)
  if (!match) return normalized
  const constrained = constrainImageDimensions(Number(match[1]), Number(match[2]))
  return `${constrained.width}x${constrained.height}`
}

export function imageSizeFor(ratio: ImageRatio, resolution: ImageResolution): ImageSizePreset {
  if (ratio === 'auto' || resolution === 'auto') {
    return { value: 'auto', ratio: 'auto', resolution: 'auto' }
  }
  const [targetWidth, targetHeight] = OFFICIAL_IMAGE_SIZE_MATRIX[ratio][resolution]
  const constrained = constrainImageDimensions(targetWidth, targetHeight)
  return {
    value: `${constrained.width}x${constrained.height}`,
    ratio,
    resolution,
    ...constrained,
  }
}

export const IMAGE_SIZE_PRESETS: ImageSizePreset[] = [
  imageSizeFor('auto', 'auto'),
  ...IMAGE_RATIOS.slice(1).flatMap((ratio) => (
    IMAGE_RESOLUTIONS.slice(1).map((resolution) => imageSizeFor(ratio, resolution))
  )),
]

export function imageSizePreset(value: string): ImageSizePreset {
  return IMAGE_SIZE_PRESETS.find((item) => item.value === value) || IMAGE_SIZE_PRESETS[0]
}

export function imageSizeLabel(value: string): string {
  if (!value || value === 'auto') return '自动尺寸'
  const selected = IMAGE_SIZE_PRESETS.find((item) => item.value === value)
  if (!selected) return value
  return `${selected.ratio} / ${selected.resolution} / ${selected.width}x${selected.height}${selected.limited ? ' (上限)' : ''}`
}

export function geminiImageSizePixels(ratio: ImageRatio, resolution: GeminiResolution): string {
  if (ratio === 'auto' || resolution === 'auto') return ''
  const [width, height] = GEMINI_BASE_IMAGE_SIZES[ratio]
  const multiplier = GEMINI_RESOLUTION_MULTIPLIERS[resolution]
  return `${width * multiplier}x${height * multiplier}`
}

const GEMINI_ASPECT_RATIOS = [
  ...(Object.keys(GEMINI_BASE_IMAGE_SIZES) as Exclude<ImageRatio, 'auto'>[]),
  '4:1',
  '1:4',
  '8:1',
  '1:8',
] as const

export function findGeminiSizePreset(
  value: string,
  model?: unknown,
): { ratio: ImageRatio; resolution: GeminiResolution } | null {
  const raw = String(value || 'auto').trim()
  if (!raw || raw.toLowerCase() === 'auto') {
    return { ratio: 'auto', resolution: 'auto' }
  }
  const supports8k = geminiSupports8k(model)
  const upper = raw.toUpperCase()
  if (upper === '1K' || upper === '2K' || upper === '4K' || (supports8k && upper === '8K')) {
    return { ratio: 'auto', resolution: upper as GeminiResolution }
  }
  const lower = raw.toLowerCase()
  const tiers: readonly GeminiSizeTier[] = supports8k ? ['1K', '2K', '4K', '8K'] : ['1K', '2K', '4K']
  for (const ratio of IMAGE_RATIOS.slice(1) as Exclude<ImageRatio, 'auto'>[]) {
    for (const resolution of tiers) {
      if (geminiImageSizePixels(ratio, resolution) === lower) {
        return { ratio, resolution }
      }
    }
  }
  return null
}

export function geminiImageConfigForSize(
  size: string,
  model?: unknown,
): { aspectRatio?: string; imageSize?: GeminiSizeTier } {
  const raw = String(size || 'auto').trim()
  if (!raw || raw.toLowerCase() === 'auto') return {}
  const supports8k = geminiSupports8k(model)
  const upper = raw.toUpperCase()
  if (upper === '1K' || upper === '2K' || upper === '4K' || (supports8k && upper === '8K')) {
    return { imageSize: upper as GeminiSizeTier }
  }
  const match = /^(\d+)\s*[xX×]\s*(\d+)$/.exec(raw)
  if (!match) return {}
  const width = Number(match[1])
  const height = Number(match[2])
  const normalized = `${width}x${height}`
  const exact = findGeminiSizePreset(normalized, model)
  if (exact && exact.ratio !== 'auto' && exact.resolution !== 'auto') {
    return { aspectRatio: exact.ratio, imageSize: exact.resolution }
  }
  let bestRatio: string = '1:1'
  let bestDiff = Infinity
  for (const ratio of GEMINI_ASPECT_RATIOS) {
    const [rw, rh] = ratio.split(':').map(Number)
    const diff = Math.abs(Math.log((width / height) / (rw! / rh!)))
    if (diff < bestDiff) {
      bestDiff = diff
      bestRatio = ratio
    }
  }
  const pixels = width * height
  let tier: GeminiSizeTier
  if (Math.max(width, height) <= 1600 && pixels <= 1_800_000) {
    tier = '1K'
  } else if (Math.max(width, height) <= 3200 && pixels <= 5_500_000) {
    tier = '2K'
  } else if (!supports8k || (Math.max(width, height) <= 6400 && pixels <= 20_000_000)) {
    tier = '4K'
  } else {
    tier = '8K'
  }
  return { aspectRatio: bestRatio, imageSize: tier }
}

const SEEDREAM_STANDARD_SIZE_MATRIX: Record<Exclude<ImageRatio, 'auto'>, Record<SeedreamStandardTier, readonly [number, number]>> = {
  '1:1': { '1K': [1024, 1024], '1.5K': [1536, 1536], '2K': [2048, 2048] },
  '16:9': { '1K': [1280, 720], '1.5K': [1920, 1080], '2K': [2560, 1440] },
  '9:16': { '1K': [720, 1280], '1.5K': [1080, 1920], '2K': [1440, 2560] },
  '4:3': { '1K': [1152, 864], '1.5K': [1728, 1296], '2K': [2304, 1728] },
  '3:4': { '1K': [864, 1152], '1.5K': [1296, 1728], '2K': [1728, 2304] },
  '3:2': { '1K': [1248, 832], '1.5K': [1872, 1248], '2K': [2496, 1664] },
  '2:3': { '1K': [832, 1248], '1.5K': [1248, 1872], '2K': [1664, 2496] },
  '21:9': { '1K': [1512, 648], '1.5K': [2268, 972], '2K': [3024, 1296] },
  '5:4': { '1K': [1120, 896], '1.5K': [1680, 1344], '2K': [2240, 1792] },
  '4:5': { '1K': [896, 1120], '1.5K': [1344, 1680], '2K': [1792, 2240] },
  '3:1': { '1K': [1728, 576], '1.5K': [2592, 864], '2K': [3456, 1152] },
  '1:3': { '1K': [576, 1728], '1.5K': [864, 2592], '2K': [1152, 3456] },
}

const SEEDREAM_LITE_SIZE_MATRIX: Record<Exclude<ImageRatio, 'auto'>, Record<SeedreamLiteTier, readonly [number, number]>> = {
  '1:1': { '2K': [2048, 2048], '3K': [3072, 3072], '4K': [4096, 4096] },
  '16:9': { '2K': [2560, 1440], '3K': [3840, 2160], '4K': [5120, 2880] },
  '9:16': { '2K': [1440, 2560], '3K': [2160, 3840], '4K': [2880, 5120] },
  '4:3': { '2K': [2304, 1728], '3K': [3456, 2592], '4K': [4608, 3456] },
  '3:4': { '2K': [1728, 2304], '3K': [2592, 3456], '4K': [3456, 4608] },
  '3:2': { '2K': [2496, 1664], '3K': [3744, 2496], '4K': [4992, 3328] },
  '2:3': { '2K': [1664, 2496], '3K': [2496, 3744], '4K': [3328, 4992] },
  '21:9': { '2K': [3024, 1296], '3K': [4536, 1944], '4K': [6048, 2592] },
  '5:4': { '2K': [2240, 1792], '3K': [3360, 2688], '4K': [4480, 3584] },
  '4:5': { '2K': [1792, 2240], '3K': [2688, 3360], '4K': [3584, 4480] },
  '3:1': { '2K': [3456, 1152], '3K': [5184, 1728], '4K': [6912, 2304] },
  '1:3': { '2K': [1152, 3456], '3K': [1728, 5184], '4K': [2304, 6912] },
}

export function seedreamSizeFor(model: string, ratio: ImageRatio, tier: SeedreamResolutionTier): string {
  const isLite = model === 'seedream-5.0-lite'
  const validTiers = isLite ? (['2K', '3K', '4K'] as const) : (['1K', '1.5K', '2K'] as const)
  const resolvedTier = (validTiers as readonly string[]).includes(tier) ? tier : validTiers[0]
  if (ratio === 'auto') return resolvedTier
  if (isLite) {
    const [w, h] = SEEDREAM_LITE_SIZE_MATRIX[ratio][resolvedTier as SeedreamLiteTier]
    return `${w}x${h}`
  }
  const [w, h] = SEEDREAM_STANDARD_SIZE_MATRIX[ratio][resolvedTier as SeedreamStandardTier]
  return `${w}x${h}`
}

export function findSeedreamSizePreset(
  model: string,
  value: string,
): { ratio: ImageRatio; tier: SeedreamResolutionTier } | null {
  const raw = String(value || '').trim()
  const isLite = model === 'seedream-5.0-lite'
  const validTiers = isLite ? (['2K', '3K', '4K'] as const) : (['1K', '1.5K', '2K'] as const)
  const upper = raw.toUpperCase()
  if ((validTiers as readonly string[]).includes(upper)) {
    return { ratio: 'auto', tier: upper as SeedreamResolutionTier }
  }
  const lower = raw.toLowerCase()
  const matrix = isLite ? SEEDREAM_LITE_SIZE_MATRIX : SEEDREAM_STANDARD_SIZE_MATRIX
  for (const ratio of IMAGE_RATIOS.slice(1) as Exclude<ImageRatio, 'auto'>[]) {
    const row = matrix[ratio] as Record<string, readonly [number, number]>
    for (const tier of validTiers) {
      const [w, h] = row[tier]!
      if (`${w}x${h}` === lower) {
        return { ratio, tier }
      }
    }
  }
  return null
}
