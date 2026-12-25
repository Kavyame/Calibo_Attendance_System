const unavailable = 'Could not reach the academy server. Please try again in a moment.'

export class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.status = status
  }
}

async function request(path, { data, token, method = 'POST' } = {}) {
  const headers = { Accept: 'application/json' }
  if (token) headers.Authorization = 'Bearer ' + token
  let body = data
  if (data && !(data instanceof URLSearchParams)) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(data)
  }

  let response
  try {
    response = await fetch('/auth/' + path, {
      method, headers, body, cache: 'no-store', signal: AbortSignal.timeout(15000),
    })
  } catch (error) {
    if (error.name === 'TimeoutError') {
      throw new ApiError(0, 'The request timed out. Check your connection and try again.')
    }
    throw new ApiError(0, unavailable)
  }
  // Acceptance is independent of the result of the background email task.
  if (path === 'forgot-password' && response.status === 202) return
  if (response.status === 204) return
  const payload = await response.json().catch(() => null)
  if (!payload) throw new ApiError(response.status, 'Unexpected server response. Please reload the page.')
  if (!response.ok) {
    if (path === 'login' && response.status === 401) {
      throw new ApiError(401, 'Check your email address and password and try again.')
    }
    if (path === 'reset-password' && response.status === 422 && Array.isArray(payload.detail)) {
      const issue = payload.detail[0]
      const field = issue?.loc?.at(-1)
      const messages = {
        email: 'Enter the same email address you used to request the reset code.',
        code: 'Enter all six digits from the email, including any leading zeros.',
        new_password: 'Choose a new password with 12 to 256 characters.',
        confirm_password: 'Re-enter your new password in the confirmation field.',
      }
      throw new ApiError(422, messages[field] || 'Check the six-digit code and make sure the passwords match.')
    }
    const message = typeof payload.detail === 'string' ? payload.detail :
      'Check the information you entered and try again.'
    throw new ApiError(response.status, message)
  }
  return payload
}

export async function signIn(email, password) {
  const data = new URLSearchParams({ username: email.trim(), password })
  const { access_token: token, expires_in } = await request('login', { data })
  const expires = Date.now() + expires_in * 1000
  const user = await request('me', { token, method: 'GET' })
  return { token, user, expires }
}

export const signOut = token => request('logout', { token })
export const forgotPassword = email => request('forgot-password', { data: { email: email.trim() } })
export const resetPassword = data => request('reset-password', { data })
export const changePassword = (token, data) => request('change-password', { token, data })
