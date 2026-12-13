/**
 * Client-side cover image pre-compression before uploading to the server.
 * Animated GIFs are preserved verbatim; static images are resized and encoded to WebP.
 */

export interface ImageCompressOptions {
  maxSide?: number
  quality?: number
  maxInputBytes?: number
  maxOutputBytes?: number
}

function readAsDataUrl(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(new Error('无法读取图片文件'))
    reader.readAsDataURL(file)
  })
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => resolve(img)
    img.onerror = () => reject(new Error('图片解码失败'))
    img.src = url
  })
}

export async function compressImageFileToDataUrl(
  file: File,
  opts: ImageCompressOptions = {},
): Promise<string> {
  const maxSide = opts.maxSide ?? 1440
  const quality = opts.quality ?? 0.84
  const maxInputBytes = opts.maxInputBytes ?? 20 * 1024 * 1024
  const maxOutputBytes = opts.maxOutputBytes ?? 8 * 1024 * 1024

  if (file.size > maxInputBytes) {
    throw new Error(`图片文件不能超过 ${Math.round(maxInputBytes / (1024 * 1024))} MiB`)
  }

  // Keep GIF intact so animated covers stay animated
  if (file.type === 'image/gif' || /\.gif$/i.test(file.name)) {
    if (file.size > maxOutputBytes) {
      throw new Error(`GIF 图片不能超过 ${Math.round(maxOutputBytes / (1024 * 1024))} MiB`)
    }
    return readAsDataUrl(file)
  }

  const rawDataUrl = await readAsDataUrl(file)
  if (!rawDataUrl.startsWith('data:image/')) {
    throw new Error('请选择有效的图片文件')
  }

  try {
    const img = await loadImage(rawDataUrl)
    const width = img.naturalWidth || img.width
    const height = img.naturalHeight || img.height
    if (!width || !height) return rawDataUrl

    const longest = Math.max(width, height)
    const scale = longest > maxSide ? maxSide / longest : 1
    const targetW = Math.max(1, Math.round(width * scale))
    const targetH = Math.max(1, Math.round(height * scale))

    const canvas = document.createElement('canvas')
    canvas.width = targetW
    canvas.height = targetH
    const ctx = canvas.getContext('2d')
    if (!ctx) return rawDataUrl
    ctx.drawImage(img, 0, 0, targetW, targetH)

    const webpDataUrl = canvas.toDataURL('image/webp', quality)
    if (webpDataUrl.startsWith('data:image/webp')) {
      const needsResize = longest > maxSide
      if ((needsResize || webpDataUrl.length < rawDataUrl.length) && webpDataUrl.length <= maxOutputBytes * 1.4) {
        return webpDataUrl
      }
    }
  } catch {
    // Fallback to raw Data URL if browser WebP encoding fails; server Pillow still compresses cleanly.
  }

  if (file.size > maxOutputBytes) {
    throw new Error(`封面图片压缩后仍超过 ${Math.round(maxOutputBytes / (1024 * 1024))} MiB，请更换小尺寸图片`)
  }
  return rawDataUrl
}
