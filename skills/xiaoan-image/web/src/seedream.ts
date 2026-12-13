import { imageReferences, isDataImageUrl, isSeedreamModel, seedreamSize } from './imageModels'

export function seedreamBody(model: string, payload: Record<string, any>) {
  if (!isSeedreamModel(model)) throw new Error('请选择支持的 Seedream 生图模型')
  const options = payload.provider_options ?? {}
  if (typeof options !== 'object' || Array.isArray(options) || (options.layer !== undefined && typeof options.layer !== 'boolean')) {
    throw new Error('图层选项格式不正确')
  }
  if (payload.input_image || payload.input_images?.length || payload.reference_asset_ids?.length || payload.mask_image) {
    throw new Error('Seedream 参考图须使用公网图片链接或本地参考图中继')
  }
  const rawRefs = Array.isArray(payload.reference_images) ? payload.reference_images : []
  const hasDataUrl = rawRefs.some((item) => isDataImageUrl(item))
  const references = imageReferences(payload.reference_images, Boolean(payload._allow_relay_data_urls || hasDataUrl))
  const prompt = String(payload.prompt ?? '').trim()
  const n = Number(payload.count ?? payload.n ?? 1)
  if (!Number.isInteger(n) || n < 1 || n > 16) throw new Error('生成张数须为 1 至 16 的整数')
  const layer = options.layer === true
  if ((!layer && !prompt) || prompt.length > 100_000) throw new Error('普通生图需要提示词，提示词最多 100,000 个字符')
  if (layer && (model === 'seedream-5.0-lite' || n !== 1 || references.length !== 1)) {
    throw new Error('拆层仅支持 Flash、Pro 和 5.5，须提供一张参考图且生成张数为 1')
  }
  const limit = options.layer_max_count
  if (limit !== undefined && (!layer || model !== 'seedream-5.5' || !Number.isInteger(limit) || limit < 2 || limit > 30)) {
    throw new Error('仅 Seedream 5.5 拆层时支持设置 2 至 30 的层数上限')
  }
  return {
    model, ...(prompt ? { prompt } : {}), resolution: seedreamSize(model, payload.size || payload.resolution, layer), n,
    ...(references.length ? { reference_images: references } : {}),
    ...(layer ? { provider_options: { layer: true, ...(limit !== undefined ? { layer_max_count: limit } : {}) } } : {}),
  }
}

export const SEEDREAM_TASKS = '/xiaoan-seedream/v1/images/tasks'

export function seedreamOutputUrl(base: string, task: string, index: number, raw: unknown) {
  const value = String(raw ?? '')
  const expected = '/v1/tasks/' + encodeURIComponent(task) + '/artifacts/image-' + index + '/content'
  if (value === expected || value.startsWith(expected + '?')) return { url: base + value, authenticated: true }
  if (value.startsWith('https://')) {
    const url = new URL(value)
    if (url.protocol === 'https:' && !url.username && !url.password) return { url: value, authenticated: false }
  }
  throw new Error('结果图片下载地址无效')
}
