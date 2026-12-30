import { useEffect, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Cloud, Copy, ExternalLink, Loader2, Save, ShieldCheck, Unplug } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { Notice } from '../components/Notice'
import { beginGoogleDriveConnection, disconnectGoogleDrive, formatDate, getGoogleDriveStorageStatus, saveGoogleDriveConfiguration } from '../lib/api'

export function StoragePage() {
  const { token } = useAuth()
  const queryClient = useQueryClient()
  const [callbackResult, setCallbackResult] = useState<string | null>(null)
  const [clientId, setClientId] = useState('')
  const [clientSecret, setClientSecret] = useState('')
  const [redirectCopyState, setRedirectCopyState] = useState<'copied' | 'failed' | null>(null)
  const [isSavingConfig, setIsSavingConfig] = useState(false)
  const [saveConfigError, setSaveConfigError] = useState('')
  const statusQuery = useQuery({
    queryKey: ['google-drive-storage'],
    queryFn: () => getGoogleDriveStorageStatus(token!),
    enabled: Boolean(token),
  })
  const connectMutation = useMutation({
    mutationFn: () => beginGoogleDriveConnection(token!),
    onSuccess: (result) => window.location.assign(result.authorization_url),
  })
  const disconnectMutation = useMutation({
    mutationFn: () => disconnectGoogleDrive(token!),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ['google-drive-storage'] }) },
  })
  const status = statusQuery.data
  const secretRequired = !status?.configured || status.client_id !== clientId.trim()
  const connectionLabel = status?.connected
    ? 'Connected'
    : status?.connection_status === 'authorization_required'
      ? 'Reconnect needed'
      : status?.connection_status === 'access_denied'
        ? 'Access denied'
        : status?.connection_status === 'verification_unavailable'
          ? 'Could not verify'
          : 'Not connected'

  useEffect(() => {
    setClientId(status?.client_id ?? '')
  }, [status?.client_id])

  useEffect(() => {
    const url = new URL(window.location.href)
    const result = url.searchParams.get('google_drive')
    if (!result) return
    setCallbackResult(result)
    url.searchParams.delete('google_drive')
    window.history.replaceState({}, '', `${url.pathname}${url.search}${url.hash}`)
  }, [])

  function disconnect() {
    if (window.confirm('Disconnect Google Drive from this backup server?')) disconnectMutation.mutate()
  }

  async function copyRedirectUrl() {
    const redirectUrl = status?.redirect_uri
    if (!redirectUrl) return

    let copied = false
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(redirectUrl)
        copied = true
      }
    } catch {
      // Try the fallback for browsers that block clipboard access.
    }

    if (!copied) {
      const textArea = document.createElement('textarea')
      textArea.value = redirectUrl
      textArea.setAttribute('readonly', '')
      textArea.style.position = 'fixed'
      textArea.style.opacity = '0'
      document.body.append(textArea)
      try {
        textArea.select()
        copied = document.execCommand('copy')
      } catch {
        copied = false
      } finally {
        textArea.remove()
      }
    }

    setRedirectCopyState(copied ? 'copied' : 'failed')
    window.setTimeout(() => setRedirectCopyState(null), 2000)
  }

  async function saveConfiguration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSaveConfigError('')
    setIsSavingConfig(true)
    try {
      const secret = clientSecret.trim()
      await saveGoogleDriveConfiguration(token!, {
        client_id: clientId.trim(),
        ...(secret ? { client_secret: secret } : {}),
      })
      setClientSecret('')
      await queryClient.invalidateQueries({ queryKey: ['google-drive-storage'] })
    } catch (error) {
      setSaveConfigError(error instanceof Error ? error.message : 'Could not save the Google OAuth credentials.')
    } finally {
      setIsSavingConfig(false)
    }
  }

  return (
    <div className="page-stack">
      <section className="welcome-row page-title-row">
        <div><div className="eyebrow">SYSTEM <span className="eyebrow-divider">/</span> STORAGE</div><h1>Storage connections</h1><p>Connect a cloud account for backup storage.</p></div>
      </section>

      {callbackResult === 'connected' && <Notice tone="success">Google Drive is connected.</Notice>}
      {callbackResult === 'error' && <Notice>Google Drive authorization did not finish. Check the OAuth settings and try again.</Notice>}
      {statusQuery.isError && <Notice>{statusQuery.error.message}</Notice>}
      {status?.connection_status === 'authorization_required' && <Notice>Google Drive authorization is no longer valid. Reconnect the Google account.</Notice>}
      {status?.connection_status === 'access_denied' && <Notice>Google Drive denied access. Check that the Drive API is enabled and the OAuth settings are correct.</Notice>}
      {status?.connection_status === 'verification_unavailable' && <Notice>Could not verify Google Drive access. Check the server connection and try again.</Notice>}
      {saveConfigError && <Notice>{saveConfigError}</Notice>}
      {connectMutation.isError && <Notice>{connectMutation.error.message}</Notice>}
      {disconnectMutation.isError && <Notice>{disconnectMutation.error.message}</Notice>}

      <section className="recent-card storage-card">
        <div className="section-heading"><div><div className="eyebrow">CLOUD PROVIDER</div><h2>Google Drive</h2></div><span className={`storage-connection-status${status?.connected ? ' storage-connection-connected' : ''}`}>{statusQuery.isLoading ? <Loader2 size={13} className="spin" /> : status?.connected ? <><Check size={13} /> Connected</> : connectionLabel}</span></div>
        <div className="storage-intro"><span className="storage-provider-icon"><Cloud size={20} /></span><p>Enter the OAuth app credentials, then connect the Google account that will own files created by this app.</p></div>
        <form className="storage-config-form" onSubmit={saveConfiguration}>
          <div className="storage-form-heading"><strong>OAuth app credentials</strong><small>Copy these values from your Google Cloud OAuth client.</small></div>
          <div className="storage-config-row"><label className="field-label" htmlFor="google-client-id">Client ID</label><input id="google-client-id" type="text" required maxLength={512} autoComplete="off" spellCheck={false} disabled={statusQuery.isLoading || isSavingConfig} value={clientId} onChange={(event) => setClientId(event.target.value)} placeholder="Google OAuth client ID" /></div>
          <div className="storage-config-row"><label className="field-label" htmlFor="google-client-secret">Client secret</label><div className="storage-config-control"><input id="google-client-secret" type="password" required={secretRequired} maxLength={4096} autoComplete="new-password" disabled={statusQuery.isLoading || isSavingConfig} value={clientSecret} onChange={(event) => setClientSecret(event.target.value)} placeholder={status?.configured ? 'Saved on server; leave blank to keep it' : 'Google OAuth client secret'} /><small>The backend encrypts this value. It is cleared from the form after saving.</small></div></div>
          <div className="storage-config-row storage-redirect-row"><span className="field-label">OAuth redirect URL</span><div className="storage-config-control"><div className="storage-redirect-value"><code>{statusQuery.isLoading ? 'Loading…' : status?.redirect_uri ?? 'Unavailable — set PUBLIC_APP_URL in the backend environment.'}</code><button type="button" className="button button-secondary" onClick={() => void copyRedirectUrl()} disabled={!status?.redirect_uri}><Copy size={13} />{redirectCopyState === 'copied' ? 'Copied' : redirectCopyState === 'failed' ? 'Copy failed' : 'Copy URL'}</button></div><small>Register this URL under Authorized redirect URIs for your Google OAuth client.</small></div></div>
          {status && !status.configured && <small className="storage-config-help">A valid SSH_CREDENTIALS_KEY and PUBLIC_APP_URL must be set in the backend environment.</small>}
          <div className="storage-config-actions"><small>The client secret is never returned to the browser.</small><button type="submit" className="button button-secondary" disabled={!clientId.trim() || isSavingConfig || connectMutation.isPending || disconnectMutation.isPending}>
            {isSavingConfig ? <><Loader2 size={14} className="spin" /> Saving…</> : <><Save size={14} /> Save credentials</>}
          </button></div>
        </form>
        <div className="storage-account-row">
          <div className="storage-account-copy"><strong>Google account</strong><small>{status?.connected && status.connected_at ? `Connected ${formatDate(status.connected_at)}` : 'Authorize access to this Google Drive account.'}</small></div>
          <div className="storage-provider-actions">
            <button type="button" className="button button-primary" onClick={() => connectMutation.mutate()} disabled={!status?.configured || statusQuery.isLoading || connectMutation.isPending || isSavingConfig || disconnectMutation.isPending}>
              {connectMutation.isPending ? <><Loader2 size={15} className="spin" /> Opening Google…</> : <><ExternalLink size={15} /> {status?.connected || status?.connection_status === 'authorization_required' || status?.connection_status === 'access_denied' ? 'Reconnect' : 'Connect Google Drive'}</>}
            </button>
            {status?.connected && <button type="button" className="button button-secondary" onClick={disconnect} disabled={disconnectMutation.isPending || connectMutation.isPending || isSavingConfig}>
              {disconnectMutation.isPending ? <Loader2 size={14} className="spin" /> : <Unplug size={14} />} Disconnect
            </button>}
          </div>
        </div>
      </section>

      <div className="footnote-row"><ShieldCheck size={15} /><span>The OAuth client secret and refresh token are encrypted by the backend. The secret is not saved in browser storage.</span></div>
      <p className="storage-setup-note">Connected Google Drive is available as a destination for scheduled backups. Manual backups continue to use local server storage.</p>
    </div>
  )
}
