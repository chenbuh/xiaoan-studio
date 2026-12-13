import DOMPurify from 'dompurify'
import MarkdownIt from 'markdown-it'
import { shallowRef } from 'vue'

/**
 * highlight.js（lib/common ≈ 290 KB）改成按需加载：
 * 首屏只保留 markdown-it + dompurify，代码高亮在第一次遇到代码块时才拉取。
 * `markdownReadyEpoch` 在渲染函数里被读取，因此高亮就绪后相关组件会自动重渲染一次。
 */
type HljsLike = {
  getLanguage: (name: string) => unknown
  highlight: (code: string, options: { language: string; ignoreIllegals?: boolean }) => { value: string }
  highlightAuto: (code: string, subset?: string[]) => { value: string; language?: string }
}

export const markdownReadyEpoch = shallowRef(0)

let hljs: HljsLike | null = null
let hljsLoading: Promise<void> | null = null

export function ensureMarkdownHighlighter(): void {
  if (hljs || hljsLoading) return
  hljsLoading = import('highlight.js/lib/common')
    .then((mod: any) => {
      hljs = (mod?.default ?? mod) as HljsLike
      markdownReadyEpoch.value += 1
    })
    .catch(() => {
      /* 高亮库加载失败时降级为纯文本代码块，不影响阅读 */
    })
}

function escapeHtml(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
}

const LANG_ALIASES: Record<string, string> = {
  html: 'xml',
  htm: 'xml',
  vue: 'xml',
  svg: 'xml',
  jsx: 'javascript',
  js: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  tsx: 'typescript',
  ts: 'typescript',
  py: 'python',
  sh: 'bash',
  zsh: 'bash',
  shell: 'bash',
  console: 'bash',
  yml: 'yaml',
  md: 'markdown',
  cs: 'csharp',
  golang: 'go',
  rs: 'rust',
  rb: 'ruby',
  kt: 'kotlin',
  objc: 'objectivec',
}

/**
 * Stabilize incomplete trailing Markdown tokens during SSE streaming so partial
 * fences (` ``` `), inline code (`` ` ``), or bold (`**`) markers never flicker.
 */
export function healStreamingMarkdown(raw: string, isStreaming = false): string {
  const normalized = String(raw || '').replace(/\r\n?/g, '\n')
  if (!isStreaming || !normalized) return normalized

  const fenceMatches = normalized.match(/^ {0,3}(?:```|~~~)/gm)
  if (fenceMatches && fenceMatches.length % 2 === 1) {
    return `${normalized}\n\`\`\``
  }

  let text = normalized
  text = text.replace(/(\*\*|~~|`)$/u, '')

  const lastBreak = text.lastIndexOf('\n\n')
  const head = lastBreak >= 0 ? text.slice(0, lastBreak + 2) : ''
  let tail = lastBreak >= 0 ? text.slice(lastBreak + 2) : text

  const lastNl = tail.lastIndexOf('\n')
  const linePrefix = lastNl >= 0 ? tail.slice(0, lastNl + 1) : ''
  let activeLine = lastNl >= 0 ? tail.slice(lastNl + 1) : tail
  const inlineTicks = activeLine.match(/(?<!`)`(?!`)/g)
  if (inlineTicks && inlineTicks.length % 2 === 1) {
    activeLine += '`'
  }
  tail = linePrefix + activeLine

  const strippedCode = tail.replace(/`[^`]*`/g, '')
  const boldCount = (strippedCode.match(/\*\*/g) || []).length
  if (boldCount % 2 === 1) {
    tail += '**'
  }

  const strikeCount = (strippedCode.match(/~~/g) || []).length
  if (strikeCount % 2 === 1) {
    tail += '~~'
  }

  return head + tail
}

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
  typographer: false,
})

md.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx]
  const rawLang = (token.info || '').trim().split(/\s+/)[0] || ''
  const lowerLang = rawLang.toLowerCase()
  const resolvedLang = LANG_ALIASES[lowerLang] || lowerLang
  const codeContent = token.content.replace(/\n$/, '')
  let highlightedHtml = ''
  let displayLang = lowerLang || 'code'

  ensureMarkdownHighlighter()
  try {
    if (hljs && resolvedLang && hljs.getLanguage(resolvedLang)) {
      highlightedHtml = hljs.highlight(codeContent, { language: resolvedLang, ignoreIllegals: true }).value
      displayLang = lowerLang
    } else if (hljs && !resolvedLang && codeContent.length > 0 && codeContent.length < 12000) {
      const auto = hljs.highlightAuto(codeContent, [
        'xml',
        'javascript',
        'typescript',
        'python',
        'json',
        'css',
        'bash',
        'sql',
        'yaml',
      ])
      highlightedHtml = auto.value
      if (auto.language) {
        displayLang = auto.language === 'xml' ? 'html' : auto.language
      }
    } else {
      highlightedHtml = escapeHtml(codeContent)
    }
  } catch {
    highlightedHtml = escapeHtml(codeContent)
  }

  const safeLang = escapeHtml(displayLang.slice(0, 28) || 'code')
  const encoded = encodeURIComponent(codeContent)
  return (
    `<div class="ka-md-codeblock">`
    + `<div class="ka-md-codehead">`
    + `<span class="ka-md-codelang">${safeLang}</span>`
    + `<button type="button" class="ka-md-copy-btn" data-copy-code="${encoded}">复制</button>`
    + `</div>`
    + `<pre><code class="hljs">${highlightedHtml}</code></pre>`
    + `</div>`
  )
}

md.renderer.rules.table_open = () => '<div class="ka-md-table-wrap"><table>'
md.renderer.rules.table_close = () => '</table></div>'

const defaultLinkOpen = md.renderer.rules.link_open
  || ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet('target', '_blank')
  tokens[idx].attrSet('rel', 'noopener noreferrer')
  return defaultLinkOpen(tokens, idx, options, env, self)
}

export function normalizeThinkingMarkdown(raw: string): string {
  let text = String(raw || '').replace(/\r\n?/g, '\n').trim()
  if (!text) return ''

  // Split glued OpenAI / Codex reasoning summary chunks like `**标题A****标题B**`
  text = text.replace(/\*\*([^\n*]+?)\*\*\s*(?=\*\*)/g, '**$1**\n\n')
  // Split `**短标题**紧贴正文` onto clean lines when no punctuation separates them
  text = text.replace(/(^|\n)\*\*([^\n*]{2,32}?)\*\*(?=[^\s\n*.,，。!！?？:：;；、)）\]])/g, '$1**$2**\n')

  const blocks = text.split(/\n{2,}/).map((b) => b.trim()).filter(Boolean)
  if (!blocks.length) return ''

  const milestoneRe = /^\*\*([^*\n]{1,64})\*\*$/
  const allMilestones = blocks.length > 1 && blocks.every((b) => milestoneRe.test(b))

  if (allMilestones) {
    const deduped: string[] = []
    for (const b of blocks) {
      const title = (b.match(milestoneRe)?.[1] || '').trim()
      if (!title) continue
      const norm = title.replace(/^(我正|正在|先|接下来)/u, '').trim()
      const prev = deduped[deduped.length - 1]
      const prevNorm = prev ? prev.replace(/^(我正|正在|先|接下来)/u, '').trim() : ''
      if (prev && (prev === title || (norm.length >= 4 && prevNorm === norm))) {
        continue
      }
      deduped.push(title)
    }
    return deduped.map((t) => `- ${t}`).join('\n')
  }

  // Also collapse adjacent duplicate standalone bold milestones in mixed prose
  const cleanedBlocks: string[] = []
  let prevBoldNorm = ''
  for (const b of blocks) {
    const m = b.match(milestoneRe)
    if (m) {
      const title = m[1].trim()
      const norm = title.replace(/^(我正|正在|先|接下来)/u, '').trim()
      if (prevBoldNorm && (prevBoldNorm === title || (norm.length >= 4 && prevBoldNorm === norm))) {
        continue
      }
      prevBoldNorm = norm || title
      cleanedBlocks.push(`**${title}**`)
    } else {
      prevBoldNorm = ''
      cleanedBlocks.push(b)
    }
  }
  return cleanedBlocks.join('\n\n')
}

export function extractActiveThinkingHeadline(raw: string): string {
  const norm = normalizeThinkingMarkdown(raw)
  if (!norm) return ''
  const boldMatches = [...norm.matchAll(/\*\*([^*\n]{2,40})\*\*/g)]
  if (boldMatches.length) {
    const lastTitle = boldMatches[boldMatches.length - 1][1].trim()
    return lastTitle.length > 22 ? `${lastTitle.slice(0, 21)}…` : lastTitle
  }
  const lines = norm
    .split('\n')
    .map((l) => l.replace(/^[-*#>+\d.\s`]+/, '').replace(/\*\*/g, '').trim())
    .filter(Boolean)
  if (!lines.length) return ''
  const tail = lines[lines.length - 1]
  return tail.length > 22 ? `${tail.slice(0, 21)}…` : tail
}

export function renderThinkingHtml(raw: string, isStreaming = false): string {
  const normalized = normalizeThinkingMarkdown(raw)
  if (!normalized) return ''
  const source = healStreamingMarkdown(normalized, isStreaming)
  if (!source.trim()) return ''
  const unsafeHtml = md.render(source)
  return DOMPurify.sanitize(unsafeHtml, {
    ADD_ATTR: ['target', 'rel', 'data-copy-code'],
  })
}

export function renderMarkdownHtml(raw: string, isStreaming = false): string {
  // 读取一次版本号：highlight.js 异步就绪后会自增，触发宿主组件重渲染一次
  void markdownReadyEpoch.value
  const source = healStreamingMarkdown(raw, isStreaming)
  if (!source.trim()) return ''
  const unsafeHtml = md.render(source)
  return DOMPurify.sanitize(unsafeHtml, {
    ADD_ATTR: ['target', 'rel', 'data-copy-code'],
  })
}

export function renderPromptPreviewHtml(raw: string): { html: string; isStructured: boolean } {
  // 同样读取版本号，保证高亮库就绪后预览区重渲染
  void markdownReadyEpoch.value
  ensureMarkdownHighlighter()
  const source = String(raw || '').replace(/\r\n?/g, '\n')
  const trimmed = source.trim()
  if (
    trimmed.length > 2
    && trimmed.length < 24000
    && ((trimmed.startsWith('{') && trimmed.endsWith('}')) || (trimmed.startsWith('[') && trimmed.endsWith(']')))
  ) {
    try {
      const highlighted = hljs
        ? hljs.highlight(trimmed, { language: 'json', ignoreIllegals: true }).value
        : escapeHtml(trimmed)
      return {
        html: `<code class="hljs">${DOMPurify.sanitize(highlighted)}</code>`,
        isStructured: true,
      }
    } catch {
      // Fall back to escaped plain text below.
    }
  }
  return {
    html: escapeHtml(source),
    isStructured: false,
  }
}
