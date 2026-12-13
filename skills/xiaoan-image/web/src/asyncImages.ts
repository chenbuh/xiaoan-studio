import {
  imageModelProtocol,
  imageReferences,
  imageSize,
  isDataImageUrl,
  openAiOutputFormatOptions,
  openAiQualityOptions,
  seedreamReferences,
  type ImageQuality,
  type OpenAiBackground,
  type OpenAiOutputFormat,
} from './imageModels'
import { SEEDREAM_TASKS, seedreamBody, seedreamOutputUrl } from './seedream'
import { geminiImageConfigForSize } from './imageSizes'

export type OpenAiImageOptions = {
  quality?: ImageQuality
  background?: OpenAiBackground
  output_format?: OpenAiOutputFormat
  frame_count?: number
  frame_duration_ms?: number
}

type ImageBody = Omit<ReturnType<typeof seedreamBody>, 'model' | 'provider_options'> & {
  model: string
  provider_options?: {
    layer?: boolean
    layer_max_count?: number
    quality?: ImageQuality
    background?: OpenAiBackground
    output_format?: OpenAiOutputFormat
    frame_count?: number
    frame_duration_ms?: number
  }
}

const OPENAI_OPTION_KEYS = new Set(['quality', 'background', 'output_format', 'frame_count', 'frame_duration_ms'])

export function imageJobBody(model: string, payload: Record<string, any>): ImageBody {
  const protocol = imageModelProtocol(model)
  if (!protocol) throw new Error('请选择支持的生图模型')
  if (protocol === 'seedream') return seedreamBody(model, payload)
  const rawOpts = { ...(payload.provider_options && typeof payload.provider_options === 'object' && !Array.isArray(payload.provider_options) ? payload.provider_options : {}) }
  if (rawOpts.layer || rawOpts.layer_max_count != null) throw new Error('仅 Seedream 支持图层拆解')
  delete rawOpts.layer
  if (payload.input_image || payload.input_images?.length || payload.reference_asset_ids?.length || payload.mask_image) {
    throw new Error('参考图须使用公网图片链接')
  }
  const prompt = String(payload.prompt ?? '').trim()
  if (!prompt) throw new Error('请输入生图提示词')
  const n = Number(payload.count ?? payload.n ?? 1)
  const limit = protocol === 'gemini' ? 1 : 10
  if (!Number.isInteger(n) || n < 1 || n > limit) throw new Error('该模型的生成数量须为 1 至 ' + limit)
  const resolution = imageSize(model, payload.size || payload.resolution)
  const refs = imageReferences(payload.reference_images, true)

  if (protocol === 'gemini') {
    if (Object.keys(rawOpts).length) throw new Error('仅 Seedream 支持图层拆解')
    return { model, prompt, n, resolution, reference_images: refs }
  }

  for (const optKey of ['quality', 'background', 'output_format', 'frame_count', 'frame_duration_ms']) {
    if (rawOpts[optKey] === undefined && payload[optKey] !== undefined && payload[optKey] !== '') {
      rawOpts[optKey] = payload[optKey]
    }
  }
  const unknown = Object.keys(rawOpts).filter((k) => !OPENAI_OPTION_KEYS.has(k))
  if (unknown.length) throw new Error(`不支持的 OpenAI 参数：${unknown.join(', ')}`)

  const normalizedOpts: OpenAiImageOptions = {}
  const quality = String(rawOpts.quality ?? 'auto').trim().toLowerCase() as ImageQuality
  const allowedQualities = openAiQualityOptions(model)
  if (!allowedQualities.includes(quality)) throw new Error(`${model} 支持的质量档位为 ${allowedQualities.join(', ')}`)
  if (quality !== 'auto') normalizedOpts.quality = quality

  const background = String(rawOpts.background ?? 'auto').trim().toLowerCase() as OpenAiBackground
  if (!['auto', 'transparent', 'opaque'].includes(background)) throw new Error('OpenAI 背景仅支持 auto、transparent、opaque')
  if (background !== 'auto') normalizedOpts.background = background

  const outputFormat = String(rawOpts.output_format ?? 'auto').trim().toLowerCase() as OpenAiOutputFormat
  const allowedFormats = openAiOutputFormatOptions(model)
  if (!allowedFormats.includes(outputFormat)) throw new Error(`${model} 支持的输出格式为 ${allowedFormats.join(', ')}`)
  if (outputFormat !== 'auto') normalizedOpts.output_format = outputFormat

  if (background === 'transparent' && ['jpeg', 'svg'].includes(outputFormat)) {
    throw new Error('透明背景仅支持 PNG、WebP、GIF 或自动输出格式')
  }
  if (outputFormat === 'svg' && (n !== 1 || refs.length > 0)) {
    throw new Error('SVG 矢量输出仅支持文生图且单次生成 1 张')
  }

  for (const [optKey, low, high, errMsg] of [
    ['frame_count', 2, 16, 'GIF 总帧数须为 2 至 16 的整数'],
    ['frame_duration_ms', 20, 2000, 'GIF 单帧间隔须为 20 至 2000 毫秒的整数'],
  ] as const) {
    if (rawOpts[optKey] !== undefined && rawOpts[optKey] !== null && rawOpts[optKey] !== '') {
      if (outputFormat !== 'gif') throw new Error('仅 GIF 动图模式支持设置帧数与帧间隔')
      const num = Number(rawOpts[optKey])
      if (!Number.isInteger(num) || num < low || num > high) throw new Error(errMsg)
      normalizedOpts[optKey] = num
    }
  }

  return {
    model,
    prompt,
    n,
    resolution,
    reference_images: refs,
    ...(Object.keys(normalizedOpts).length ? { provider_options: normalizedOpts } : {}),
  }
}

type ImageOutput = { url?: string; base64?: string; mime?: string; size?: string; layer?: Record<string, unknown> }
const maxImageBytes = 64 * 1024 * 1024
const maxReferenceBytes = 32 * 1024 * 1024

async function readImage(response: Response, limit: number) {
  if (!response.ok) throw new Error('下载图片失败，HTTP ' + response.status)
  const length = Number(response.headers.get('Content-Length'))
  if (length > limit) throw new Error('图片超过大小限制')
  if (!response.body) throw new Error('下载的图片为空')
  const reader = response.body.getReader()
  const chunks: ArrayBuffer[] = []
  let total = 0
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      total += value.byteLength
      if (total > limit) {
        await reader.cancel()
        throw new Error('图片超过大小限制')
      }
      chunks.push(Uint8Array.from(value).buffer)
    }
  } finally { reader.releaseLock() }
  return new Blob(chunks, { type: response.headers.get('Content-Type') || '' })
}

async function externalImage(url: string, signal: AbortSignal, limit = maxImageBytes) {
  const [safeUrl] = seedreamReferences([url])
  const response = await fetch(safeUrl, { signal, credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer' })
  return readImage(response, limit)
}

async function inlineReference(blob: Blob): Promise<{ mimeType: string; data: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve({ mimeType: blob.type, data: String(reader.result).split(',')[1] })
    reader.onerror = () => reject(new Error('读取参考图失败'))
    reader.readAsDataURL(blob)
  })
}

async function imageBlob(blob: Blob) {
  if (!blob.size || blob.size > maxImageBytes) throw new Error('图片为空或超过 64 MiB')
  const bytes = new Uint8Array(await blob.slice(0, 2048).arrayBuffer())
  const header = String.fromCharCode(...bytes.slice(0, 64))
  let mime = ''
  if (header.startsWith('\x89PNG\r\n\x1a\n')) mime = 'image/png'
  else if (header.startsWith('\xff\xd8\xff')) mime = 'image/jpeg'
  else if (/^GIF8[79]a/.test(header)) mime = 'image/gif'
  else if (header.startsWith('RIFF') && header.slice(8, 12) === 'WEBP') mime = 'image/webp'
  else if (header.slice(4, 8) === 'ftyp' && /avif|avis/.test(header.slice(8))) mime = 'image/avif'
  else {
    const textHead = new TextDecoder().decode(bytes).replace(/^\uFEFF/, '').trimStart().toLowerCase()
    if (textHead.startsWith('<svg') || (textHead.startsWith('<?xml') && textHead.includes('<svg'))) mime = 'image/svg+xml'
  }
  if (!mime) throw new Error('不支持的图片内容')
  return blob.type === mime ? blob : blob.slice(0, blob.size, mime)
}

async function submission(body: ImageBody, signal: AbortSignal): Promise<{ path: string; data: BodyInit }> {
  const protocol = imageModelProtocol(body.model)
  if (protocol === 'seedream') return { path: SEEDREAM_TASKS, data: JSON.stringify(body) }
  const refs = body.reference_images || []
  const opts = body.provider_options || {}
  const params: Record<string, string | number> = { model: body.model, prompt: body.prompt!, n: body.n, size: body.resolution }
  if (protocol === 'openai') {
    for (const optKey of ['quality', 'background', 'output_format', 'frame_count', 'frame_duration_ms'] as const) {
      const val = opts[optKey]
      if (val !== undefined && val !== null && String(val) !== '' && val !== 'auto') params[optKey] = val
    }
  }
  if (protocol === 'openai' && !refs.length) return { path: '/v1/images/generations?async=true', data: JSON.stringify(params) }

  const form = new FormData()
  const parts: Array<Record<string, unknown>> = [{ text: body.prompt! }]
  let remainingBytes = maxReferenceBytes
  for (const [index, url] of refs.entries()) {
    const rawBlob = isDataImageUrl(url)
      ? await (await fetch(url)).blob()
      : await externalImage(url, signal, remainingBytes)
    if (rawBlob.size > remainingBytes) throw new Error('参考图总大小超过 32 MiB 限制')
    const blob = await imageBlob(rawBlob)
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(blob.type)) throw new Error('参考图仅支持 PNG、JPEG、WebP')
    remainingBytes -= blob.size
    if (protocol === 'openai') form.append(refs.length === 1 ? 'image' : 'image[]', blob, 'reference-' + (index + 1) + '.' + blob.type.split('/')[1])
    else parts.push({ inlineData: await inlineReference(blob) })
  }
  if (protocol === 'openai') {
    for (const [name, value] of Object.entries(params)) form.append(name, String(value))
    return { path: '/v1/images/edits?async=true', data: form }
  }
  const geminiImageConfig = geminiImageConfigForSize(body.resolution, body.model)
  return {
    path: '/v1beta/models/' + encodeURIComponent(body.model) + ':generateContent',
    data: JSON.stringify({ contents: [{ role: 'user', parts }], generationConfig: {
      responseModalities: ['TEXT', 'IMAGE'],
      ...(Object.keys(geminiImageConfig).length ? { imageConfig: geminiImageConfig } : {}),
    } }),
  }
}

function delayFor(response: Response, fallback: number) {
  const value = response.headers.get('Retry-After')?.trim()
  if (!value) return fallback
  if (/^\d+$/.test(value)) return Number(value) * 1000
  const when = Date.parse(value)
  return Number.isFinite(when) ? Math.max(0, when - Date.now()) : fallback
}

function waitForPoll(ms: number, signal: AbortSignal) {
  signal.throwIfAborted()
  if (ms <= 0) return Promise.resolve()
  return new Promise<void>((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal.reason) }
    const timer = setTimeout(() => { signal.removeEventListener('abort', abort); resolve() }, Math.min(ms, 0x7fffffff))
    signal.addEventListener('abort', abort, { once: true })
  })
}

function outputs(raw: any, seedream: boolean): ImageOutput[] {
  if (seedream) {
    const items = [raw?.images, raw?.data, raw?.urls].find((list) => Array.isArray(list) && list.length)
    if (items) return items.map((item: any) => typeof item === 'string' ? { url: item } : { url: item?.url, size: item?.size, layer: item?.layer })
  }
  if (Array.isArray(raw?.data) && raw.data.length) return raw.data.map((item: any) => ({ url: item?.url, base64: item?.b64_json }))
  const inline: ImageOutput[] = []
  for (const candidate of raw?.candidates || []) {
    for (const part of candidate?.content?.parts || []) {
      const item = part?.inlineData
      if (item?.mimeType?.startsWith('image/') && item.data) inline.push({ base64: item.data, mime: item.mimeType })
    }
  }
  if (!inline.length) throw new Error('生图任务没有返回图片')
  return inline
}

export async function requestImageOutputs(body: ImageBody, base: string, auth: RequestInit, signal: AbortSignal,
  rememberId: (id: string) => Promise<void>, responseError: (response: Response) => Promise<Error>) {
  const protocol = imageModelProtocol(body.model)
  const seedream = protocol === 'seedream'
  const usesSeedreamRelay = seedream && (body.reference_images || []).some((item) => isDataImageUrl(item))
  const { path, data } = await submission(body, signal)
  const headers = new Headers(auth.headers)
  if (typeof data === 'string') headers.set('Content-Type', 'application/json')
  let submitUrl = base + path
  let submitPayload = data
  if (usesSeedreamRelay) {
    const baseUrlObj = typeof window !== 'undefined' ? new URL(base, window.location.origin) : null
    const isPresetProxy = Boolean(baseUrlObj && baseUrlObj.origin === window.location.origin && /^\/api\/preset\/\d{1,2}$/.test(baseUrlObj.pathname))
    submitUrl = '/api/seedream-relay/submit'
    submitPayload = JSON.stringify({
      ...body,
      ...(isPresetProxy && baseUrlObj ? { upstream_preset: baseUrlObj.pathname } : {}),
    })
    headers.set('Content-Type', 'application/json')
  }
  let response = await fetch(submitUrl, { ...auth, method: 'POST', headers, body: submitPayload, signal })
  if (usesSeedreamRelay && (response.status === 404 || response.status === 405)) {
    throw new Error('当前部署未启用 Seedream 本地参考图中继，请改用公网图片链接，或切换 OpenAI / Gemini 模型直传本地图')
  }
  if (!response.ok) throw await responseError(response)
  let state = await response.json()
  const taskId = state?.task_id || state?.id
  if (protocol === 'gemini' && response.status === 200 && (Array.isArray(state?.candidates) || Array.isArray(state?.data))) {
    return { taskId: '', items: outputs(state, false) }
  }
  if (!seedream && response.status !== 202) throw new Error('网关未受理异步图片任务，HTTP ' + response.status)
  if (typeof taskId !== 'string' || !taskId.trim() || ['.', '..'].includes(taskId)) throw new Error('未返回有效的生图任务 ID')
  await rememberId(taskId)
  const pollUrl = base + (seedream ? SEEDREAM_TASKS : '/v1/images/generations') + '/' + encodeURIComponent(taskId)
  if (seedream && !state.status) state = { ...state, status: 'queued' }
  let fallback = seedream ? 0 : 2000
  let transientErrors = 0
  try {
    while (true) {
      if ((state.id && state.id !== taskId) || (state.task_id && state.task_id !== taskId)) throw new Error('生图任务响应的 ID 不匹配')
      if (state.status === 'completed') return { taskId, items: outputs(seedream ? state : state.result, seedream) }
      if (state.status === 'failed') throw new Error(state.error?.message || (typeof state.error === 'string' ? state.error : '生图任务失败'))
      if (!['queued', 'in_progress'].includes(state.status)) throw new Error('未知生图任务状态：' + (state.status || '缺失'))
      await waitForPoll(delayFor(response, fallback), signal)
      try {
        response = await fetch(pollUrl, { ...auth, cache: 'no-store', signal })
      } catch (error) {
        if (signal.aborted || ++transientErrors > 3) throw error
        await waitForPoll(1000 * transientErrors, signal)
        continue
      }
      if ([429, 502, 503, 504].includes(response.status) && ++transientErrors <= 3) {
        fallback = 1000 * transientErrors
        continue
      }
      if (!response.ok) throw await responseError(response)
      transientErrors = 0
      state = await response.json()
      if (!state?.status) throw new Error('生图任务未返回状态')
      fallback = 3000
    }
  } finally {
    if (usesSeedreamRelay) {
      void fetch('/api/seedream-relay/revoke', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ task_id: taskId }),
        credentials: 'same-origin',
        keepalive: true,
      }).catch(() => {})
    }
  }
}

export async function loadImageOutput(item: ImageOutput, seedream: boolean, base: string, taskId: string, index: number, auth: RequestInit, signal: AbortSignal) {
  if (item.base64) {
    if (typeof item.base64 !== 'string' || item.base64.length > Math.ceil(maxImageBytes / 3) * 4) throw new Error('无效的图片数据长度')
    const raw = atob(item.base64)
    const bytes = Uint8Array.from(raw, (ch) => ch.charCodeAt(0))
    return { blob: await imageBlob(new Blob([bytes], { type: item.mime || '' })), remoteUrl: '' }
  }
  if (seedream) {
    const target = seedreamOutputUrl(base, taskId, index, item.url)
    if (target.authenticated) {
      const response = await fetch(target.url, { ...auth, signal })
      return { blob: await imageBlob(await readImage(response, maxImageBytes)), remoteUrl: '' }
    }
  }
  if (!item.url?.startsWith('https://')) throw new Error('图片结果须为 HTTPS 公网地址')
  return { blob: await imageBlob(await externalImage(item.url, signal)), remoteUrl: item.url }
}
