import { useCallback, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams, useNavigate } from 'react-router'
import { ArrowLeft, ArrowRight, CalendarClock, Check, Database, DatabaseBackup, Folder, Info, Loader2, LockKeyhole, RefreshCw, Save, Server, ShieldCheck, Table2, Trash2 } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { GoogleDriveFolderPicker } from '../components/GoogleDriveFolderPicker'
import { Notice } from '../components/Notice'
import { SSHSourcePanel, type SshBackupSelection } from '../components/SSHSourcePanel'
import { createBackup, createBackupSchedule, deleteDatabaseConnection, downloadBackup, getBackup, getDatabaseConnections, getGoogleDriveStorageStatus, getTables, loadDatabaseConnection, saveDatabaseConnection, updateDatabaseConnection, type BackupPayload, type BackupProgressEntry, type BackupStorageType, type DatabaseConnection, type DatabaseConnectionProfileInput, type Engine, type ScheduleFrequency, type SelectedTable } from '../lib/api'

type SourceMode = 'database' | 'ssh'

const defaultPorts: Record<Engine, number> = { postgres: 5432, mysql: 3306, sqlserver: 1433 }

function tableId(table: SelectedTable) {
  return `${table.schema ?? ''}\u0000${table.name}`
}

function engineLabel(engine: Engine) {
  return engine === 'postgres' ? 'PostgreSQL' : engine === 'mysql' ? 'MySQL' : 'SQL Server'
}

function toLocalDateTimeInput(date: Date) {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 16)
}

function defaultScheduleStart() {
  const date = new Date(Date.now() + 5 * 60_000)
  date.setSeconds(0, 0)
  return toLocalDateTimeInput(date)
}

function buildScheduleFileNameResult(title: string) {
  if (!title.trim()) return ''
  const fileBase = title.trim().toLowerCase()
    .replace(/[^\p{L}\p{N}_.-]+/gu, '-')
    .replace(/-+/g, '-')
    .replace(/^[.-]+|[.-]+$/g, '')
  return `${fileBase || 'scheduled-backup'}-YYYY-MM-DD-HH-MM-SS-utc.zip`
}

function pause(milliseconds: number) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds))
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

export function NewBackupPage() {
  const { token } = useAuth()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [mode, setMode] = useState<SourceMode>(searchParams.get('type') === 'database' ? 'database' : 'ssh')
  const [connection, setConnection] = useState<DatabaseConnection>({ engine: 'postgres', host: '', port: 5432, database: '', username: '', password: '', schema: '' })
  const [databaseBackupScope, setDatabaseBackupScope] = useState<'all' | 'selected'>('all')
  const [selectedDatabaseProfileId, setSelectedDatabaseProfileId] = useState('')
  const [databaseProfileName, setDatabaseProfileName] = useState('')
  const [showDatabaseProfileForm, setShowDatabaseProfileForm] = useState(false)
  const [selectedTables, setSelectedTables] = useState<SelectedTable[]>([])
  const [sshSelection, setSshSelection] = useState<SshBackupSelection | null>(null)
  const [scheduleTitle, setScheduleTitle] = useState('')
  const [scheduleFrequency, setScheduleFrequency] = useState<ScheduleFrequency>('daily')
  const [scheduleStartAt, setScheduleStartAt] = useState(defaultScheduleStart)
  const [retentionPeriod, setRetentionPeriod] = useState('1')
  const [destinationFolder, setDestinationFolder] = useState('scheduled')
  const [destinationFolderId, setDestinationFolderId] = useState<string | null>(null)
  const [storageType, setStorageType] = useState<BackupStorageType>('local')
  const [backupProgress, setBackupProgress] = useState('')
  const [backupProgressLog, setBackupProgressLog] = useState<BackupProgressEntry[]>([])
  const [manualStorageType, setManualStorageType] = useState<BackupStorageType>('local')
  const [manualDestinationFolder, setManualDestinationFolder] = useState('')
  const [manualDestinationFolderId, setManualDestinationFolderId] = useState<string | null>(null)
  const updateSshSelection = useCallback((selection: SshBackupSelection | null) => setSshSelection(selection), [])
  const googleDriveStatusQuery = useQuery({
    queryKey: ['google-drive-storage'],
    queryFn: () => getGoogleDriveStorageStatus(token!),
    enabled: Boolean(token),
    staleTime: 30_000,
  })
  const databaseConnectionsQuery = useQuery({
    queryKey: ['database-connections'],
    queryFn: () => getDatabaseConnections(token!),
    enabled: Boolean(token) && mode === 'database',
    staleTime: 30_000,
  })

  function selectedBackup(): BackupPayload {
    if (mode === 'database') {
      return { ...connection, kind: 'database', tables: databaseBackupScope === 'all' ? [] : selectedTables.map(({ name, schema }) => schema ? { name, schema } : { name }) }
    }
    if (!sshSelection) throw new Error('Choose an SSH connection and remote paths first.')
    return { kind: 'ssh', connection_id: sshSelection.connectionId, paths: sshSelection.paths }
  }

  const tablesMutation = useMutation({
    mutationFn: () => getTables(token!, connection),
    onSuccess: () => {
      setSelectedTables([])
      setDatabaseBackupScope('all')
    },
  })
  const loadDatabaseConnectionMutation = useMutation({
    mutationFn: (profileId: string) => loadDatabaseConnection(token!, profileId),
    onSuccess: (profile) => {
      setConnection({
        engine: profile.engine,
        host: profile.host,
        port: profile.port ?? defaultPorts[profile.engine],
        database: profile.database,
        username: profile.username,
        password: profile.password,
        schema: profile.schema ?? '',
      })
      setSelectedDatabaseProfileId(profile.id)
      setDatabaseProfileName(profile.name)
      setShowDatabaseProfileForm(false)
      setSelectedTables([])
      setDatabaseBackupScope('all')
      tablesMutation.reset()
    },
    onError: () => setSelectedDatabaseProfileId(''),
  })
  const saveDatabaseConnectionMutation = useMutation({
    mutationFn: (profile: { id?: string; name: string }) => {
      const input: DatabaseConnectionProfileInput = { ...connection, name: profile.name }
      return profile.id
        ? updateDatabaseConnection(token!, profile.id, input)
        : saveDatabaseConnection(token!, input)
    },
    onSuccess: async (profile) => {
      setSelectedDatabaseProfileId(profile.id)
      setDatabaseProfileName(profile.name)
      setShowDatabaseProfileForm(false)
      await queryClient.invalidateQueries({ queryKey: ['database-connections'] })
    },
  })
  const deleteDatabaseConnectionMutation = useMutation({
    mutationFn: (profileId: string) => deleteDatabaseConnection(token!, profileId),
    onSuccess: async (_result, profileId) => {
      if (profileId === selectedDatabaseProfileId) {
        setSelectedDatabaseProfileId('')
        setDatabaseProfileName('')
      }
      await queryClient.invalidateQueries({ queryKey: ['database-connections'] })
    },
  })
  const backupMutation = useMutation({
    mutationFn: async () => {
      setBackupProgress('Starting backup on the server…')
      setBackupProgressLog([])
      const queued = await createBackup(token!, selectedBackup(), {
        storage_type: manualStorageType,
        ...(manualStorageType === 'google_drive' ? {
          destination_folder: manualDestinationFolder.trim(),
          ...(manualDestinationFolderId ? { destination_folder_id: manualDestinationFolderId } : {}),
        } : {}),
      })
      let job = queued
      setBackupProgress(queued.progress || 'Backup queued')
      setBackupProgressLog(queued.progress_log ?? [])
      const deadline = Date.now() + 65 * 60_000
      while (job.status === 'queued' || job.status === 'running') {
        setBackupProgress(job.progress || (job.status === 'running' ? 'Backup is running…' : 'Waiting for the backup worker…'))
        if (Date.now() > deadline) {
          throw new Error('This backup is taking longer than expected. Check Backup history for its current status.')
        }
        await pause(1500)
        job = await getBackup(token!, queued.id)
        setBackupProgress(job.progress || (job.status === 'running' ? 'Backup is running…' : 'Waiting for the backup worker…'))
        setBackupProgressLog(job.progress_log ?? [])
      }
      if (job.status !== 'completed') {
        throw new Error(job.error || 'The backup failed. Check the server settings and connection.')
      }
      setBackupProgress('Preparing the compressed download…')
      const archive = await downloadBackup(token!, job.id)
      return { job, archive }
    },
    onSuccess: async ({ job, archive }) => {
      downloadBlob(archive, job.filename || `backup-${job.id}.zip`)
      await queryClient.invalidateQueries({ queryKey: ['backups'] })
      navigate('/app/jobs')
    },
    onError: () => setBackupProgress('Backup failed.'),
  })
  const scheduleMutation = useMutation({
    mutationFn: (name: string) => createBackupSchedule(token!, {
      name,
      backup: selectedBackup(),
      storage_type: storageType,
      destination_folder: destinationFolder.trim(),
      ...(storageType === 'google_drive' && destinationFolderId ? { destination_folder_id: destinationFolderId } : {}),
      frequency: scheduleFrequency,
      start_at: new Date(scheduleStartAt).toISOString(),
      retention_period: Number(retentionPeriod),
    }),
    onSuccess: async () => {
      setConnection((current) => ({ ...current, password: '' }))
      await queryClient.invalidateQueries({ queryKey: ['schedules'] })
      navigate('/app/schedules')
    },
  })

  function updateConnection<K extends keyof DatabaseConnection>(key: K, value: DatabaseConnection[K]) {
    setConnection((current) => ({ ...current, [key]: value }))
    setSelectedTables([])
    tablesMutation.reset()
  }

  function selectDatabaseProfile(profileId: string) {
    setShowDatabaseProfileForm(false)
    setDatabaseProfileName('')
    if (!profileId) {
      setSelectedDatabaseProfileId('')
      loadDatabaseConnectionMutation.reset()
      return
    }
    setSelectedDatabaseProfileId(profileId)
    loadDatabaseConnectionMutation.mutate(profileId)
  }

  function handleSaveDatabaseProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSaveDatabaseProfile || !databaseProfileName.trim()) return
    saveDatabaseConnectionMutation.mutate({
      ...(selectedDatabaseProfileId ? { id: selectedDatabaseProfileId } : {}),
      name: databaseProfileName.trim(),
    })
  }

  function handleDeleteDatabaseProfile() {
    const profile = databaseConnectionsQuery.data?.find((item) => item.id === selectedDatabaseProfileId)
    if (!selectedDatabaseProfileId || !window.confirm(`Delete saved connection “${profile?.name ?? 'this profile'}”?`)) return
    deleteDatabaseConnectionMutation.mutate(selectedDatabaseProfileId)
  }

  function toggleTable(table: SelectedTable) {
    const key = tableId(table)
    setSelectedTables((current) => current.some((item) => tableId(item) === key)
      ? current.filter((item) => tableId(item) !== key)
      : [...current, table])
  }

  function selectAllTables() {
    const tables = tablesMutation.data?.tables ?? []
    setSelectedTables(selectedTables.length === tables.length ? [] : tables.map(({ name, schema }) => ({ name, schema })))
  }

  const canSaveDatabaseProfile = Boolean(
    connection.host.trim()
      && connection.database.trim()
      && connection.username.trim()
      && connection.password
      && Number.isInteger(connection.port)
      && connection.port >= 1
      && connection.port <= 65535,
  )
  const canCreate = mode === 'database'
    ? databaseBackupScope === 'all' ? canSaveDatabaseProfile : Boolean(tablesMutation.data) && selectedTables.length > 0
    : Boolean(sshSelection?.connectionId && sshSelection.paths.length > 0)
  const canStartBackup = canCreate
    && (manualStorageType === 'local'
      || (googleDriveStatusQuery.data?.connected === true && Boolean(manualDestinationFolderId || manualDestinationFolder.trim())))
  const databaseBackupSummary = databaseBackupScope === 'all'
    ? tablesMutation.data ? `${tablesMutation.data.tables.length} tables · full database` : 'Full database'
    : `${selectedTables.length} ${selectedTables.length === 1 ? 'table' : 'tables'}`
  const scheduleBackupTitle = mode === 'database'
    ? connection.database || 'Database connection'
    : sshSelection?.connectionName || 'SSH connection'
  const scheduleBackupSource = mode === 'database'
    ? `${engineLabel(connection.engine)} · ${connection.host || 'Host not set'}${connection.port ? `:${connection.port}` : ''}`
    : `${sshSelection?.paths.length ?? 0} remote ${sshSelection?.paths.length === 1 ? 'path' : 'paths'}`
  const scheduleBackupScope = mode === 'database'
    ? databaseBackupScope === 'all' ? 'Full database' : `${selectedTables.length} selected ${selectedTables.length === 1 ? 'table' : 'tables'}`
    : 'Selected remote paths'
  const scheduleBackupContents = mode === 'database'
    ? databaseBackupScope === 'all'
      ? tablesMutation.data ? `${tablesMutation.data.tables.length} discovered base tables` : 'Ready to back up without table discovery'
      : `${selectedTables.slice(0, 3).map(({ schema, name }) => schema ? `${schema}.${name}` : name).join(', ')}${selectedTables.length > 3 ? ` +${selectedTables.length - 3} more` : ''}`
    : sshSelection?.paths.slice(0, 2).join(', ') || 'Choose remote paths to include'
  const retentionValue = Number(retentionPeriod)
  const retentionMax = scheduleFrequency === 'hourly' ? 12 : 7
  const retentionUnit = scheduleFrequency === 'hourly' ? 'hours' : 'days'
  const scheduleFileNameResult = buildScheduleFileNameResult(scheduleTitle)
  const canSchedule = canCreate
    && Boolean(scheduleTitle.trim())
    && Number.isInteger(retentionValue)
    && retentionValue >= 1
    && retentionValue <= retentionMax
    && Number.isFinite(new Date(scheduleStartAt).getTime())
    && Boolean(destinationFolderId || destinationFolder.trim())
    && (storageType === 'local' || googleDriveStatusQuery.data?.connected === true)
    && new Date(scheduleStartAt).getTime() > Date.now()
  const portPlaceholder = defaultPorts[connection.engine]

  return (
    <div className="page-stack new-backup-page">
      <section className="welcome-row page-title-row">
        <div><div className="eyebrow">NEW JOB <span className="eyebrow-divider">/</span> SOURCE SETUP</div><h1>Create a backup</h1><p>Choose what to protect and we’ll take it from there.</p></div>
        <button className="button button-secondary" onClick={() => navigate('/app')}><ArrowLeft size={15} /> Back to overview</button>
      </section>

      <div className="setup-grid">
        <div className="setup-main">
          <section className="setup-card source-card">
            <div className="setup-step-row"><span className="step-number">01</span><div><h2>Choose a source</h2><p>Select a remote server or a database.</p></div></div>
            <div className="source-choice-grid">
              <button className={`source-choice${mode === 'ssh' ? ' source-choice-selected' : ''}`} onClick={() => { setMode('ssh'); backupMutation.reset() }} disabled={backupMutation.isPending}>
                <span className="choice-icon choice-icon-ssh"><Server size={20} /></span><span className="choice-copy"><strong>Remote server</strong><small>Browse with SSH</small></span><span className={`choice-radio${mode === 'ssh' ? ' checked' : ''}`}>{mode === 'ssh' && <i />}</span>
              </button>
              <button className={`source-choice${mode === 'database' ? ' source-choice-selected' : ''}`} onClick={() => { setMode('database'); backupMutation.reset() }} disabled={backupMutation.isPending}>
                <span className="choice-icon choice-icon-database"><Database size={20} /></span><span className="choice-copy"><strong>Database</strong><small>PostgreSQL, MySQL, SQL Server</small></span><span className={`choice-radio${mode === 'database' ? ' checked' : ''}`}>{mode === 'database' && <i />}</span>
              </button>
            </div>
          </section>

          {mode === 'ssh' ? (
            <SSHSourcePanel token={token!} onSelectionChange={updateSshSelection} />
          ) : (
            <section className="setup-card selection-card database-card">
              <div className="setup-step-row"><span className="step-number">02</span><div><h2>Connect a database</h2><p>Enter connection details to back up the full database or choose specific tables.</p></div></div>
              <div className="database-brand-row"><div className="engine-chips"><span className={connection.engine === 'postgres' ? 'engine-active' : ''}><DatabaseBackup size={14} /> PostgreSQL</span><span className={connection.engine === 'mysql' ? 'engine-active' : ''}><Database size={14} /> MySQL</span><span className={connection.engine === 'sqlserver' ? 'engine-active' : ''}><Table2 size={14} /> SQL Server</span></div><span className="connection-secure"><LockKeyhole size={12} /> Credentials are sent to your API over its configured connection.</span></div>
              <div className="database-profile-toolbar">
                <div className="form-field database-profile-select-field">
                  <label className="field-label" htmlFor="saved-database-connection">Saved database connections</label>
                  <select id="saved-database-connection" value={selectedDatabaseProfileId} onChange={(event) => selectDatabaseProfile(event.target.value)} disabled={databaseConnectionsQuery.isLoading || loadDatabaseConnectionMutation.isPending || saveDatabaseConnectionMutation.isPending}>
                    <option value="">Enter connection manually</option>
                    {(databaseConnectionsQuery.data ?? []).map((profile) => <option key={profile.id} value={profile.id}>{profile.name} · {engineLabel(profile.engine)} · {profile.host}</option>)}
                  </select>
                  <small className="field-help">Saved passwords are encrypted on the backup server.</small>
                </div>
                {selectedDatabaseProfileId && <button className="button button-secondary database-profile-delete" type="button" onClick={handleDeleteDatabaseProfile} disabled={deleteDatabaseConnectionMutation.isPending || loadDatabaseConnectionMutation.isPending}>{deleteDatabaseConnectionMutation.isPending ? <><Loader2 size={14} className="spin" /> Deleting…</> : <><Trash2 size={14} /> Delete</>}</button>}
              </div>
              {databaseConnectionsQuery.isError && <Notice>{databaseConnectionsQuery.error.message}</Notice>}
              {loadDatabaseConnectionMutation.isError && <Notice>{loadDatabaseConnectionMutation.error.message}</Notice>}
              {deleteDatabaseConnectionMutation.isError && <Notice>{deleteDatabaseConnectionMutation.error.message}</Notice>}
              <div className="form-grid">
                <div className="form-field"><label className="field-label" htmlFor="engine">Database engine</label><select id="engine" value={connection.engine} onChange={(event) => { const engine = event.target.value as Engine; setConnection((current) => ({ ...current, engine, port: defaultPorts[engine], schema: engine === 'postgres' ? current.schema : undefined })); setSelectedTables([]); tablesMutation.reset() }}><option value="postgres">PostgreSQL</option><option value="mysql">MySQL</option><option value="sqlserver">SQL Server</option></select></div>
                <div className="form-field"><label className="field-label" htmlFor="db-host">Host / IP address</label><input id="db-host" value={connection.host} onChange={(event) => updateConnection('host', event.target.value)} placeholder="db.example.com" autoComplete="off" /></div>
                <div className="form-field"><label className="field-label" htmlFor="db-port">Port</label><input id="db-port" type="number" min="1" max="65535" value={connection.port} onChange={(event) => updateConnection('port', Number(event.target.value))} placeholder={String(portPlaceholder)} /></div>
                <div className="form-field"><label className="field-label" htmlFor="db-name">Database name</label><input id="db-name" value={connection.database} onChange={(event) => updateConnection('database', event.target.value)} placeholder="production_db" autoComplete="off" /></div>
                <div className="form-field"><label className="field-label" htmlFor="db-username">Username</label><input id="db-username" value={connection.username} onChange={(event) => updateConnection('username', event.target.value)} placeholder="Database user" autoComplete="off" /></div>
                <div className="form-field"><label className="field-label" htmlFor="db-password">Password</label><input id="db-password" type="password" value={connection.password} onChange={(event) => updateConnection('password', event.target.value)} placeholder="Database password" autoComplete="new-password" /></div>
                {connection.engine === 'postgres' && <div className="form-field"><label className="field-label" htmlFor="db-schema">Schema <span className="optional-label">OPTIONAL</span></label><input id="db-schema" value={connection.schema ?? ''} onChange={(event) => updateConnection('schema', event.target.value)} placeholder="public" autoComplete="off" /></div>}
              </div>
              {tablesMutation.isError && <Notice>{tablesMutation.error.message}</Notice>}
              <div className="discover-actions">
                <div className="connection-note"><Info size={15} /><span>Credentials are used to connect for table discovery and backup requests.</span></div>
                <div className="database-discover-buttons">
                  <button className="button button-secondary" type="button" onClick={() => { const selected = databaseConnectionsQuery.data?.find((profile) => profile.id === selectedDatabaseProfileId); setDatabaseProfileName(selected?.name ?? ''); setShowDatabaseProfileForm(true) }} disabled={!canSaveDatabaseProfile || loadDatabaseConnectionMutation.isPending || saveDatabaseConnectionMutation.isPending}>
                    <Save size={14} /> {selectedDatabaseProfileId ? 'Update connection' : 'Save connection'}
                  </button>
                  <button className="button button-secondary" type="button" onClick={() => tablesMutation.mutate()} disabled={!connection.host || !connection.database || !connection.username || !connection.password || connection.port < 1 || connection.port > 65535 || tablesMutation.isPending || loadDatabaseConnectionMutation.isPending}>
                    {tablesMutation.isPending ? <><Loader2 size={16} className="spin" /> Connecting…</> : <><RefreshCw size={15} /> Find tables</>}
                  </button>
                </div>
              </div>
              {showDatabaseProfileForm && <form className="database-profile-save-form" onSubmit={handleSaveDatabaseProfile}>
                <div className="database-profile-save-copy"><strong>{selectedDatabaseProfileId ? 'Update saved connection' : 'Save connection'}</strong><small>The password is encrypted before it is stored on the backup server.</small></div>
                <div className="form-field"><label className="field-label" htmlFor="database-profile-name">Connection name</label><input id="database-profile-name" value={databaseProfileName} onChange={(event) => setDatabaseProfileName(event.target.value)} maxLength={255} placeholder="Production database" required /></div>
                <div className="database-profile-save-actions">
                  <button className="button button-primary" type="submit" disabled={!canSaveDatabaseProfile || !databaseProfileName.trim() || saveDatabaseConnectionMutation.isPending}>{saveDatabaseConnectionMutation.isPending ? <><Loader2 size={14} className="spin" /> Saving…</> : selectedDatabaseProfileId ? 'Update connection' : 'Save connection'}</button>
                  <button className="button button-secondary" type="button" onClick={() => setShowDatabaseProfileForm(false)} disabled={saveDatabaseConnectionMutation.isPending}>Cancel</button>
                </div>
              </form>}
              {saveDatabaseConnectionMutation.isError && <Notice>{saveDatabaseConnectionMutation.error.message}</Notice>}

              {tablesMutation.data && <div className="database-backup-scope">
                <div className="database-backup-scope-heading"><strong>Backup scope</strong><small>Back up the full database or choose specific tables.</small></div>
                <div className="database-scope-options" role="group" aria-label="Database backup scope">
                  <button className={`database-scope-option${databaseBackupScope === 'all' ? ' database-scope-option-selected' : ''}`} type="button" aria-pressed={databaseBackupScope === 'all'} onClick={() => setDatabaseBackupScope('all')}>
                    <span className="database-scope-icon"><DatabaseBackup size={17} /></span>
                    <span className="database-scope-copy"><strong>Full database</strong><small>PostgreSQL and MySQL use native full-database dumps. SQL Server exports data from all {tablesMutation.data.tables.length} discovered base tables.</small></span>
                    <span className="database-scope-check">{databaseBackupScope === 'all' && <Check size={13} />}</span>
                  </button>
                  <button className={`database-scope-option${databaseBackupScope === 'selected' ? ' database-scope-option-selected' : ''}`} type="button" aria-pressed={databaseBackupScope === 'selected'} onClick={() => setDatabaseBackupScope('selected')}>
                    <span className="database-scope-icon"><Table2 size={17} /></span>
                    <span className="database-scope-copy"><strong>Selected tables</strong><small>Choose only the tables you need from the list below.</small></span>
                    <span className="database-scope-check">{databaseBackupScope === 'selected' && <Check size={13} />}</span>
                  </button>
                </div>
              </div>}
              {tablesMutation.data && <div className="table-picker">
                <div className="table-picker-heading"><div><div className="eyebrow">{engineLabel(connection.engine)} <span className="eyebrow-divider">/</span> {connection.database}</div><h3>Database tables <span className="count-chip">{tablesMutation.data.tables.length}</span></h3></div>{databaseBackupScope === 'selected' && tablesMutation.data.tables.length > 0 && <button className="text-button" type="button" onClick={selectAllTables}>{selectedTables.length === tablesMutation.data.tables.length ? 'Clear selection' : 'Select all'}</button>}</div>
                {tablesMutation.data.tables.length === 0 ? <div className="browser-empty">No base tables were found for this connection.</div> : <div className="table-list">{tablesMutation.data.tables.map((table) => {
                  const key = tableId(table)
                  const checked = databaseBackupScope === 'all' || selectedTables.some((item) => tableId(item) === key)
                  return <label key={key} className={`table-option${checked ? ' table-option-selected' : ''}`}><input type="checkbox" checked={checked} disabled={databaseBackupScope === 'all'} onChange={() => toggleTable(table)} /><span className="table-check"><Check size={12} /></span><span className="table-db-icon"><Table2 size={15} /></span><span className="table-copy"><strong>{table.name}</strong><small>{table.schema || connection.schema || 'default schema'}</small></span><span className="table-tag">TABLE</span></label>
                })}</div>}
                <div className="browser-footer"><span>{tablesMutation.data.tables.length} tables found</span><span>{databaseBackupScope === 'all' ? 'All tables included' : `${selectedTables.length} selected`}</span></div>
              </div>}
              {!tablesMutation.data && <div className="database-placeholder"><span><DatabaseBackup size={20} /></span><div><strong>Full database backup is selected</strong><small>Complete the connection and start the backup directly, or click Find tables to choose specific tables.</small></div></div>}
            </section>
          )}

          <section className="setup-card final-card">
            <div className="setup-step-row"><span className="step-number">03</span><div><h2>Review and start</h2><p>Review your selection before creating this backup job.</p></div></div>
            <div className="review-config-stack">
              <section className="review-config-section" aria-labelledby="review-backup-heading">
                <div className="review-config-section-heading"><span>01</span><div><strong id="review-backup-heading">Backup contents</strong><small>Confirm the source and selected items.</small></div></div>
                <div className="review-summary"><span className={`review-icon${mode === 'database' ? ' review-icon-db' : ' review-icon-ssh'}`}>{mode === 'database' ? <Database size={18} /> : <Server size={18} />}</span><div className="review-copy"><strong>{mode === 'database' ? (connection.database || 'Database backup') : (sshSelection?.connectionName || 'SSH backup')}</strong><small>{mode === 'database' ? `${engineLabel(connection.engine)}${connection.host ? ` · ${connection.host}` : ''}` : (sshSelection?.paths.slice(0, 2).join(', ') || 'Choose a saved connection and remote paths')}</small></div><span className="review-count">{mode === 'database' ? databaseBackupSummary : `${sshSelection?.paths.length ?? 0} ${sshSelection?.paths.length === 1 ? 'path' : 'paths'}`}</span></div>
              </section>
              <section className="review-config-section review-destination-section" aria-labelledby="review-destination-heading">
                <div className="review-config-section-heading"><span>02</span><div><strong id="review-destination-heading">Storage destination</strong><small>Choose where the finished backup should be saved.</small></div></div>
                <div className="review-destination-fields">
                  <div className="form-field review-storage-type-field">
                    <label className="field-label" htmlFor="manual-backup-storage">Save this backup to</label>
                    <select id="manual-backup-storage" value={manualStorageType} onChange={(event) => { const selected = event.target.value as BackupStorageType; setManualStorageType(selected); if (selected === 'local') setManualDestinationFolderId(null) }} disabled={backupMutation.isPending}>
                      <option value="local">Local storage and download</option>
                      <option value="google_drive" disabled={!googleDriveStatusQuery.data?.connected}>Google Drive and download{googleDriveStatusQuery.data?.connected ? '' : ' — connect first'}</option>
                    </select>
                    <small className="field-help">{manualStorageType === 'google_drive' ? 'The backup is saved in this Drive folder and downloaded to your browser when complete.' : 'The backup is saved on the server and downloaded to your browser when complete.'}</small>
                    {!googleDriveStatusQuery.data?.connected && <button className="text-button" type="button" onClick={() => navigate('/app/storage')}>Open Storage to connect Google Drive</button>}
                  </div>
                  {manualStorageType === 'google_drive' && googleDriveStatusQuery.data?.connected && (
                    <div className="form-field review-folder-field">
                      <label className="field-label" htmlFor="manual-backup-folder">Google Drive folder</label>
                      <GoogleDriveFolderPicker id="manual-backup-folder" token={token!} value={manualDestinationFolder} folderId={manualDestinationFolderId} onChange={(value, folderId) => { setManualDestinationFolder(value); setManualDestinationFolderId(folderId ?? null) }} disabled={backupMutation.isPending} />
                    </div>
                  )}
                </div>
              </section>
            </div>
            {backupMutation.isError && <Notice>{backupMutation.error.message}</Notice>}
            {backupMutation.isPending && <div className="backup-progress" aria-live="polite"><div className="backup-progress-current" role="status"><Loader2 size={15} className="spin" /><span>{backupProgress || 'Processing backup…'}</span></div>{backupProgressLog.length > 0 && <ol className="backup-progress-log" aria-label="Recent backup activity">{backupProgressLog.slice(-5).map((entry, index) => <li key={`${entry.at}-${index}`}><time>{new Date(entry.at).toLocaleTimeString()}</time><span>{entry.message}</span></li>)}</ol>}</div>}
            <div className="create-row review-start-row"><div className="create-assurance"><ShieldCheck size={15} /><span>{manualStorageType === 'google_drive' ? `Backup will be uploaded to Google Drive${manualDestinationFolder ? ` / ${manualDestinationFolder}` : ''} and downloaded when ready.` : 'Backups are compressed on the server and downloaded when ready.'}</span></div><button className="button button-primary backup-action-button" onClick={() => backupMutation.mutate()} disabled={!canStartBackup || backupMutation.isPending}>{backupMutation.isPending ? <><Loader2 size={16} className="spin" /><span className="backup-button-label">{backupProgress || 'Processing…'}</span></> : <>Start backup <ArrowRight size={16} /></>}</button></div>
          </section>

          <section className="setup-card schedule-config-card">
            <div className="setup-step-row"><span className="step-number"><CalendarClock size={16} /></span><div><h2>Save a backup schedule</h2><p>Run this same selection automatically and retain backups for a time window.</p></div></div>
            <form className="schedule-config-form" onSubmit={(event) => { event.preventDefault(); scheduleMutation.mutate(scheduleTitle.trim()) }}>
              <section className="schedule-config-section" aria-labelledby="schedule-backup-heading">
                <div className="schedule-config-section-heading"><span>01</span><div><strong id="schedule-backup-heading">Backup details</strong><small>Confirm what this schedule will back up.</small></div></div>
                <div className="schedule-backup-summary">
                  <span className={`schedule-backup-icon${mode === 'database' ? ' schedule-backup-icon-database' : ''}`}>{mode === 'database' ? <Database size={17} /> : <Server size={17} />}</span>
                  <div className="schedule-backup-copy"><strong>{scheduleBackupTitle}</strong><small>{scheduleBackupSource}</small><small className="schedule-backup-contents">{scheduleBackupContents}</small></div>
                  <span className="schedule-backup-scope">{scheduleBackupScope}</span>
                </div>
              </section>
              <section className="schedule-config-section" aria-labelledby="schedule-details-heading">
                <div className="schedule-config-section-heading"><span>02</span><div><strong id="schedule-details-heading">Schedule details</strong><small>Set the timing and retention window.</small></div></div>
                <div className="schedule-name-fields">
                  <div className="form-field"><label className="field-label" htmlFor="schedule-title">Schedule title</label><input id="schedule-title" required maxLength={255} value={scheduleTitle} onChange={(event) => setScheduleTitle(event.target.value)} placeholder="Production database" autoComplete="off" /></div>
                  <div className="form-field"><label className="field-label" htmlFor="schedule-file-name">Name result file</label><input id="schedule-file-name" className="schedule-file-name-input" type="text" readOnly value={scheduleFileNameResult} placeholder="production-database-YYYY-MM-DD-HH-MM-SS-utc.zip" title={scheduleFileNameResult || undefined} /><small className="field-help">The timestamp is filled in for each scheduled run.</small></div>
                </div>
                <div className="form-grid schedule-config-grid">
                  <div className="form-field"><label className="field-label" htmlFor="schedule-frequency">Repeat</label><select id="schedule-frequency" value={scheduleFrequency} onChange={(event) => { const frequency = event.target.value as ScheduleFrequency; setScheduleFrequency(frequency); setRetentionPeriod('1') }}><option value="hourly">Every hour</option><option value="daily">Every day</option></select></div>
                  <div className="form-field"><label className="field-label" htmlFor="schedule-start">First run</label><input id="schedule-start" type="datetime-local" required min={toLocalDateTimeInput(new Date(Date.now() + 60_000))} value={scheduleStartAt} onChange={(event) => setScheduleStartAt(event.target.value)} /></div>
                  <div className="form-field"><label className="field-label" htmlFor="schedule-retention">Keep backups for ({retentionUnit})</label><input id="schedule-retention" type="number" required min="1" max={retentionMax} value={retentionPeriod} onChange={(event) => setRetentionPeriod(event.target.value)} /></div>
                </div>
              </section>
              <section className="schedule-config-section schedule-destination-section" aria-labelledby="schedule-destination-heading">
                <div className="schedule-config-section-heading"><span>03</span><div><strong id="schedule-destination-heading">Storage destination</strong><small>Choose where scheduled backup files will be saved.</small></div></div>
                <div className="schedule-destination-fields">
                  <div className="form-field schedule-storage-field"><label className="field-label" htmlFor="schedule-storage">Save backups to</label><select id="schedule-storage" value={storageType} onChange={(event) => { const selected = event.target.value as BackupStorageType; setStorageType(selected); if (selected === 'local') setDestinationFolderId(null) }}><option value="local">Local storage</option><option value="google_drive" disabled={!googleDriveStatusQuery.data?.connected}>Google Drive{googleDriveStatusQuery.data?.connected ? '' : ' — connect first'}</option></select><small className="field-help">{storageType === 'google_drive' ? 'Choose a Drive folder or enter a path to create one.' : 'Saved under the server’s BACKUP_OUTPUT_DIR.'}</small>{!googleDriveStatusQuery.data?.connected && <button className="text-button" type="button" onClick={() => navigate('/app/storage')}>Open Storage to connect Google Drive</button>}</div>
                  <div className="form-field schedule-folder-field"><label className="field-label" htmlFor="schedule-folder">Save backups to folder</label>{storageType === 'google_drive' && token ? <GoogleDriveFolderPicker id="schedule-folder" token={token} value={destinationFolder} folderId={destinationFolderId} onChange={(value, folderId) => { setDestinationFolder(value); setDestinationFolderId(folderId ?? null) }} disabled={!googleDriveStatusQuery.data?.connected || scheduleMutation.isPending} /> : <><div className="input-with-icon"><Folder size={15} /><input id="schedule-folder" required maxLength={500} value={destinationFolder} onChange={(event) => { setDestinationFolder(event.target.value); setDestinationFolderId(null) }} placeholder="scheduled/production" autoComplete="off" /></div><small className="field-help">Enter a folder relative to the local backup directory.</small></>}</div>
                </div>
              </section>
              {storageType === 'google_drive' && !googleDriveStatusQuery.data?.connected && <Notice>{googleDriveStatusQuery.isError ? 'Could not verify the Google Drive connection.' : 'Connect Google Drive in Storage before saving this schedule.'}</Notice>}
              <p className="schedule-config-note"><LockKeyhole size={14} /> Database credentials are encrypted for scheduled runs. Older backups are removed only after a new scheduled backup succeeds.</p>
              {scheduleMutation.isError && <Notice>{scheduleMutation.error.message}</Notice>}
              <div className="create-row schedule-save-row"><div className="create-assurance"><CalendarClock size={15} /><span>Run {scheduleFrequency === 'hourly' ? 'every hour' : 'every day'}; keep backups from the last {retentionValue >= 1 && retentionValue <= retentionMax ? retentionValue : '—'} {retentionUnit} in {storageType === 'google_drive' ? 'Google Drive' : 'local storage'}.</span></div><button className="button button-primary" type="submit" disabled={!canSchedule || scheduleMutation.isPending}>{scheduleMutation.isPending ? <><Loader2 size={16} className="spin" /> Saving schedule…</> : <>Save schedule <ArrowRight size={16} /></>}</button></div>
            </form>
          </section>
        </div>

        <aside className="setup-side">
          <div className="side-summary-card"><div className="side-summary-head"><span className="side-summary-icon"><ShieldCheck size={18} /></span><span className="secure-tag"><span className="online-dot" /> READY</span></div><h3>A safer way to<br />stay prepared.</h3><p>Build reliable backups from the data you depend on.</p><div className="summary-rule" /><div className="summary-item"><span className="summary-check"><Check size={12} /></span><span><strong>Server-side processing</strong><small>Backups run on your VPS.</small></span></div><div className="summary-item"><span className="summary-check"><Check size={12} /></span><span><strong>Source selection</strong><small>Choose specific paths or tables.</small></span></div><div className="summary-item"><span className="summary-check"><Check size={12} /></span><span><strong>Central job history</strong><small>Track every backup in one place.</small></span></div></div>
          <div className="help-card"><span className="help-card-top"><Info size={16} /> BEFORE YOU START</span><p>Make sure the backup service can read the selected files and reach the database host from your server.</p><a href="/docs" onClick={(event) => event.preventDefault()}>Read setup guide <ArrowRight size={13} /></a></div>
        </aside>
      </div>
    </div>
  )
}
