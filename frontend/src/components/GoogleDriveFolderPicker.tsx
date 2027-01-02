import { useId, useState, type ClipboardEvent, type FocusEvent } from 'react'
import { ChevronRight, Folder, Loader2 } from 'lucide-react'
import { getGoogleDriveFolder, getGoogleDrivePickerConfig, listGoogleDriveFolders, type GoogleDriveFolder } from '../lib/api'

type PickerDocument = { id?: string; name?: string }
type PickerResponse = { action?: string; docs?: PickerDocument[] }
type PickerView = {
  setIncludeFolders: (include: boolean) => PickerView
  setSelectFolderEnabled: (enabled: boolean) => PickerView
  setMimeTypes: (types: string) => PickerView
  setEnableDrives: (enabled: boolean) => PickerView
}
type PickerBuilder = {
  addView: (view: PickerView) => PickerBuilder
  setOAuthToken: (token: string) => PickerBuilder
  setDeveloperKey: (key: string) => PickerBuilder
  setAppId: (appId: string) => PickerBuilder
  setTitle: (title: string) => PickerBuilder
  setCallback: (callback: (data: PickerResponse) => void) => PickerBuilder
  build: () => { setVisible: (visible: boolean) => void }
}
type PickerApi = {
  DocsView: new (viewId: string) => PickerView
  ViewId: { FOLDERS: string }
  PickerBuilder: new () => PickerBuilder
}
type PickerWindow = Window & {
  gapi?: { load: (name: string, callback: () => void) => void }
  google?: { picker?: PickerApi }
}

let pickerApiLoad: Promise<PickerApi> | null = null

function loadPickerApi(): Promise<PickerApi> {
  const pickerWindow = window as PickerWindow
  if (pickerWindow.google?.picker) return Promise.resolve(pickerWindow.google.picker)
  if (pickerApiLoad) return pickerApiLoad

  pickerApiLoad = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://apis.google.com/js/api.js'
    script.async = true
    script.onload = () => {
      if (!pickerWindow.gapi) {
        reject(new Error('Google Picker could not load.'))
        return
      }
      pickerWindow.gapi.load('picker', () => {
        if (pickerWindow.google?.picker) resolve(pickerWindow.google.picker)
        else reject(new Error('Google Picker could not load.'))
      })
    }
    script.onerror = () => reject(new Error('Could not load Google Picker from Google.'))
    document.head.appendChild(script)
  })
  return pickerApiLoad
}

function parseFolderId(value: string): string | null {
  const normalized = value.trim()
  if (!normalized) return null
  try {
    const urlValue = normalized.startsWith('drive.google.com/') ? `https://${normalized}` : normalized
    const url = new URL(urlValue)
    if (url.hostname !== 'drive.google.com') return null
    const queryId = url.searchParams.get('id')
    if (queryId) return queryId
    const parts = url.pathname.split('/').filter(Boolean)
    const folderIndex = parts.lastIndexOf('folders')
    if (folderIndex >= 0 && parts[folderIndex + 1]) return decodeURIComponent(parts[folderIndex + 1])
    return null
  } catch {
    return /^[A-Za-z0-9_-]{20,}$/.test(normalized) ? normalized : null
  }
}

type Props = {
  token: string
  value: string
  folderId?: string | null
  onChange: (value: string, folderId?: string | null) => void
  disabled?: boolean
  id?: string
}

export function GoogleDriveFolderPicker({ token, value, folderId, onChange, disabled = false, id }: Props) {
  const generatedId = useId()
  const [isOpen, setIsOpen] = useState(false)
  const [browsePath, setBrowsePath] = useState('')
  const [folders, setFolders] = useState<GoogleDriveFolder[]>([])
  const [nextPageToken, setNextPageToken] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [isPickerLoading, setIsPickerLoading] = useState(false)
  const [isResolvingReference, setIsResolvingReference] = useState(false)
  const [error, setError] = useState('')
  const [pickerMessage, setPickerMessage] = useState('')

  async function loadFolders(path: string, pageToken?: string | null) {
    setBrowsePath(path)
    setIsLoading(true)
    setError('')
    if (!pageToken) {
      setFolders([])
      setNextPageToken(null)
    }
    try {
      const result = await listGoogleDriveFolders(token, path, pageToken)
      setFolders((current) => pageToken ? [...current, ...result.folders] : result.folders)
      setNextPageToken(result.next_page_token)
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not list Google Drive folders.')
      if (!pageToken) setFolders([])
      setNextPageToken(null)
    } finally {
      setIsLoading(false)
    }
  }

  function openBrowser() {
    setIsOpen(true)
    void loadFolders('')
  }

  function closeBrowser() {
    setIsOpen(false)
    setError('')
  }

  function navigateTo(path: string) {
    void loadFolders(path)
  }

  function navigateUp() {
    const parts = browsePath.split('/').filter(Boolean)
    parts.pop()
    navigateTo(parts.join('/'))
  }

  function chooseFolder(path: string) {
    onChange(path, null)
    closeBrowser()
  }

  async function resolvePastedFolder(folderId: string) {
    setPickerMessage('')
    setIsResolvingReference(true)
    onChange('', null)
    try {
      const selected = await getGoogleDriveFolder(token, folderId)
      onChange(selected.name, selected.id)
    } catch (referenceError) {
      setPickerMessage(referenceError instanceof Error
        ? `${referenceError.message} Choose the folder in Google Picker to grant this app access.`
        : 'Could not verify that Google Drive folder. Choose it in Google Picker to grant this app access.')
    } finally {
      setIsResolvingReference(false)
    }
  }

  function handleFolderPaste(event: ClipboardEvent<HTMLInputElement>) {
    const pasted = event.clipboardData.getData('text')
    const folderId = parseFolderId(pasted)
    if (!folderId) return
    event.preventDefault()
    void resolvePastedFolder(folderId)
  }

  function handleFolderBlur(event: FocusEvent<HTMLInputElement>) {
    const inputFolderId = parseFolderId(event.currentTarget.value)
    if (inputFolderId && !folderId) void resolvePastedFolder(inputFolderId)
  }

  async function openGooglePicker() {
    setPickerMessage('')
    setIsPickerLoading(true)
    try {
      const config = await getGoogleDrivePickerConfig(token)
      if (!config.configured || !config.api_key || !config.app_id || !config.access_token) {
        setPickerMessage('Google Picker is not configured. Set GOOGLE_PICKER_API_KEY and GOOGLE_CLOUD_PROJECT_NUMBER in the backend .env, then restart the backend. See the Google Picker setup steps in README.md.')
        setIsPickerLoading(false)
        return
      }
      const pickerApi = await loadPickerApi()
      const view = new pickerApi.DocsView(pickerApi.ViewId.FOLDERS)
      view.setIncludeFolders(true)
      view.setSelectFolderEnabled(true)
      view.setMimeTypes('application/vnd.google-apps.folder')
      view.setEnableDrives(true)
      const picker = new pickerApi.PickerBuilder()
        .addView(view)
        .setOAuthToken(config.access_token)
        .setDeveloperKey(config.api_key)
        .setAppId(config.app_id)
        .setTitle('Choose a Google Drive folder')
        .setCallback((result) => {
          if (result.action === 'picked') {
            const selected = result.docs?.[0]
            if (selected?.id) onChange(selected.name?.trim() || 'Google Drive folder', selected.id)
          }
          setIsPickerLoading(false)
        })
        .build()
      picker.setVisible(true)
    } catch (pickerError) {
      pickerApiLoad = null
      setPickerMessage(pickerError instanceof Error ? pickerError.message : 'Could not open Google Picker.')
      setIsPickerLoading(false)
    }
  }

  const breadcrumbs = browsePath ? browsePath.split('/').filter(Boolean) : []

  return (
    <div className="drive-folder-picker">
      <div className="drive-folder-picker-input-row">
        <div className="input-with-icon"><Folder size={15} /><input id={id ?? generatedId} required maxLength={500} value={value} onChange={(event) => { setPickerMessage(''); onChange(event.target.value, null) }} onPaste={handleFolderPaste} onBlur={handleFolderBlur} placeholder="folder path, Drive folder URL, or ID" autoComplete="off" disabled={disabled || isResolvingReference} /></div>
        <div className="drive-folder-picker-actions">
          <button type="button" className="button button-secondary" onClick={openBrowser} disabled={disabled || isPickerLoading || isResolvingReference}><Folder size={14} /> Browse available</button>
          <button type="button" className="button button-secondary" onClick={() => void openGooglePicker()} disabled={disabled || isPickerLoading || isResolvingReference}>
            {isPickerLoading || isResolvingReference ? <><Loader2 size={14} className="spin" /> {isResolvingReference ? 'Checking folder…' : 'Opening…'}</> : <><Folder size={14} /> Pick from Google Drive</>}
          </button>
        </div>
      </div>
      <small className="field-help">Choose an existing folder, paste its Google Drive URL or ID, or enter a relative path. New path segments are created when the first backup runs.{folderId ? ' This selection is saved by its Drive folder ID.' : ''}</small>
      {pickerMessage && <div className="drive-folder-browser-message" role="alert">{pickerMessage}</div>}

      {isOpen && <div className="drive-folder-browser" aria-label="Google Drive folder browser" aria-busy={isLoading}>
        <div className="drive-folder-browser-heading">
          <div><strong>Google Drive folders</strong><small>Showing folders currently available to this app.</small></div>
          <button type="button" className="text-button" onClick={closeBrowser}>Close</button>
        </div>
        <p className="drive-folder-scope-note">With the current Drive permission, folders not created or previously opened by this app may not appear.</p>
        <div className="drive-folder-breadcrumbs" aria-label="Current folder">
          <button type="button" onClick={() => navigateTo('')} disabled={!browsePath || isLoading}>My Drive</button>
          {breadcrumbs.map((part, index) => {
            const path = breadcrumbs.slice(0, index + 1).join('/')
            return <span key={path}><ChevronRight size={13} /><button type="button" onClick={() => navigateTo(path)} disabled={path === browsePath || isLoading}>{part}</button></span>
          })}
        </div>
        <div className="drive-folder-browser-actions">
          {browsePath && <button type="button" className="button button-secondary" onClick={navigateUp} disabled={isLoading}>Up one folder</button>}
          <button type="button" className="button button-primary" onClick={() => chooseFolder(browsePath)} disabled={!browsePath || isLoading}>Use this folder</button>
        </div>
        {error && <div className="drive-folder-browser-message" role="alert">{error}</div>}
        {isLoading && <div className="drive-folder-browser-message"><Loader2 size={14} className="spin" /> Loading folders…</div>}
        {!isLoading && !error && folders.length === 0 && <div className="drive-folder-browser-message">No folders available here. You can still enter a folder path above.</div>}
        {folders.length > 0 && <div className="drive-folder-list">{folders.map((folder) => <div className="drive-folder-list-row" key={folder.id}>
          <button type="button" className="drive-folder-open" onClick={() => navigateTo(folder.path)} disabled={isLoading}>
            <Folder size={15} /><span>{folder.name}</span><ChevronRight size={14} />
          </button>
          <button type="button" className="text-button" onClick={() => chooseFolder(folder.path)} disabled={isLoading}>Select</button>
        </div>)}</div>}
        {nextPageToken && <button type="button" className="button button-secondary drive-folder-load-more" onClick={() => void loadFolders(browsePath, nextPageToken)} disabled={isLoading}>
          {isLoading ? <><Loader2 size={14} className="spin" /> Loading…</> : 'Load more folders'}
        </button>}
      </div>}
    </div>
  )
}
