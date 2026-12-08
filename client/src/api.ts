/** REST client. Every failure becomes an ApiError with a readable message (EDGE F4, V1). */
export class ApiError extends Error {
  readonly status: number
  readonly fieldErrors: Record<string, string>

  constructor(status: number, message: string, fieldErrors: Record<string, string> = {}) {
    super(message)
    this.status = status
    this.fieldErrors = fieldErrors
  }
}

interface ValidationIssue {
  loc?: (string | number)[]
  msg?: string
}

export async function api<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, {
      method: init.method ?? 'GET',
      credentials: 'same-origin',
      headers: init.body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
    })
  } catch {
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.")
  }
  if (res.status === 204) return undefined as T
  const text = await res.text()
  let data: unknown = null
  let isJson = true
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    isJson = false // EDGE F4: e.g. a proxy's HTML 502 page
  }
  if (res.ok && isJson) return data as T
  if (res.ok) throw new ApiError(res.status, 'The server sent an unexpected response.')

  const detail = isJson && data && typeof data === 'object' ? (data as { detail?: unknown }).detail : undefined
  if (typeof detail === 'string') throw new ApiError(res.status, detail)
  if (Array.isArray(detail)) {
    // EDGE V1: FastAPI 422 -> field messages the form can show next to each input.
    const fieldErrors: Record<string, string> = {}
    for (const issue of detail as ValidationIssue[]) {
      const field = String(issue.loc?.[issue.loc.length - 1] ?? 'form')
      fieldErrors[field] ??= (issue.msg ?? 'Invalid value').replace(/^Value error, /, '')
    }
    throw new ApiError(res.status, 'Please fix the highlighted fields.', fieldErrors)
  }
  const label = res.status >= 500 ? 'The server had a problem' : 'Request failed'
  throw new ApiError(res.status, `${label} (${res.status}${res.statusText ? ' ' + res.statusText : ''}).`)
}
