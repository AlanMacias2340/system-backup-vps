import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronRight, CircleAlert, Fingerprint, File, Folder, FolderOpen, KeyRound, Loader2, LockKeyhole, Plus, RefreshCw, Server, ShieldCheck, Trash2, Upload, UserRound } from 'lucide-react'
import { Notice } from './Notice'
import { ApiError, deleteSshConnection, getSshConnections, getSshFiles, getSshHostKey, saveSshConnection, type FileEntry, type SshConnectionInput, type SshConnectionMetadata } from '../lib/api'

type AuthMethod = 'password' | 'private_key'
export type SshBackupSelection = { connectionId: string | number; connectionName: string; paths: string[] }
type SshSourcePanelProps = { token: string; onSelectionChange: (selection: SshBackupSelection | null) => void }

type ProfileDraft = {
  name: string
  host: string
  port: number
  username: string
  auth_method: AuthMethod
}

const blankDraft: ProfileDraft = {
  name: '',
  host: '',
  port: 22,
  username: '',
  auth_method: 'password',
}

function isDirectory(entry: FileEntry) {
  return entry.type === 'directory' || entry.type === 'folder'
}

export function SSHSourcePanel({ token, onSelectionChange }: SshSourcePanelProps) {
  const queryClient = useQueryClient()
  const keyFileInput = useRef<HTMLInputElement>(null)
  const keyReadGeneration = useRef(0)
  const hostKeyGeneration = useRef(0)
  const draftRef = useRef<ProfileDraft>(blankDraft)
  const [showProfileForm, setShowProfileForm] = useState(false)
  const [draft, setDraft] = useState<ProfileDraft>(blankDraft)
  const [password, setPassword] = useState('')
  const [privateKey, setPrivateKey] = useState('')
  const [privateKeyName, setPrivateKeyName] = useState('')
  const [privateKeyLoading, setPrivateKeyLoading] = useState(false)
  const [passphrase, setPassphrase] = useState('')
  const [fingerprint, setFingerprint] = useState('')
  const [fingerprintConfirmed, setFingerprintConfirmed] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [saving, setSaving] = useState(false)
  const [selectedConnectionId, setSelectedConnectionId] = useState('')
  const [pathInput, setPathInput] = useState('')
  const [browsePath, setBrowsePath] = useState('')
  const [selectedPaths, setSelectedPaths] = useState<string[]>([])

  const connectionsQuery = useQuery({
    queryKey: ['ssh-connections'],
    queryFn: () => getSshConnections(token),
  })
  const profiles = connectionsQuery.data ?? []
  const activeProfile = profiles.find((profile) => String(profile.id) === selectedConnectionId) ?? null
  const hostKeyMutation = useMutation({
    mutationFn: ({ host, port }: { host: string; port: number; generation: number }) => getSshHostKey(token, host, port),
    onSuccess: (result, variables) => {
      if (variables.generation !== hostKeyGeneration.current || variables.host !== draftRef.current.host.trim() || variables.port !== draftRef.current.port) return
      setFingerprint(result.fingerprint)
      setFingerprintConfirmed(false)
    },
  })
  const deleteMutation = useMutation({
    mutationFn: (id: string | number) => deleteSshConnection(token, id),
    onSuccess: async (_result, deletedId) => {
      await queryClient.invalidateQueries({ queryKey: ['ssh-connections'] })
      if (String(deletedId) === selectedConnectionId) {
        setSelectedConnectionId('')
        setSelectedPaths([])
        setBrowsePath('')
        setPathInput('')
        onSelectionChange(null)
      }
    },
  })
  const filesQuery = useQuery({
    queryKey: ['ssh-files', selectedConnectionId, browsePath],
    queryFn: () => getSshFiles(token, activeProfile!.id, browsePath || undefined),
    enabled: Boolean(activeProfile),
    staleTime: 10_000,
  })
  const canCheckFingerprint = draft.host.trim().length > 0 && Number.isInteger(draft.port) && draft.port > 0 && draft.port <= 65535
  const canSave = Boolean(draft.name.trim() && draft.host.trim() && draft.username.trim() && canCheckFingerprint && fingerprint && fingerprintConfirmed && !hostKeyMutation.isPending && !saving && !privateKeyLoading && (draft.auth_method === 'password' ? password.length > 0 : privateKey.length > 0))

  useEffect(() => () => {
    keyReadGeneration.current += 1
    hostKeyGeneration.current += 1
  }, [])

  const entries = useMemo(() => {
    const values = filesQuery.data?.entries ?? []
    return [...values].sort((left, right) => Number(isDirectory(right)) - Number(isDirectory(left)) || left.name.localeCompare(right.name))
  }, [filesQuery.data?.entries])

  useEffect(() => {
    if (!connectionsQuery.isSuccess) return
    const currentProfile = profiles.find((profile) => String(profile.id) === selectedConnectionId)
    const nextProfile = currentProfile ?? profiles[0]
    if (!nextProfile) {
      if (selectedConnectionId) {
        setSelectedConnectionId('')
        onSelectionChange(null)
      }
      setShowProfileForm(true)
      return
    }
    if (!currentProfile) {
      setSelectedConnectionId(String(nextProfile.id))
      setPathInput('/')
      setBrowsePath('')
      setSelectedPaths([])
      onSelectionChange({ connectionId: nextProfile.id, connectionName: nextProfile.name, paths: [] })
    }
  }, [connectionsQuery.isSuccess, profiles, selectedConnectionId, onSelectionChange])

  function clearSecrets() {
    keyReadGeneration.current += 1
    setPassword('')
    setPrivateKey('')
    setPrivateKeyName('')
    setPrivateKeyLoading(false)
    setPassphrase('')
    if (keyFileInput.current) keyFileInput.current.value = ''
  }

  function cancelProfileForm() {
    clearSecrets()
    hostKeyGeneration.current += 1
    hostKeyMutation.reset()
    setSaveError('')
    setFingerprint('')
    setFingerprintConfirmed(false)
    draftRef.current = blankDraft
    setDraft(blankDraft)
    setShowProfileForm(false)
  }

  function updateDraftTextField(field: 'name' | 'username', value: string) {
    const nextDraft = { ...draft, [field]: value }
    draftRef.current = nextDraft
    setDraft(nextDraft)
  }

  function updateAuthMethod(value: AuthMethod) {
    clearSecrets()
    const nextDraft = { ...draft, auth_method: value }
    draftRef.current = nextDraft
    setDraft(nextDraft)
    setSaveError('')
  }

  function updateNetworkField(field: 'host' | 'port', value: string | number) {
    const nextDraft: ProfileDraft = field === 'host'
      ? { ...draft, host: String(value) }
      : { ...draft, port: Number(value) }
    draftRef.current = nextDraft
    setDraft(nextDraft)
    hostKeyGeneration.current += 1
    setFingerprint('')
    setFingerprintConfirmed(false)
    hostKeyMutation.reset()
  }

  function chooseProfile(profile: SshConnectionMetadata) {
    setSelectedConnectionId(String(profile.id))
    setPathInput('/')
    setBrowsePath('')
    setSelectedPaths([])
    onSelectionChange({ connectionId: profile.id, connectionName: profile.name, paths: [] })
  }

  function togglePath(path: string) {
    const next = selectedPaths.includes(path) ? selectedPaths.filter((item) => item !== path) : [...selectedPaths, path]
    setSelectedPaths(next)
    if (activeProfile) onSelectionChange({ connectionId: activeProfile.id, connectionName: activeProfile.name, paths: next })
  }

  function browseRemote() {
    const nextPath = pathInput.trim()
    if (!nextPath) return
    if (nextPath === browsePath) void filesQuery.refetch()
    else setBrowsePath(nextPath)
  }

  async function saveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSaveError('')
    if (!fingerprint || !fingerprintConfirmed) {
      setSaveError('Verify the host key and confirm its fingerprint before saving this connection.')
      return
    }
    if (draft.auth_method === 'password' && !password) {
      setSaveError('Enter the SSH password for this connection.')
      return
    }
    if (draft.auth_method === 'private_key' && !privateKey) {
      setSaveError('Choose a private key file before saving this connection.')
      return
    }
    const payload: SshConnectionInput = {
      name: draft.name.trim(),
      host: draft.host.trim(),
      port: draft.port,
      username: draft.username.trim(),
      auth_method: draft.auth_method,
      host_key_fingerprint: fingerprint,
      ...(draft.auth_method === 'password' ? { password } : { private_key: privateKey, ...(passphrase ? { passphrase } : {}) }),
    }

    setSaving(true)
    try {
      const savedProfile = await saveSshConnection(token, payload)
      clearSecrets()
      queryClient.setQueryData<SshConnectionMetadata[]>(['ssh-connections'], (current = []) => [
        ...current.filter((profile) => String(profile.id) !== String(savedProfile.id)),
        savedProfile,
      ])
      setDraft(blankDraft)
      draftRef.current = blankDraft
      setFingerprint('')
      setFingerprintConfirmed(false)
      setShowProfileForm(false)
      setSelectedConnectionId(String(savedProfile.id))
      setPathInput('/')
      setBrowsePath('')
      setSelectedPaths([])
      onSelectionChange({ connectionId: savedProfile.id, connectionName: savedProfile.name, paths: [] })
      await queryClient.invalidateQueries({ queryKey: ['ssh-connections'] })
    } catch (error) {
      setSaveError(error instanceof ApiError ? error.message : 'Could not save this SSH connection. Check the details and try again.')
    } finally {
      setSaving(false)
    }
  }

  function requestDelete(profile: SshConnectionMetadata) {
    if (window.confirm(`Delete the saved SSH connection “${profile.name}”?`)) deleteMutation.mutate(profile.id)
  }

  return (
    <section className="setup-card selection-card ssh-card">
      <div className="setup-step-row"><span className="step-number">02</span><div><h2>Connect to a remote server</h2><p>Save a verified SSH connection, then choose remote files and folders.</p></div></div>

      <div className="ssh-intro"><span className="ssh-intro-icon"><Server size={17} /></span><span>SSH credentials are encrypted and stored by the backup server. Private keys are read in this browser only to send them during profile creation.</span></div>

      <div className="ssh-profile-bar">
        <label className="field-label" htmlFor="ssh-saved-profile">Saved connections</label>
        <div className="ssh-profile-controls">
          <select id="ssh-saved-profile" value={selectedConnectionId} onChange={(event) => {
            const profile = profiles.find((item) => String(item.id) === event.target.value)
            if (profile) chooseProfile(profile)
          }} disabled={connectionsQuery.isLoading || profiles.length === 0}>
            {connectionsQuery.isLoading && <option value="">Loading saved connections…</option>}
            {!connectionsQuery.isLoading && profiles.length === 0 && <option value="">No saved connections yet</option>}
            {profiles.map((profile) => <option key={profile.id} value={String(profile.id)}>{profile.name} · {profile.username}@{profile.host}</option>)}
          </select>
          <button type="button" className="button button-secondary" onClick={() => { setShowProfileForm(true); setSaveError('') }}><Plus size={15} /> Add connection</button>
        </div>
        {connectionsQuery.isError && <Notice>Could not load saved SSH connections. Refresh and try again.</Notice>}
        {connectionsQuery.isLoading && <div className="connection-loading"><Loader2 size={15} className="spin" /> Loading saved connections</div>}
      </div>

      {activeProfile && !showProfileForm && <div className="ssh-active-profile"><div className="ssh-active-avatar"><Server size={17} /></div><div className="ssh-active-copy"><strong>{activeProfile.name}</strong><span>{activeProfile.username}@{activeProfile.host}:{activeProfile.port}</span></div><span className="ssh-auth-pill"><ShieldCheck size={12} /> SSH</span><button type="button" className="icon-button ssh-delete-button" title="Delete saved connection" aria-label={`Delete ${activeProfile.name}`} disabled={deleteMutation.isPending} onClick={() => requestDelete(activeProfile)}><Trash2 size={15} /></button></div>}
      {deleteMutation.isError && <Notice>Could not delete this SSH connection. Try again.</Notice>}

      {showProfileForm && <form className="ssh-profile-form" onSubmit={saveProfile}>
        <div className="ssh-form-heading"><div><div className="eyebrow">NEW SSH PROFILE</div><h3>Connection details</h3></div><button type="button" className="icon-button" aria-label="Cancel adding connection" title="Cancel" disabled={saving} onClick={cancelProfileForm}><span className="ssh-close-mark">×</span></button></div>
        <div className="form-grid ssh-form-grid">
          <div className="form-field"><label className="field-label" htmlFor="ssh-name">Connection name</label><input id="ssh-name" required value={draft.name} onChange={(event) => updateDraftTextField('name', event.target.value)} placeholder="Production VPS" autoComplete="off" /></div>
          <div className="form-field"><label className="field-label" htmlFor="ssh-host">Host or IP address</label><input id="ssh-host" required value={draft.host} onChange={(event) => updateNetworkField('host', event.target.value)} placeholder="203.0.113.10 or backup.example.com" autoComplete="off" /></div>
          <div className="form-field"><label className="field-label" htmlFor="ssh-port">SSH port</label><input id="ssh-port" required type="number" min="1" max="65535" value={draft.port} onChange={(event) => updateNetworkField('port', Number(event.target.value))} /></div>
          <div className="form-field"><label className="field-label" htmlFor="ssh-user">SSH username</label><div className="ssh-user-input"><UserRound size={15} /><input id="ssh-user" required value={draft.username} onChange={(event) => updateDraftTextField('username', event.target.value)} placeholder="backup-user" autoComplete="off" /></div></div>
          <div className="form-field"><label className="field-label" htmlFor="ssh-auth-method">Authentication method</label><select id="ssh-auth-method" value={draft.auth_method} onChange={(event) => updateAuthMethod(event.target.value as AuthMethod)}><option value="password">Password</option><option value="private_key">Private key file</option></select></div>
        </div>

        {draft.auth_method === 'password' ? <div className="ssh-secret-field"><label className="field-label" htmlFor="ssh-password">SSH password</label><input id="ssh-password" type="password" autoComplete="off" required value={password} onChange={(event) => setPassword(event.target.value)} placeholder="Enter SSH password" /><small>Password is sent once when the profile is saved; it is not kept in frontend storage.</small></div> : <div className="ssh-secret-field ssh-key-area"><label className="field-label" htmlFor="ssh-key-file">Private key file</label><div className="ssh-key-picker"><input ref={keyFileInput} id="ssh-key-file" type="file" accept=".pem,.key,text/plain" onChange={(event) => {
          const file = event.currentTarget.files?.[0]
          if (!file) return
          const readGeneration = ++keyReadGeneration.current
          setPrivateKeyName(file.name)
          setPrivateKeyLoading(true)
          setSaveError('')
          file.text().then((contents) => {
            if (keyReadGeneration.current !== readGeneration) return
            if (!contents.trim()) throw new Error('empty key')
            setPrivateKey(contents)
          }).catch(() => {
            if (keyReadGeneration.current !== readGeneration) return
            setPrivateKey('')
            setSaveError('Could not read that private key file as text. Choose a valid key file and try again.')
          }).finally(() => { if (keyReadGeneration.current === readGeneration) setPrivateKeyLoading(false) })
        }} /><span className="ssh-key-picker-icon">{privateKeyLoading ? <Loader2 size={17} className="spin" /> : privateKey ? <Check size={17} /> : <Upload size={17} />}</span><span className="ssh-key-picker-copy"><strong>{privateKeyName || 'Choose a private key file'}</strong><small>{privateKey ? 'Key text is loaded in memory for this save' : 'The key contents are never displayed'}</small></span><span className="ssh-key-browse">Browse</span></div><small>Text OpenSSH or PEM private keys are supported for RSA, ECDSA, and Ed25519. PuTTY .ppk files are not supported.</small><div className="ssh-passphrase"><label className="field-label" htmlFor="ssh-passphrase">Key passphrase <span className="optional-label">OPTIONAL</span></label><input id="ssh-passphrase" type="password" autoComplete="new-password" value={passphrase} onChange={(event) => setPassphrase(event.target.value)} placeholder="If the key is encrypted" /></div></div>}

        <div className="ssh-host-key-block">
          <div className="ssh-host-key-head"><span className="ssh-host-key-icon"><Fingerprint size={16} /></span><div><strong>Verify server identity</strong><small>Check the host-key fingerprint with your server administrator before trusting this connection.</small></div></div>
          <div className="ssh-fingerprint-row"><span className="ssh-fingerprint-value">{fingerprint || 'Fingerprint not checked'}</span><button type="button" className="button button-secondary" disabled={!canCheckFingerprint || hostKeyMutation.isPending} onClick={() => { setFingerprint(''); setFingerprintConfirmed(false); const generation = ++hostKeyGeneration.current; hostKeyMutation.mutate({ host: draft.host.trim(), port: draft.port, generation }) }}>{hostKeyMutation.isPending ? <><Loader2 size={14} className="spin" /> Checking…</> : <><RefreshCw size={14} /> {fingerprint ? 'Check again' : 'Get fingerprint'}</>}</button></div>
          {hostKeyMutation.isError && <Notice>Could not retrieve the SSH host-key fingerprint. Check the host and port, then try again.</Notice>}
          {fingerprint && <label className="host-key-confirm"><input type="checkbox" checked={fingerprintConfirmed} onChange={(event) => setFingerprintConfirmed(event.target.checked)} /><span className="host-key-check"><Check size={12} /></span><span>I verified this fingerprint with the server administrator or through another trusted channel.</span></label>}
        </div>
        {saveError && <Notice>{saveError}</Notice>}
        <div className="ssh-save-row"><span className="ssh-storage-note"><LockKeyhole size={14} /> Credentials are encrypted by the backend when saved.</span><div><button type="button" className="button button-quiet" disabled={saving} onClick={cancelProfileForm}>Cancel</button><button type="submit" className="button button-primary" disabled={!canSave}>{saving ? <><Loader2 size={15} className="spin" /> Saving…</> : <><ShieldCheck size={15} /> Save connection</>}</button></div></div>
      </form>}

      {activeProfile && <div className="ssh-browser-section">
        <div className="ssh-browser-heading"><div><div className="eyebrow">REMOTE FILES <span className="eyebrow-divider">/</span> {activeProfile.name}</div><h3>Choose files and folders</h3></div><span className="ssh-root-badge"><LockKeyhole size={12} /> Paths available to this SSH account</span></div>
        <label className="field-label" htmlFor="ssh-server-path">Remote path</label>
        <div className="path-input-row"><div className="input-with-icon"><Server size={17} /><input id="ssh-server-path" value={pathInput} onChange={(event) => setPathInput(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') browseRemote() }} placeholder="/" autoComplete="off" spellCheck={false} /></div><button type="button" className="button button-primary button-browse" onClick={browseRemote} disabled={!pathInput.trim() || filesQuery.isFetching}>{filesQuery.isFetching ? <Loader2 size={16} className="spin" /> : <FolderOpen size={16} />} Browse</button></div>
        {filesQuery.isError && <Notice>{filesQuery.error.message}</Notice>}
        {!filesQuery.isError && <div className="file-browser">
          <div className="browser-toolbar"><div className="browser-location"><span className="browser-root"><Server size={13} /> SSH</span>{filesQuery.data?.current_path && <><ChevronRight size={14} /><strong title={filesQuery.data.current_path}>{filesQuery.data.current_path}</strong></>}</div><button type="button" className="icon-button" onClick={() => void filesQuery.refetch()} disabled={filesQuery.isFetching} aria-label="Refresh remote folder"><RefreshCw size={15} className={filesQuery.isFetching ? 'spin' : ''} /></button></div>
          {filesQuery.isLoading ? <div className="browser-loading"><span /><span /><span /></div> : entries.length === 0 ? <div className="browser-empty">This remote directory is empty.</div> : <div className="file-list">{entries.map((entry) => {
            const directory = isDirectory(entry)
            const checked = selectedPaths.includes(entry.path)
            return <div className={`file-row${checked ? ' file-row-selected' : ''}`} key={entry.path}>
              <label className="check-wrap" aria-label={`Select remote ${entry.name}`}><input type="checkbox" checked={checked} onChange={() => togglePath(entry.path)} /><span><Check size={12} /></span></label>
              <span className={`file-type-icon${directory ? ' folder-type' : ''}`}>{directory ? <Folder size={17} /> : <File size={16} />}</span>
              {directory ? <button className="file-name-button" onClick={() => { setPathInput(entry.path); setBrowsePath(entry.path) }}>{entry.name}<ChevronRight size={14} /></button> : <span className="file-name">{entry.name}</span>}
              <span className="file-kind">{directory ? 'Folder' : 'File'}</span><span className="file-size">{directory ? '—' : '—'}</span>
            </div>
          })}</div>}
          <div className="browser-footer"><span>{entries.length} {entries.length === 1 ? 'item' : 'items'} in this directory</span><span>{selectedPaths.length} selected</span></div>
        </div>}
        {selectedPaths.length > 0 && <div className="ssh-selection-summary"><Check size={14} /><span>{selectedPaths.length} remote {selectedPaths.length === 1 ? 'path' : 'paths'} selected for backup.</span></div>}
      </div>}
      {!activeProfile && !showProfileForm && !connectionsQuery.isLoading && <div className="browser-placeholder"><span><KeyRound size={21} /></span><strong>Save an SSH connection to begin</strong><small>Once saved, browse the paths available to that SSH account and select items to back up.</small></div>}
      <div className="ssh-footer-note"><CircleAlert size={14} /><span>Only save a host key after independently confirming its fingerprint. A changed fingerprint may indicate a server reinstall or an unexpected host.</span></div>
    </section>
  )
}
