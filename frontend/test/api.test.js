import test from 'node:test'
import assert from 'node:assert/strict'
import { signIn, signOut, changePassword, forgotPassword, resetPassword } from '../src/api.js'

test('login uses form fields and loads the profile using the bearer token', async t => {
  const user = { user_id: 2, user_role: 'TRAINER' }
  const fetch = t.mock.method(globalThis, 'fetch', async url => url.endsWith('/login')
    ? Response.json({ access_token: 'test-token', expires_in: 1800 })
    : Response.json(user))
  const session = await signIn(' trainer@example.com ', 'a+b & c')
  const [login, profile] = fetch.mock.calls.map(c => c.arguments)
  assert.equal(login[0], '/auth/login')
  assert.ok(login[1].body instanceof URLSearchParams)
  assert.deepEqual(Object.fromEntries(login[1].body), { username: 'trainer@example.com', password: 'a+b & c' })
  assert.equal(profile[0], '/auth/me')
  assert.equal(profile[1].method, 'GET')
  assert.equal(profile[1].headers.Authorization, 'Bearer test-token')
  assert.deepEqual(session.user, user)
  assert.ok(session.expires > Date.now())
})

test('an invalid login stops before the profile request', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ detail: 'Unauthorized' }, { status: 401 }))
  await assert.rejects(signIn('learner@example.com', 'wrong'), { status: 401 })
  assert.equal(fetch.mock.callCount(), 1)
})

test('missing SMTP configuration remains visible to the user', async t => {
  const detail = 'Recovery email is not configured. Contact the academy administrator.'
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status: 503 }))
  await assert.rejects(forgotPassword('learner@example.com'), { status: 503, message: detail })
})

test('password actions use JSON and only authenticated requests carry the token', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  await forgotPassword(' learner@example.com ')
  const passwords = { new_password: 'test value here', confirm_password: 'test value here' }
  await resetPassword({ email: 'learner@example.com', code: '001234', ...passwords })
  await changePassword('session', { current_password: 'current', ...passwords })
  const calls = fetch.mock.calls.map(c => c.arguments)
  assert.deepEqual(calls.map(([url]) => url), ['/auth/forgot-password', '/auth/reset-password', '/auth/change-password'])
  assert.deepEqual(calls.map(([, options]) => options.headers.Authorization), [undefined, undefined, 'Bearer session'])
  assert.deepEqual(calls.map(([, options]) => JSON.parse(options.body)), [
    { email: 'learner@example.com' }, { email: 'learner@example.com', code: '001234', ...passwords },
    { current_password: 'current', ...passwords },
  ])
})

test('logout accepts an empty HTTP 204 response', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 204 }))
  await signOut('session')
  const [path, options] = fetch.mock.calls[0].arguments
  assert.equal(path, '/auth/logout')
  assert.equal(options.headers.Authorization, 'Bearer session')
})

test('a disconnected backend shows a readable message', async t => {
  t.mock.method(globalThis, 'fetch', async () => { throw new TypeError('Network error') })
  await assert.rejects(signIn('learner@example.com', 'test'), /Could not reach the academy server/)
})

test('a 202 reset request is accepted even without a JSON body', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 202 }))
  await forgotPassword('learner@example.com')
})

test('a request timeout is distinct from an offline server', async t => {
  t.mock.method(globalThis, 'fetch', async () => { throw new DOMException('Timeout', 'TimeoutError') })
  await assert.rejects(forgotPassword('learner@example.com'), /timed out/)
})

test('reset validation gives field guidance without echoing submitted data', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json({
    detail: [{ loc: ['body', 'code'], input: 'private' }],
  }, { status: 422 }))
  await assert.rejects(resetPassword({}), err =>
    err.status === 422 && err.message.includes('six digits') && !err.message.includes('private'))
})

test('the reset form keeps the server guidance for a reused password', async t => {
  const detail = 'Choose a different password. You can use the same reset code.'
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status: 422 }))
  await assert.rejects(resetPassword({}), { status: 422, message: detail })
})
