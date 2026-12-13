import { BUILTIN_VIDEO_SPECS, publicImageHost } from './imageModels'

function mediaAddress(value: unknown, image: boolean): string {
  if (typeof value !== 'string' || !value.trim()) throw new Error('参考素材地址为空')
  const raw = value.trim()
  if (image && raw.startsWith('data:')) {
    const comma = raw.indexOf(',')
    if (comma < 0 || !/^data:image\/(?:png|jpeg|webp|gif);base64$/i.test(raw.slice(0, comma))) throw new Error('图片数据地址格式无效')
    const encoded = raw.slice(comma + 1)
    if (!encoded.length || encoded.length % 4 !== 0 || encoded.length > 4 * Math.ceil(30_000_000 / 3) || !/^[a-z\d+/]+={0,2}$/i.test(encoded)) throw new Error('图片数据无效或超过 30 MB')
    const prefix = atob(encoded.slice(0, 24))
    if (!prefix.startsWith('\x89PNG\r\n\x1a\n') && !prefix.startsWith('\xff\xd8\xff') && !/^GIF8[79]a/.test(prefix) && !(prefix.startsWith('RIFF') && prefix.slice(8, 12) === 'WEBP')) throw new Error('参考图片内容无效')
    return raw
  }
  try {
    const url = new URL(raw)
    if (['https:', 'http:'].includes(url.protocol) && publicImageHost(url.hostname) && !url.username && !url.password) return raw
  } catch {}
  throw new Error('视频和音频请使用可匿名下载的公网 HTTP(S) 链接；图片也支持 data:image')
}

function mediaList(value: unknown, max: number, image: boolean) {
  if (value == null) return []
  if (!Array.isArray(value) || value.length > max) throw new Error('该类型参考素材最多支持 ' + max + ' 个')
  return value.map((item) => mediaAddress(item, image))
}

export function happywanBody(payload: Record<string, any>) {
  const spec = BUILTIN_VIDEO_SPECS.happywan
  const prompt = typeof payload.prompt === 'string' ? payload.prompt.trim() : ''
  if (!prompt || [...prompt].length > 20000) throw new Error('HappyWan 需要 1 至 20,000 字的视频提示词')
  const resolution = payload.resolution || '720p'
  const duration = payload.seconds ?? payload.duration ?? 5
  if (!spec.resolutions.includes(resolution)) throw new Error('HappyWan 分辨率支持 480p、720p、1080p')
  if (!Number.isInteger(duration) || duration < 4 || duration > 45) throw new Error('HappyWan 时长须为 4 至 45 秒的整数')
  const images = mediaList(payload.reference_images, 50, true)
  const videos = mediaList(payload.reference_videos, 10, false)
  const audios = mediaList(payload.reference_audios, 10, false)
  const first = payload.first_frame ? mediaAddress(payload.first_frame, true) : ''
  const last = payload.last_frame ? mediaAddress(payload.last_frame, true) : ''
  const ratio = payload.aspect_ratio || payload.ratio || (videos.length ? 'adaptive' : '16:9')
  if (!(spec.ratios.includes(ratio) || (ratio === 'adaptive' && videos.length))) throw new Error('选择固定画幅，或提供参考视频后选择 adaptive')
  const mode = payload.task_mode || payload.omni_reference_task_type || 'generate'
  if (![...spec.modes, 'auto'].includes(mode)) throw new Error('不支持的 HappyWan 任务模式')
  if (['edit', 'extend'].includes(mode) && !videos.length) throw new Error('视频编辑或延长需要参考视频')
  if (audios.length && !images.length && !videos.length) throw new Error('参考音频需要搭配参考图片或视频')
  if (last && !first) throw new Error('使用尾帧时须同时提供首帧')
  if ((first || last) && (images.length || videos.length || audios.length || ratio === 'adaptive' || mode === 'reference')) throw new Error('首尾帧须单独使用并选择固定画幅')
  if (mode === 'reference' && !images.length && !videos.length) throw new Error('参考模式需要参考图片或视频')
  if (payload.seed != null && !Number.isSafeInteger(payload.seed)) throw new Error('随机种子须为整数')
  for (const field of ['generate_audio', 'watermark']) {
    if (payload[field] != null && typeof payload[field] !== 'boolean') throw new Error(field + ' 须为布尔值')
  }
  return {
    model: 'happywan', prompt, duration, resolution, ratio, omni_reference_task_type: mode === 'generate' ? 'auto' : mode,
    ...(images.length ? { reference_images: images } : {}), ...(videos.length ? { reference_videos: videos } : {}),
    ...(audios.length ? { reference_audios: audios } : {}), ...(first ? { first_frame: first } : {}), ...(last ? { last_frame: last } : {}),
    ...(payload.seed != null ? { seed: payload.seed } : {}), ...(payload.generate_audio != null ? { generate_audio: payload.generate_audio } : {}),
    ...(payload.watermark != null ? { watermark: payload.watermark } : {}),
  }
}

export function happywanDownload(base: string, taskId: string, link: unknown) {
  if (typeof link !== 'string' || !link || /[\\\s\u0000-\u001f]/.test(link)) throw new Error('HappyWan 成片下载地址无效')
  const expected = '/v1/videos/' + encodeURIComponent(taskId) + '/content'
  if (link === expected || link.startsWith(expected + '?')) return { url: base + link, authenticate: true }
  if (!link.startsWith('https://')) throw new Error('HappyWan 成片地址与任务不符')
  const url = new URL(link)
  if (url.username || url.password || url.hash) throw new Error('HappyWan 成片下载地址无效')
  const sameDownload = !base.startsWith('/') && url.origin + url.pathname === base + expected
  return { url: link, authenticate: sameDownload }
}
