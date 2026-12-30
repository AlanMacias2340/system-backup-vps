import { useState, type FormEvent } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ArrowRight, DatabaseBackup, Eye, EyeOff, Fingerprint, LockKeyhole, ShieldCheck } from 'lucide-react'
import { Navigate, useNavigate } from 'react-router'
import { useAuth } from '../auth/AuthContext'
import { Brand } from '../components/Brand'
import { Notice } from '../components/Notice'
import { login } from '../lib/api'

export function LoginPage() {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const { token, signIn } = useAuth()
  const navigate = useNavigate()
  const mutation = useMutation({
    mutationFn: () => login(username.trim(), password),
    onSuccess: (result) => {
      signIn(result.access_token, username.trim(), result.expires_at)
      navigate('/app', { replace: true })
    },
  })

  if (token) return <Navigate to="/app" replace />

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    mutation.mutate()
  }

  return (
    <main className="login-page">
      <div className="login-brand"><Brand /></div>
      <div className="login-layout">
        <section className="login-story">
          <div className="story-kicker"><span /> YOUR BACKUP CONTROL ROOM</div>
          <h1>Keep your<br /><em>important</em> things<br />within reach.</h1>
          <p>Back up files, folders, and database tables from one clear workspace.</p>
          <div className="story-art" aria-hidden="true">
            <div className="art-orbit orbit-one" /><div className="art-orbit orbit-two" />
            <div className="art-disk"><div className="disk-top"><DatabaseBackup size={37} strokeWidth={1.4} /></div><div className="disk-line" /><div className="disk-light" /></div>
            <div className="art-card art-card-files"><span className="mini-file"><span /><span /></span><span>Files protected</span><b>01</b></div>
            <div className="art-card art-card-db"><span className="mini-db"><i /><i /><i /></span><span>Database ready</span><b className="ready-dot" /></div>
            <div className="art-sparkle">✳</div><div className="art-cross">+</div>
          </div>
          <div className="story-foot"><span>01 / SECURE ACCESS</span><span>BACKUP, MADE CLEAR</span></div>
        </section>

        <section className="login-panel-wrap">
          <div className="login-panel">
            <div className="login-panel-top"><span className="login-icon"><Fingerprint size={22} /></span><span className="secure-tag"><ShieldCheck size={13} /> ADMIN SIGN IN</span></div>
            <div className="login-heading"><span className="eyebrow">WELCOME BACK</span><h2>Sign in to Vaultline</h2><p>Enter your administrator credentials to continue.</p></div>
            <form onSubmit={submit} className="login-form">
              <label className="field-label" htmlFor="username">Username</label>
              <div className="input-wrap"><input id="username" name="username" autoComplete="username" required value={username} onChange={(event) => setUsername(event.target.value)} placeholder="Your admin username" /><span className="input-hint">@</span></div>
              <div className="label-row"><label className="field-label" htmlFor="password">Password</label><span className="password-note"><LockKeyhole size={12} /> API verification</span></div>
              <div className="input-wrap"><input id="password" name="password" type={showPassword ? 'text' : 'password'} autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} placeholder="Enter your password" /><button type="button" className="reveal-button" onClick={() => setShowPassword(!showPassword)} aria-label={showPassword ? 'Hide password' : 'Show password'}>{showPassword ? <EyeOff size={17} /> : <Eye size={17} />}</button></div>
              {mutation.isError && <Notice>{mutation.error.message}</Notice>}
              <button className="button button-primary login-submit" type="submit" disabled={mutation.isPending}>{mutation.isPending ? <><span className="spinner" /> Verifying access…</> : <>Sign in <ArrowRight size={17} /></>}</button>
            </form>
            <div className="login-divider"><span /> <b>LOCAL ADMIN ACCESS</b> <span /></div>
            <p className="login-footnote">Your administrator account is configured in the backend environment. The password is not stored here; access uses a temporary session token.</p>
          </div>
          <div className="login-help"><span><span className="help-dot" /> Administrator access only</span><span>Need access? Contact your system administrator.</span></div>
        </section>
      </div>
    </main>
  )
}
