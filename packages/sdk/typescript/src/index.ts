/**
 * Custodium TypeScript SDK (Phase 17) — server-side only.
 *
 * Machine-key HMAC-SHA256 auth matching docs/api/hmac-test-vectors.md.
 * Amounts are integer base-unit strings (never JS Number for money).
 * The SDK holds no custody keys and cannot sign chain transactions.
 */
import { createHash, createHmac, randomUUID, timingSafeEqual } from 'node:crypto'

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown
  readonly correlationId: string | null
  constructor(status: number, detail: unknown, correlationId: string | null = null) {
    super(`Custodium API error ${status}: ${JSON.stringify(detail)}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.correlationId = correlationId
  }
}
export class AuthenticationError extends ApiError {}
export class NotFoundError extends ApiError {}
export class ConflictError extends ApiError {}
export class ValidationError extends ApiError {}
export class RateLimitError extends ApiError {}
export class ServerError extends ApiError {}

const ERROR_TYPES: Record<number, typeof ApiError> = {
  401: AuthenticationError,
  403: AuthenticationError,
  404: NotFoundError,
  409: ConflictError,
  422: ValidationError,
  429: RateLimitError,
}

export function signRequest(
  secret: string, method: string, pathWithQuery: string,
  timestamp: string, nonce: string, body: string,
): string {
  const canonical = [
    method.toUpperCase(), pathWithQuery, timestamp, nonce,
    createHash('sha256').update(body).digest('hex'),
  ].join('\n')
  return createHmac('sha256', secret).update(canonical).digest('hex')
}

export function verifyWebhook(
  secret: string, signatureHeader: string, rawBody: string,
  options: { toleranceSeconds?: number; now?: number } = {},
): boolean {
  const parts = Object.fromEntries(
    signatureHeader.split(',').filter((p) => p.includes('='))
      .map((p) => p.split('=', 2) as [string, string]),
  )
  const timestamp = parts.t ?? ''
  const supplied = parts.v1 ?? ''
  if (!/^\d+$/.test(timestamp) || !supplied) return false
  const now = options.now ?? Math.floor(Date.now() / 1000)
  if (Math.abs(now - Number(timestamp)) > (options.toleranceSeconds ?? 300)) return false
  const expected = createHmac('sha256', secret)
    .update(`${timestamp}.${rawBody}`).digest('hex')
  const a = Buffer.from(expected)
  const b = Buffer.from(supplied)
  return a.length === b.length && timingSafeEqual(a, b)
}

export interface Withdrawal {
  id: string
  wallet_id: string
  network: string
  asset: string
  destination_address: string
  /** Integer base units, exact string. */
  amount: string
  status: string
  approvals_required: number
  approvals_received: number
  chain_tx_hash: string
  created_at: string
  [key: string]: unknown
}

export interface Wallet {
  id: string
  project_id: string
  label: string
  external_customer_id: string
  purpose?: string
  group_label?: string
  status: string
  [key: string]: unknown
}

export interface ClientOptions {
  baseUrl: string
  apiKeyId: string
  apiSecret: string
  timeoutMs?: number
  maxRetries?: number
  fetchFn?: typeof fetch
  sleep?: (ms: number) => Promise<void>
}

export class CustodiumClient {
  private readonly baseUrl: string
  private readonly apiKeyId: string
  private readonly apiSecret: string
  private readonly timeoutMs: number
  private readonly maxRetries: number
  private readonly fetchFn: typeof fetch
  private readonly sleep: (ms: number) => Promise<void>

  constructor(options: ClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/$/, '')
    this.apiKeyId = options.apiKeyId
    this.apiSecret = options.apiSecret
    this.timeoutMs = options.timeoutMs ?? 30_000
    this.maxRetries = options.maxRetries ?? 2
    this.fetchFn = options.fetchFn ?? fetch
    this.sleep = options.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms)))
  }

  async request<T>(
    method: string, path: string,
    options: {
      query?: Record<string, string | undefined>
      body?: Record<string, unknown>
      idempotencyKey?: string
    } = {},
  ): Promise<T> {
    const verb = method.toUpperCase()
    const query = new URLSearchParams(
      Object.entries(options.query ?? {}).filter(([, v]) => v !== undefined) as [string, string][],
    ).toString()
    const pathWithQuery = query ? `${path}?${query}` : path
    const body = options.body === undefined ? '' : JSON.stringify(options.body)
    const signedPath = new URL(this.baseUrl).pathname.replace(/\/$/, '') + pathWithQuery
    const retryable = verb === 'GET' || options.idempotencyKey !== undefined
    let attempt = 0
    for (;;) {
      const timestamp = String(Math.floor(Date.now() / 1000))
      const nonce = randomUUID().replaceAll('-', '')
      const headers: Record<string, string> = {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-Api-Key-Id': this.apiKeyId,
        'X-Timestamp': timestamp,
        'X-Nonce': nonce,
        'X-Signature': signRequest(this.apiSecret, verb, signedPath, timestamp, nonce, body),
      }
      if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
      let response: Response
      try {
        response = await this.fetchFn(this.baseUrl + pathWithQuery, {
          method: verb,
          headers,
          body: verb === 'GET' ? undefined : body,
          signal: AbortSignal.timeout(this.timeoutMs),
        })
      } catch (cause) {
        if (retryable && attempt < this.maxRetries) {
          attempt += 1
          await this.sleep(Math.min(2 ** attempt, 8) * 1000)
          continue
        }
        throw new ServerError(0, `transport error: ${String(cause)}`)
      }
      const text = await response.text()
      if (response.ok) return (text ? JSON.parse(text) : null) as T
      if (retryable && (response.status === 429 || response.status >= 500)
          && attempt < this.maxRetries) {
        attempt += 1
        await this.sleep(Math.min(2 ** attempt, 8) * 1000)
        continue
      }
      let detail: unknown = text
      let correlationId = response.headers.get('x-correlation-id')
      try {
        const parsed = JSON.parse(text) as Record<string, unknown>
        detail = parsed.detail ?? parsed
        correlationId = (parsed.correlation_id as string) ?? correlationId
      } catch { /* keep raw text */ }
      const ErrorType = ERROR_TYPES[response.status]
        ?? (response.status >= 500 ? ServerError : ApiError)
      throw new ErrorType(response.status, detail, correlationId)
    }
  }

  whoami(): Promise<Record<string, unknown>> {
    return this.request('GET', '/machine/whoami')
  }
  listNetworks(): Promise<unknown> {
    return this.request('GET', '/networks')
  }
  listAssets(): Promise<unknown> {
    return this.request('GET', '/assets')
  }
  listWallets(filters: Record<string, string | undefined> = {}): Promise<unknown> {
    return this.request('GET', '/wallets', { query: filters })
  }
  createWallet(input: {
    label: string; external_customer_id?: string
    purpose?: string; group_label?: string; idempotencyKey?: string
  }): Promise<Wallet> {
    const { idempotencyKey, ...body } = input
    return this.request('POST', '/wallets', {
      body, idempotencyKey: idempotencyKey ?? randomUUID(),
    })
  }
  getWallet(walletId: string): Promise<Wallet> {
    return this.request('GET', `/wallets/${encodeURIComponent(walletId)}`)
  }
  walletBalances(walletId: string): Promise<Record<string, unknown>> {
    return this.request('GET', `/wallets/${encodeURIComponent(walletId)}/balances`)
  }
  createWithdrawal(input: {
    wallet_id: string; network: string; asset_id: string
    destination_address: string
    /** Integer base units as a string — never a JS Number. */
    amount: string
    external_reference?: string; idempotencyKey?: string
  }): Promise<Withdrawal> {
    if (!/^\d+$/.test(input.amount) || BigInt(input.amount) <= 0n) {
      throw new Error('amount must be a positive integer string in base units')
    }
    const { idempotencyKey, ...body } = input
    return this.request('POST', '/withdrawals', {
      body, idempotencyKey: idempotencyKey ?? randomUUID(),
    })
  }
  listWithdrawals(status?: string): Promise<unknown> {
    return this.request('GET', '/withdrawals', { query: { status } })
  }
  getWithdrawal(requestId: string): Promise<Withdrawal> {
    return this.request('GET', `/withdrawals/${encodeURIComponent(requestId)}`)
  }
  lookupTransaction(network: string, hash: string): Promise<Record<string, unknown>> {
    return this.request('GET', '/transactions/lookup', { query: { network, hash } })
  }
}
