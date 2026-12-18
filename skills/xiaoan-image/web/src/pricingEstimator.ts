import type { CatalogModelEntry } from './imageModels'

export type PricingConnectionLike = {
  id?: string
  name?: string
  base_url?: string
  is_preset?: boolean
  readonly?: boolean
  models?: string[]
  video_models?: string[]
  chat_models?: string[]
  all_models?: string[]
  detected_groups?: string[]
}

export type SitePricingCatalog = {
  base_url: string
  groups: Record<string, string>
  group_ratios: Record<string, number>
  models: Map<string, CatalogModelEntry>
}

export type CostEstimateResult = {
  kind: 'exact' | 'min_plus' | 'range' | 'token' | 'preset' | 'unknown'
  minUsd?: number
  maxUsd?: number
  /** Short suffix suitable inside CTA button, e.g. "消耗 $1.50" */
  ctaSuffix: string
  /** Optional tooltip breakdown */
  tooltip: string
}

type ExprToken =
  | { type: 'num'; value: number }
  | { type: 'str'; value: string }
  | { type: 'ident'; value: string }
  | { type: 'op'; value: string }
  | { type: 'punc'; value: string }

const TOKEN_BILLING_VARS = new Set([
  'p', 'c', 'cr', 'cc', 'cc1h', 'cc12h', 'img', 'img_cr', 'img_o', 'ai', 'ao',
])

function tokenizeExpr(src: string): ExprToken[] {
  const tokens: ExprToken[] = []
  let i = 0
  const n = src.length
  while (i < n) {
    const ch = src[i]
    if (/\s/.test(ch)) {
      i += 1
      continue
    }
    if (ch === '"' || ch === "'") {
      const quote = ch
      i += 1
      let buf = ''
      while (i < n && src[i] !== quote) {
        if (src[i] === '\\' && i + 1 < n) {
          i += 1
          buf += src[i]
        } else {
          buf += src[i]
        }
        i += 1
      }
      i += 1
      tokens.push({ type: 'str', value: buf })
      continue
    }
    if (/[0-9]/.test(ch) || (ch === '.' && i + 1 < n && /[0-9]/.test(src[i + 1]))) {
      let start = i
      i += 1
      while (i < n && /[0-9.]/.test(src[i])) i += 1
      if (i < n && (src[i] === 'e' || src[i] === 'E')) {
        i += 1
        if (i < n && (src[i] === '+' || src[i] === '-')) i += 1
        while (i < n && /[0-9]/.test(src[i])) i += 1
      }
      tokens.push({ type: 'num', value: Number(src.slice(start, i)) })
      continue
    }
    if (/[A-Za-z_]/.test(ch)) {
      const start = i
      i += 1
      while (i < n && /[A-Za-z0-9_]/.test(src[i])) i += 1
      tokens.push({ type: 'ident', value: src.slice(start, i) })
      continue
    }
    const two = src.slice(i, i + 2)
    if (['==', '!=', '<=', '>=', '&&', '||'].includes(two)) {
      tokens.push({ type: 'op', value: two })
      i += 2
      continue
    }
    if (['+', '-', '*', '/', '<', '>', '!'].includes(ch)) {
      tokens.push({ type: 'op', value: ch })
      i += 1
      continue
    }
    if (['(', ')', ',', '?', ':'].includes(ch)) {
      tokens.push({ type: 'punc', value: ch })
      i += 1
      continue
    }
    throw new Error(`Unexpected char: ${ch}`)
  }
  return tokens
}

type EvalContext = {
  facts: Record<string, any>
  vars: Record<string, any>
  params: Record<string, any>
  usedTokenVar: boolean
  usedUnknownRefSeconds: boolean
}

class ExprEvaluator {
  private pos = 0
  private readonly tokens: ExprToken[]
  private readonly ctx: EvalContext

  constructor(tokens: ExprToken[], ctx: EvalContext) {
    this.tokens = tokens
    this.ctx = ctx
  }

  private peek(): ExprToken | undefined {
    return this.tokens[this.pos]
  }

  private consume(): ExprToken {
    const tok = this.tokens[this.pos]
    if (!tok) throw new Error('Unexpected end of expression')
    this.pos += 1
    return tok
  }

  private matchOp(val: string): boolean {
    const t = this.peek()
    if (t && t.type === 'op' && t.value === val) {
      this.pos += 1
      return true
    }
    return false
  }

  private matchPunc(val: string): boolean {
    const t = this.peek()
    if (t && t.type === 'punc' && t.value === val) {
      this.pos += 1
      return true
    }
    return false
  }

  parseExpression(): any {
    const cond = this.parseOr()
    if (this.matchPunc('?')) {
      const truthy = this.parseExpression()
      if (!this.matchPunc(':')) throw new Error('Expected : in ternary')
      const falsy = this.parseExpression()
      return Boolean(cond) ? truthy : falsy
    }
    return cond
  }

  private parseOr(): any {
    let left = this.parseAnd()
    while (this.matchOp('||')) {
      const right = this.parseAnd()
      left = Boolean(left) || Boolean(right)
    }
    return left
  }

  private parseAnd(): any {
    let left = this.parseComparison()
    while (this.matchOp('&&')) {
      const right = this.parseComparison()
      left = Boolean(left) && Boolean(right)
    }
    return left
  }

  private parseComparison(): any {
    let left = this.parseAdd()
    while (true) {
      const t = this.peek()
      if (!t || t.type !== 'op' || !['==', '!=', '<=', '>=', '<', '>'].includes(t.value)) break
      const op = this.consume().value
      const right = this.parseAdd()
      if (op === '==' || op === '!=') {
        const eq = (typeof left === 'string' && typeof right === 'string')
          ? left.trim().toLowerCase() === right.trim().toLowerCase()
          : left === right
        left = op === '==' ? eq : !eq
      } else if (op === '<=') left = Number(left) <= Number(right)
      else if (op === '>=') left = Number(left) >= Number(right)
      else if (op === '<') left = Number(left) < Number(right)
      else if (op === '>') left = Number(left) > Number(right)
    }
    return left
  }

  private parseAdd(): any {
    let left = this.parseMul()
    while (true) {
      if (this.matchOp('+')) {
        const right = this.parseMul()
        left = Number(left) + Number(right)
      } else if (this.matchOp('-')) {
        const right = this.parseMul()
        left = Number(left) - Number(right)
      } else {
        break
      }
    }
    return left
  }

  private parseMul(): any {
    let left = this.parseUnary()
    while (true) {
      if (this.matchOp('*')) {
        const right = this.parseUnary()
        left = Number(left) * Number(right)
      } else if (this.matchOp('/')) {
        const right = this.parseUnary()
        const denom = Number(right)
        left = denom === 0 ? 0 : Number(left) / denom
      } else {
        break
      }
    }
    return left
  }

  private parseUnary(): any {
    if (this.matchOp('!')) return !Boolean(this.parseUnary())
    if (this.matchOp('-')) return -Number(this.parseUnary())
    if (this.matchOp('+')) return Number(this.parseUnary())
    return this.parsePrimary()
  }

  private parsePrimary(): any {
    if (this.matchPunc('(')) {
      const val = this.parseExpression()
      if (!this.matchPunc(')')) throw new Error('Expected )')
      return val
    }
    const tok = this.consume()
    if (tok.type === 'num' || tok.type === 'str') return tok.value
    if (tok.type === 'ident') {
      const name = tok.value
      if (name === 'true') return true
      if (name === 'false') return false
      if (this.matchPunc('(')) {
        const args: any[] = []
        if (!this.matchPunc(')')) {
          args.push(this.parseExpression())
          while (this.matchPunc(',')) {
            args.push(this.parseExpression())
          }
          if (!this.matchPunc(')')) throw new Error('Expected ) after args')
        }
        return this.callFunc(name, args)
      }
      if (TOKEN_BILLING_VARS.has(name)) {
        this.ctx.usedTokenVar = true
        return 0
      }
      if (name in this.ctx.vars) return this.ctx.vars[name]
      if (name in this.ctx.facts) return this.ctx.facts[name]
      return 0
    }
    throw new Error(`Unexpected token: ${tok.value}`)
  }

  private callFunc(name: string, args: any[]): any {
    if (name === 'tier') return Number(args[1] ?? args[0] ?? 0)
    if (name === 'fixed') return Number(args[0] ?? 0)
    if (name === 'max') return Math.max(...args.map(Number))
    if (name === 'min') return Math.min(...args.map(Number))
    if (name === 'param') return this.ctx.params[String(args[0] ?? '')] ?? ''
    if (name === 'u') {
      const key = String(args[0] ?? '').trim()
      if ((key === 'video_ref_seconds' || key === 'input_video_seconds') && this.ctx.facts.__has_unknown_ref_video_duration) {
        this.ctx.usedUnknownRefSeconds = true
      }
      return key in this.ctx.facts ? this.ctx.facts[key] : 0
    }
    return 0
  }
}

function evaluateSingleBillingExpr(rawExpr: string, ctx: EvalContext): number | null {
  let clean = String(rawExpr || '').trim()
  if (!clean) return null
  if (/^v\d+:/i.test(clean)) clean = clean.replace(/^v\d+:/i, '').trim()
  const segments = clean.split('|||').map((s) => s.trim()).filter(Boolean)
  if (!segments.length) return null

  try {
    let total = 1
    for (let idx = 0; idx < segments.length; idx += 1) {
      const tokens = tokenizeExpr(segments[idx])
      const evaluator = new ExprEvaluator(tokens, ctx)
      const val = Number(evaluator.parseExpression())
      if (!Number.isFinite(val) || val < 0) return null
      total = idx === 0 ? val : total * val
    }
    if (ctx.usedTokenVar) return null
    return total
  } catch {
    return null
  }
}

function estimateSeedanceTokens(seconds: number, resolution: string): number {
  const res = String(resolution || '720p').toLowerCase()
  const dims = res === '480p'
    ? [854, 480]
    : res === '1080p'
      ? [1920, 1080]
      : res === '4k'
        ? [3840, 2160]
        : [1280, 720]
  return (Math.max(1, seconds) * dims[0] * dims[1] * 24) / 1024
}

export function formatUsdAmount(usd: number): string {
  if (!Number.isFinite(usd) || usd < 0) return '$0.00'
  if (usd === 0) return '$0.00'
  if (usd >= 1) {
    const fixed2 = usd.toFixed(2)
    const fixed3 = usd.toFixed(3)
    return Math.abs(Number(fixed2) - usd) < 0.0005 ? `$${fixed2}` : `$${fixed3.replace(/0+$/, '')}`
  }
  if (usd >= 0.01) {
    const fixed4 = usd.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')
    const parts = fixed4.split('.')
    const dec = (parts[1] || '').padEnd(2, '0')
    return `$${parts[0]}.${dec}`
  }
  return `$${usd.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')}`
}

/**
 * Determine which enable_groups of `modelEntry` this specific connection key can route to.
 * Uses exact Jaccard set matching on the connection's synced model list + connection name hints
 * so single-group tokens resolve to a single exact group_ratio even on multi-group models.
 */
export function resolveCandidateGroupRatios(
  modelEntry: CatalogModelEntry,
  connection: PricingConnectionLike | null | undefined,
  catalog: SitePricingCatalog | null | undefined,
): { ratios: number[]; groupNames: string[] } {
  const modelGroups = Array.isArray(modelEntry.groups) && modelEntry.groups.length ? modelEntry.groups : []
  const ratioMap = catalog?.group_ratios || {}
  if (!modelGroups.length) return { ratios: [1], groupNames: [] }

  // If the model belongs to only 1 group (90%+ of image/video models), group ratio is unambiguous!
  if (modelGroups.length === 1) {
    const g = modelGroups[0]
    const r = typeof ratioMap[g] === 'number' ? ratioMap[g] : 1
    return { ratios: [r], groupNames: [g] }
  }

  let candidates = [...modelGroups]

  if (connection && catalog && catalog.models.size > 0) {
    // 1) Check if connection name explicitly names one of the model's groups (e.g. "gpt-image ad", "codex")
    const connName = String(connection.name || '').trim().toLowerCase()
    if (connName) {
      const exactNamed = candidates.filter((g) => connName === g.toLowerCase())
      if (exactNamed.length === 1) {
        candidates = exactNamed
      } else {
        // Check distinctive sub-group match (longest group name contained in connection name)
        const sortedByLen = [...candidates].sort((a, b) => b.length - a.length)
        const subHit = sortedByLen.find((g) => connName.includes(g.toLowerCase()))
        if (subHit && (subHit.length > 9 || !candidates.some((other) => other !== subHit && other.toLowerCase().includes(subHit.toLowerCase())))) {
          candidates = [subHit]
        }
      }
    }

    // 2) Jaccard set similarity against connection's synced /v1/models list
    if (candidates.length > 1) {
      const rawConnModels = [
        ...(connection.all_models || []),
        ...(connection.models || []),
        ...(connection.video_models || []),
        ...(connection.chat_models || []),
      ]
      const knownConnModels = Array.from(
        new Set(rawConnModels.map((m) => String(m || '').trim().toLowerCase()).filter((m) => catalog.models.has(m))),
      )
      if (knownConnModels.length > 0) {
        const groupSizes = new Map<string, number>()
        for (const entry of catalog.models.values()) {
          for (const g of entry.groups || []) {
            groupSizes.set(g, (groupSizes.get(g) || 0) + 1)
          }
        }
        const connSet = new Set(knownConnModels)
        const exactGroupMatches: string[] = []
        for (const [gName, gTotal] of groupSizes.entries()) {
          let hits = 0
          for (const entry of catalog.models.values()) {
            if (entry.groups?.includes(gName) && connSet.has(entry.id.toLowerCase())) {
              hits += 1
            }
          }
          const union = gTotal + knownConnModels.length - hits
          const jaccard = union > 0 ? hits / union : 0
          if (jaccard >= 0.88) {
            exactGroupMatches.push(gName)
          }
        }
        const intersectedExact = candidates.filter((g) => exactGroupMatches.includes(g))
        if (intersectedExact.length > 0) {
          candidates = intersectedExact
        } else if (Array.isArray(connection.detected_groups) && connection.detected_groups.length) {
          const detSet = new Set(connection.detected_groups.map((g) => g.trim()))
          const intersectedDet = candidates.filter((g) => detSet.has(g))
          if (intersectedDet.length > 0) candidates = intersectedDet
        }
      }
    }
  }

  const ratios: number[] = []
  for (const g of candidates) {
    const r = typeof ratioMap[g] === 'number' ? ratioMap[g] : 1
    if (!ratios.some((existing) => Math.abs(existing - r) < 1e-9)) {
      ratios.push(r)
    }
  }
  ratios.sort((a, b) => a - b)
  return { ratios: ratios.length ? ratios : [1], groupNames: candidates }
}

export function estimateVideoJobCost(opts: {
  model: string
  resolution: string
  seconds: number
  inputImageCount?: number
  refVideoSeconds?: number
  hasUnknownRefVideoDuration?: boolean
  connection?: PricingConnectionLike | null
  catalog?: SitePricingCatalog | null
}): CostEstimateResult {
  if (opts.connection?.is_preset) {
    return {
      kind: 'preset',
      ctaSuffix: '体验通道 限1并发',
      tooltip: '当前使用公共免费体验通道（限制单任务 1 并发）；填入个人密钥即可解锁 16 并发与多模型并行生成',
    }
  }
  const modelKey = String(opts.model || '').trim().toLowerCase()
  if (modelKey === 'happywan') {
    return { kind: 'unknown', ctaSuffix: '', tooltip: '按所选清晰度的每秒单价结算。计费秒数为实际输出秒数，加上所有参考视频总时长四舍五入后的秒数。' }
  }
  if (modelKey.startsWith('sdj-2.6')) {
    return { kind: 'unknown', ctaSuffix: '', tooltip: '按分辨率、是否带参考视频和输出秒数计费。延长仅计新增片段。' }
  }
  if (modelKey === 'kling-4.5-preview' || modelKey === 'gemini-omni-1.2-flash') {
    return { kind: 'unknown', ctaSuffix: '', tooltip: '按所选分辨率的每秒单价和成片秒数计费。' }
  }
  if (modelKey.startsWith('sdj-')) {
    return { kind: 'unknown', ctaSuffix: '', tooltip: '按所选模型、分辨率和实际成片秒数结算；480p/720p 携带参考视频不额外收费，1080p/4k 携带参考视频按实际成片秒数加收。' }
  }
  const entry = opts.catalog?.models.get(modelKey)
  if (!entry) {
    return { kind: 'unknown', ctaSuffix: '', tooltip: '' }
  }

  const seconds = Math.max(1, Number(opts.seconds) || 5)
  const res = String(opts.resolution || '720p').trim().toLowerCase()
  const refVidSec = Math.max(0, Number(opts.refVideoSeconds) || 0)

  const ctx: EvalContext = {
    facts: {
      resolution: res,
      seconds,
      requests: 1,
      input_images: Math.max(0, Number(opts.inputImageCount) || 0),
      video_ref_seconds: refVidSec,
      input_video_seconds: refVidSec,
      video_input: refVidSec > 0 || opts.hasUnknownRefVideoDuration ? 'video' : 'none',
      generate_audio: true,
      moderated: false,
      tokens: estimateSeedanceTokens(seconds, res),
      __has_unknown_ref_video_duration: Boolean(opts.hasUnknownRefVideoDuration),
    },
    vars: { image_count: 1 },
    params: { resolution: res, seconds },
    usedTokenVar: false,
    usedUnknownRefSeconds: false,
  }

  let baseUsd: number | null = null
  const expr = String(entry.billing_expr || '').trim() || String(entry.billing_plugin_variants?.[0]?.billing_expr || '').trim()
  if (expr) {
    baseUsd = evaluateSingleBillingExpr(expr, ctx)
    if (ctx.usedTokenVar) {
      return { kind: 'token', ctaSuffix: '按量计费', tooltip: `${entry.id} 按实际生成 Token 结算` }
    }
  }
  if (baseUsd === null && Number(entry.quota_type) === 1 && Number(entry.model_price) > 0) {
    baseUsd = Number(entry.model_price)
  }
  if (baseUsd === null || !Number.isFinite(baseUsd)) {
    return { kind: 'unknown', ctaSuffix: '', tooltip: '' }
  }

  const { ratios, groupNames } = resolveCandidateGroupRatios(entry, opts.connection, opts.catalog)
  const minUsd = baseUsd * ratios[0]
  const maxUsd = baseUsd * ratios[ratios.length - 1]
  const plus = ctx.usedUnknownRefSeconds ? '+' : ''

  if (ratios.length > 1 && Math.abs(maxUsd - minUsd) >= 0.0005) {
    return {
      kind: 'range',
      minUsd,
      maxUsd,
      ctaSuffix: `消耗 ${formatUsdAmount(minUsd)}~${formatUsdAmount(maxUsd)}${plus}`,
      tooltip: `当前密钥可路由多个分组（${groupNames.join(' / ')}），${res.toUpperCase()} / ${seconds}s`,
    }
  }

  const amt = `${formatUsdAmount(minUsd)}${plus}`
  return {
    kind: ctx.usedUnknownRefSeconds ? 'min_plus' : 'exact',
    minUsd,
    maxUsd: minUsd,
    ctaSuffix: `消耗 ${amt}`,
    tooltip: ctx.usedUnknownRefSeconds
      ? `${res.toUpperCase()} / ${seconds}s 基础消耗 ${formatUsdAmount(minUsd)}（外链参考视频按实际秒数附加计费）`
      : `${res.toUpperCase()} / ${seconds}s 预计消耗 ${amt}`,
  }
}
