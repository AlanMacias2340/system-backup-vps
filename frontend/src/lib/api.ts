const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '')

export type Engine = 'postgres' | 'mysql' | 'sqlserver'

export type FileEntry = {
  name: string
  path: string
  type: 'file' | 'directory' | string
  size?: number | null
}

export type DatabaseTable = {
  name: string
  schema?: string | null
}

export type SelectedTable = {
  name: string
  schema?: string | null
}

type BackupTableRef = { name: string; schema?: string }

export type BackupPayload = ({ kind: 'database'; tables: BackupTableRef[] } & DatabaseConnection) | { kind: 'ssh'; connection_id: string | number; paths: string[] }
export type ScheduleFrequency = 'hourly' | 'daily'
export type BackupStorageType = 'local' | 'google_drive'

export type BackupSchedule = {
  id: string
  name: string
  kind: 'database' | 'ssh'
  storage_type: BackupStorageType
  destination_folder: string
  destination_folder_id?: string | null
  frequency: ScheduleFrequency
  start_at: string
  next_run_at: string
  retention_period: number
  enabled: boolean
  created_at: string
  last_run_at?: string | null
  last_job_id?: string | null
  last_status?: string | null
  last_error?: string | null
  successful_runs: number
  failed_runs: number
}

export type GoogleDriveStorageStatus = {
  configured: boolean
  connected: boolean
  connection_status: 'not_configured' | 'not_connected' | 'connected' | 'authorization_required' | 'access_denied' | 'verification_unavailable'
  connected_at: string | null
  client_id: string | null
  redirect_uri: string | null
}

export type GoogleDriveFolder = {
  id: string
  name: string
  path: string
}

export type GoogleDriveFolderList = {
  path: string
  folders: GoogleDriveFolder[]
  next_page_token: string | null
}

export type GoogleDrivePickerConfig = {
  configured: boolean
  api_key: string | null
  app_id: string | null
  access_token: string | null
}

export type BackupScheduleInput = {
  name: string
  backup: BackupPayload
  storage_type: BackupStorageType
  destination_folder: string
  destination_folder_id?: string | null
  frequency: ScheduleFrequency
  start_at: string
  retention_period: number
}

export type BackupJob = {
  id: string | number
  source?: string
  type?: string
  storage_type?: BackupStorageType
  status: string
  created_at?: string
  size?: number | string | null
  filename?: string | null
  error?: string | null
  progress?: string
  progress_log?: BackupProgressEntry[]
}

export type BackupProgressEntry = { at: string; message: string }

export type DatabaseConnection = {
  engine: Engine
  host: string
  port: number
  database: string
  username: string
  password: string
  schema?: string
}

export type SavedDatabaseConnection = {
  id: string
  name: string
  engine: Engine
  host: string
  port: number | null
  database: string
  username: string
  schema?: string | null
  created_at: string
  updated_at: string
}

export type DatabaseConnectionProfileInput = DatabaseConnection & { name: string }

export type SshConnectionMetadata = {
  id: string | number
  name: string
  host: string
  port: number
  username: string
}

export type SshConnectionInput = {
  name: string
  host: string
  port: number
  username: string
  auth_method: 'password' | 'private_key'
  password?: string
  private_key?: string
  passphrase?: string
  host_key_fingerprint: string
}

function normalizeConnection(connection: DatabaseConnection) {
  const { schema, ...fields } = connection
  return schema?.trim() ? { ...fields, schema: schema.trim() } : fields
}

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(path: string, token?: string, init?: RequestInit): Promise<T> {
  let response: Response
  const headers = new Headers(init?.headers)
  if (init?.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers,
    })
  } catch {
    throw new ApiError('Could not reach the backup API. Check that the Python server is running.', 0)
  }

  if (!response.ok) {
    let message = `Request failed (${response.status})`
    try {
      const body = await response.json() as { detail?: string | { msg?: string } }
      if (typeof body.detail === 'string') message = body.detail
      else if (body.detail?.msg) message = body.detail.msg
    } catch {
      // Keep the HTTP status message when the API does not return JSON.
    }
    throw new ApiError(message, response.status)
  }

  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export async function login(username: string, password: string) {
  return request<{ access_token: string; token_type: string; expires_at: number }>('/api/auth/login', undefined, {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

export async function getTables(token: string, connection: DatabaseConnection) {
  return request<{ tables: DatabaseTable[] }>('/api/databases/tables', token, {
    method: 'POST',
    body: JSON.stringify(normalizeConnection(connection)),
  })
}

export function getDatabaseConnections(token: string) {
  return request<SavedDatabaseConnection[]>('/api/databases/connections', token)
}

export function loadDatabaseConnection(token: string, profileId: string) {
  return request<SavedDatabaseConnection & { password: string }>(`/api/databases/connections/${encodeURIComponent(profileId)}/load`, token, { method: 'POST' })
}

export function saveDatabaseConnection(token: string, input: DatabaseConnectionProfileInput) {
  const { name, ...connection } = input
  return request<SavedDatabaseConnection>('/api/databases/connections', token, {
    method: 'POST',
    body: JSON.stringify({ name: name.trim(), ...normalizeConnection(connection) }),
  })
}

export function updateDatabaseConnection(token: string, profileId: string, input: DatabaseConnectionProfileInput) {
  const { name, ...connection } = input
  return request<SavedDatabaseConnection>(`/api/databases/connections/${encodeURIComponent(profileId)}`, token, {
    method: 'PUT',
    body: JSON.stringify({ name: name.trim(), ...normalizeConnection(connection) }),
  })
}

export function deleteDatabaseConnection(token: string, profileId: string) {
  return request<{ deleted: boolean }>(`/api/databases/connections/${encodeURIComponent(profileId)}`, token, { method: 'DELETE' })
}

export async function getSshHostKey(token: string, host: string, port: number) {
  return request<{ fingerprint: string }>('/api/ssh/host-key', token, {
    method: 'POST',
    body: JSON.stringify({ host, port }),
  })
}

export async function getSshConnections(token: string) {
  return request<SshConnectionMetadata[]>('/api/ssh/connections', token)
}

export async function saveSshConnection(token: string, connection: SshConnectionInput) {
  return request<SshConnectionMetadata>('/api/ssh/connections', token, {
    method: 'POST',
    body: JSON.stringify(connection),
  })
}

export async function deleteSshConnection(token: string, id: string | number) {
  return request<void>(`/api/ssh/connections/${encodeURIComponent(id)}`, token, { method: 'DELETE' })
}

export async function getSshFiles(token: string, id: string | number, path?: string) {
  const query = path ? `?path=${encodeURIComponent(path)}` : ''
  return request<{ current_path: string | null; entries: FileEntry[] }>(
    `/api/ssh/connections/${encodeURIComponent(id)}/files${query}`,
    token,
  )
}

export async function getBackups(token: string) {
  const result = await request<BackupJob[] | { jobs: BackupJob[] }>('/api/backups', token)
  return Array.isArray(result) ? result : result.jobs
}

export async function getBackup(token: string, jobId: string | number) {
  return request<BackupJob>(`/api/backups/${encodeURIComponent(jobId)}`, token)
}

export async function getBackupSchedules(token: string) {
  return request<BackupSchedule[]>('/api/schedules', token)
}

export async function createBackupSchedule(token: string, input: BackupScheduleInput) {
  const backup = input.backup.kind === 'database'
    ? { ...normalizeConnection(input.backup), kind: input.backup.kind, tables: input.backup.tables }
    : input.backup
  return request<BackupSchedule>('/api/schedules', token, {
    method: 'POST',
    body: JSON.stringify({ ...input, backup }),
  })
}

export async function setBackupScheduleEnabled(token: string, id: string, enabled: boolean) {
  return request<BackupSchedule>(`/api/schedules/${encodeURIComponent(id)}`, token, {
    method: 'PATCH',
    body: JSON.stringify({ enabled }),
  })
}

export async function setBackupScheduleNextRun(token: string, id: string, nextRunAt: string) {
  return request<BackupSchedule>(`/api/schedules/${encodeURIComponent(id)}`, token, {
    method: 'PATCH',
    body: JSON.stringify({ next_run_at: nextRunAt }),
  })
}

export async function deleteBackupSchedule(token: string, id: string) {
  return request<{ deleted: boolean }>(`/api/schedules/${encodeURIComponent(id)}`, token, { method: 'DELETE' })
}

export function getGoogleDriveStorageStatus(token: string) {
  return request<GoogleDriveStorageStatus>('/api/storage/google-drive', token)
}

export function listGoogleDriveFolders(token: string, path: string, pageToken?: string | null) {
  const params = new URLSearchParams({ path })
  if (pageToken) params.set('page_token', pageToken)
  return request<GoogleDriveFolderList>(`/api/storage/google-drive/folders?${params.toString()}`, token)
}

export function getGoogleDriveFolder(token: string, folderId: string) {
  return request<{ id: string; name: string }>(`/api/storage/google-drive/folders/${encodeURIComponent(folderId)}`, token)
}

export function getGoogleDrivePickerConfig(token: string) {
  return request<GoogleDrivePickerConfig>('/api/storage/google-drive/picker', token)
}

export function saveGoogleDriveConfiguration(token: string, configuration: { client_id: string; client_secret?: string }) {
  return request<GoogleDriveStorageStatus>('/api/storage/google-drive/configuration', token, {
    method: 'POST',
    body: JSON.stringify(configuration),
  })
}

export function beginGoogleDriveConnection(token: string) {
  return request<{ authorization_url: string }>('/api/storage/google-drive/authorize', token, { method: 'POST' })
}

export function disconnectGoogleDrive(token: string) {
  return request<{ disconnected: boolean }>('/api/storage/google-drive', token, { method: 'DELETE' })
}

export async function downloadBackup(token: string, jobId: string | number) {
  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}/api/backups/${encodeURIComponent(jobId)}/download`, {
      headers: { Authorization: `Bearer ${token}` },
    })
  } catch {
    throw new ApiError('Could not reach the backup API. Check that the Python server is running.', 0)
  }

  if (!response.ok) {
    let message = `Request failed (${response.status})`
    try {
      const body = await response.json() as { detail?: string }
      if (body.detail) message = body.detail
    } catch {
      // Keep the HTTP status message when the API does not return JSON.
    }
    throw new ApiError(message, response.status)
  }

  return response.blob()
}

export async function createBackup(
  token: string,
  payload: BackupPayload,
  options: { storage_type?: BackupStorageType; destination_folder?: string; destination_folder_id?: string | null } = {},
) {
  const backup = payload.kind === 'database'
    ? { ...normalizeConnection(payload), kind: payload.kind, tables: payload.tables }
    : payload
  return request<BackupJob>('/api/backups', token, {
    method: 'POST',
    body: JSON.stringify({
      backup,
      storage_type: options.storage_type ?? 'local',
      ...(options.destination_folder ? { destination_folder: options.destination_folder } : {}),
      ...(options.destination_folder_id ? { destination_folder_id: options.destination_folder_id } : {}),
    }),
  })
}

export function formatBytes(value?: number | string | null) {
  if (value === undefined || value === null || value === '') return '—'
  const bytes = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(bytes) || bytes < 0) return String(value)
  if (bytes === 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  const unitIndex = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1)
  const rounded = bytes / 1024 ** unitIndex
  return `${rounded.toFixed(unitIndex === 0 ? 0 : 1)} ${units[unitIndex]}`
}

export function formatDate(value?: string) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}
