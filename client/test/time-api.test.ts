import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import { api, ApiError } from '../src/api.ts'
import { remainingMs, timerLabel } from '../src/board/time.ts'

test('T1: a client clock 5 minutes fast still shows the right remaining time', () => {
  const serverNow = Date.parse('2026-01-01T12:00:00Z')
  const endsAt = '2026-01-01T12:02:00Z'
  const skew = 5 * 60_000
  const localNow = serverNow + skew
  const offset = serverNow - localNow // measured from server_now at snapshot / pong
  assert.equal(remainingMs(endsAt, localNow, offset), 120_000)
  assert.equal(timerLabel(remainingMs(endsAt, localNow, offset)), '2:00')
})

test('T3: zero shows "Time\'s up"', () => {
  assert.equal(timerLabel(0), "Time's up")
  assert.equal(timerLabel(-5000), "Time's up")
  assert.equal(timerLabel(null), 'No timer')
  assert.equal(timerLabel(61_001), '1:02')
})

const realFetch = globalThis.fetch
afterEach(() => {
  globalThis.fetch = realFetch
})

function respond(status: number, body: string, statusText = '') {
  globalThis.fetch = (async () => new Response(body, { status, statusText })) as typeof fetch
}

test('F4: a non-JSON error body (proxy 502 page) still becomes a readable error', async () => {
  respond(502, '<html><body>Bad Gateway</body></html>', 'Bad Gateway')
  await assert.rejects(api('/api/retros'), (e: unknown) => {
    assert.ok(e instanceof ApiError)
    assert.equal(e.status, 502)
    assert.match(e.message, /server had a problem \(502 Bad Gateway\)/)
    return true
  })
})

test('V1: a 422 becomes per-field messages', async () => {
  respond(422, JSON.stringify({ detail: [{ loc: ['body', 'username'], msg: 'String should have at least 3 characters' }] }))
  await assert.rejects(api('/api/auth/signup', { method: 'POST', body: {} }), (e: unknown) => {
    assert.ok(e instanceof ApiError)
    assert.equal(e.fieldErrors.username, 'String should have at least 3 characters')
    return true
  })
})

test('a network failure is readable too', async () => {
  globalThis.fetch = (async () => {
    throw new TypeError('fetch failed')
  }) as typeof fetch
  await assert.rejects(api('/api/retros'), /Can't reach the server/)
})
