export type VideoMediaCategory = 'image' | 'video' | 'audio'

export type VideoLocalFile = {
  id: string
  file: File
  name: string
  size: number
  category: VideoMediaCategory
}

export const VIDEO_MEDIA_MAX_BYTES: Record<VideoMediaCategory, number> = {
  image: 32 * 1024 * 1024,
  video: 200 * 1024 * 1024,
  audio: 32 * 1024 * 1024,
}

export const VIDEO_MEDIA_ACCEPT: Record<VideoMediaCategory, string> = {
  image: 'image/png,image/jpeg,image/webp,image/gif,.png,.jpg,.jpeg,.webp,.gif',
  video: 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm',
  audio: 'audio/mpeg,audio/mp3,audio/wav,audio/mp4,audio/x-m4a,audio/ogg,audio/flac,.mp3,.wav,.m4a,.ogg,.flac',
}

let seq = 0

export function createVideoLocalFile(file: File, category: VideoMediaCategory): VideoLocalFile {
  const maxBytes = VIDEO_MEDIA_MAX_BYTES[category]
  const label = category === 'image' ? '图片' : category === 'video' ? '视频' : '音频'
  if (!file || file.size <= 0) {
    throw new Error(`参考${label}文件不能为空`)
  }
  if (file.size > maxBytes) {
    throw new Error(`单个参考${label}不能超过 ${Math.round(maxBytes / (1024 * 1024))} MB`)
  }
  seq += 1
  return {
    id: `vloc-${Date.now().toString(36)}-${seq}`,
    file,
    name: file.name || `local-${category}`,
    size: file.size,
    category,
  }
}

export function formatVideoMediaSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function placeholderMediaUrl(item: VideoLocalFile): string {
  const ext = item.category === 'image' ? '.png' : item.category === 'video' ? '.mp4' : '.mp3'
  return `https://local-upload.invalid/${item.id}${ext}`
}

export function splitUrlLines(text: string): string[] {
  return String(text || '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}
