import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft, ArrowRight, CheckCircle2, CircleAlert, CircleHelp, Eye, EyeOff,
  KeyRound, LockKeyhole, LogOut, Mail, ShieldCheck, X,
} from 'lucide-react'
import * as api from './api'

const screens = {
  login: ['Welcome back', 'Sign in to your academy account.', 'Sign in'],
  forgot: ['Forgot password?', 'Enter your registered email to receive a reset code.', 'Send reset code'],
  reset: ['Reset password', 'Enter the latest six-digit code from your email. It expires after 15 minutes.', 'Reset password'],
  change: ['Change password', 'Changing your password will sign you out on all devices.', 'Save password'],
  profile: ['My account', 'You’re signed in to Calibo AI Academy.', 'Sign out'],
}

function Field({ label, name, hint, children, ...props }) {
  const [visible, setVisible] = useState(false)
  const password = props.type === 'password'
  const Icon = password ? LockKeyhole : name === 'email' ? Mail : KeyRound
  return <div className="field">
    <div className="field-label">
      <label htmlFor={name}>{label}</label>
      {children}
    </div>
    <div className="input">
      <Icon aria-hidden="true" />
      <input id={name} name={name} required {...props}
        type={password && visible ? 'text' : props.type}
        aria-describedby={hint ? name + '-hint' : undefined} />
      {password && <button type="button" className="icon-button"
        aria-label={(visible ? 'Hide ' : 'Show ') + label.toLowerCase()}
        onClick={() => setVisible(!visible)}>
        {visible ? <EyeOff /> : <Eye />}
      </button>}
    </div>
    {hint && <small id={name + '-hint'}>{hint}</small>}
  </div>
}

function Support() {
  const dialog = useRef(null)
  return <>
    <button className="help" onClick={() => dialog.current.showModal()}>
      <CircleHelp /> Need help?
    </button>
    <dialog aria-labelledby="help-title" ref={dialog}>
      <button className="icon-button close" aria-label="Close help" onClick={() => dialog.current.close()}><X /></button>
      <h2 id="help-title">Signing in</h2>
      <p>Use the email address registered with the academy. Your account determines whether you sign in as an admin, trainer or learner.</p>
      <p>Forgot your password? Request a code and check your spam folder. If email recovery is unavailable or you no longer have access to your inbox, contact your academy administrator.</p>
    </dialog>
  </>
}

export default function App() {
  const [screen, setScreen] = useState('login')
  const [session, setSession] = useState(null)
  const [email, setEmail] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const heading = useRef(null)
  const [title, subtitle, action] = screens[screen]
  const login = screen === 'login'
  const profile = screen === 'profile'
  const changing = screen === 'change'
  const resetting = screen === 'reset'

  function go(next, message = '') {
    setError('')
    setNotice(message)
    setScreen(next)
  }

  function endSession(message) {
    setSession(null)
    go('login', message)
  }

  useEffect(() => {
    document.title = title + ' | Calibo AI Academy'
    heading.current.focus({ preventScroll: true })
  }, [title])

  useEffect(() => {
    if (!session) return
    const timer = setTimeout(() => endSession('Your session expired. Please sign in again.'),
      Math.max(0, session.expires - Date.now()))
    return () => clearTimeout(timer)
  }, [session])

  async function submit(event) {
    event.preventDefault()
    if (busy) return
    const data = Object.fromEntries(new FormData(event.currentTarget))
    setError('')
    setNotice('')
    if (changing || resetting) {
      if (data.new_password !== data.confirm_password) return setError('The passwords don’t match.')
      if (!data.new_password.trim()) return setError('Choose a password that contains more than spaces.')
      if (data.new_password === data.current_password) return setError('Choose a different password.')
    }
    setBusy(true)
    try {
      if (login) {
        setSession(await api.signIn(email, data.password))
        go('profile')
      } else if (screen === 'forgot') {
        await api.forgotPassword(email)
        go('reset', 'Check your inbox and spam folder. If you received a code, use it before requesting another.')
      } else if (resetting || changing) {
        if (resetting) await api.resetPassword({ ...data, email: email.trim() })
        else await api.changePassword(session.token, data)
        endSession('Password updated. Sign in with your new password.')
      } else {
        await api.signOut(session.token)
        endSession('You’ve signed out.')
      }
    } catch (err) {
      if (profile) endSession(err.status === 401 ? 'You’ve signed out.' :
        'Signed out here. The server could not confirm session revocation.')
      else if (session && err.status === 401) endSession('Your session ended. Please sign in again.')
      else setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return <main>
    <aside>
      <div className="brand"><img src="/mark.svg" alt="" />Calibo AI Academy</div>
      <div className="intro">
        <h1>Attendance <span>&amp;</span><br />Leave Tracker</h1>
        <p>Manage attendance, leave requests and reports in one place.</p>
      </div>
      <img className="campus" src="/campus.svg" alt="" />
    </aside>
    <section aria-label="Academy account">
      <Support />
      <form key={screen} onSubmit={submit} aria-busy={busy}>
        <h2 tabIndex="-1" ref={heading}>{title}</h2>
        <p className="subtitle">{subtitle}</p>
        {notice && <div className="notice" role="status"><CheckCircle2 />{notice}</div>}
        {error && <div className="error" role="alert"><CircleAlert />{error}</div>}
        <fieldset disabled={busy}>
          {(login || screen === 'forgot' || resetting) && <Field label="Email address" name="email" type="email"
            placeholder="you@example.com" autoComplete="username" value={email}
            onChange={event => setEmail(event.target.value)} />}
          {login && <Field label="Password" type="password" name="password"
            placeholder="Enter your password" autoComplete="current-password">
            <button type="button" className="link" onClick={() => go('forgot')}>Forgot password?</button>
          </Field>}
          {resetting && <Field label="Reset code" name="code" type="text" autoComplete="one-time-code"
            inputMode="numeric" pattern="[0-9]{6}" minLength={6} maxLength={6}
            placeholder="Enter 6 digits" title="Enter exactly six digits" spellCheck="false"
            onPaste={event => {
              const code = event.clipboardData.getData('text').trim()
              if (/^[0-9]{6}$/.test(code)) {
                event.preventDefault()
                event.currentTarget.value = code
              }
            }} />}
          {changing && <Field label="Current password" name="current_password" type="password"
            autoComplete="current-password" placeholder="Enter your current password" />}
          {(resetting || changing) && <>
            <Field label="New password" name="new_password" type="password" autoComplete="new-password"
              minLength={12} maxLength={256} placeholder="Create a password" hint="Use 12 to 256 characters." />
            <Field label="Confirm password" name="confirm_password" type="password" autoComplete="new-password"
              minLength={12} maxLength={256} placeholder="Repeat your new password" />
          </>}
          {profile && <div className="profile">
            <strong>{session.user.full_name}</strong>
            <span>{session.user.email}</span>
            <span>{session.user.user_role.toLowerCase()}</span>
            <button type="button" className="link" onClick={() => go('change')}>Change password</button>
          </div>}
          <button className="primary" type="submit">
            {busy ? 'Please wait…' : action}
            {!busy && (profile ? <LogOut /> : <ArrowRight />)}
          </button>
          {screen === 'forgot' && <button className="link center" type="button" onClick={() => go('reset')}>I already have a code</button>}
          {resetting && <button className="link center" type="button" onClick={() => go('forgot')}>Request another code</button>}
          {!profile && !login && <button type="button" className="back" onClick={() => go(changing ? 'profile' : 'login')}>
            <ArrowLeft /> Back to {changing ? 'my account' : 'sign in'}
          </button>}
        </fieldset>
      </form>
      <footer><ShieldCheck /> Secure access for academy members</footer>
    </section>
  </main>
}
