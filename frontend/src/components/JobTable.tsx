import { useState } from 'react'
import { ArrowDownToLine, ArrowUpRight, Database, FolderOpen, LoaderCircle, Server } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { downloadBackup, formatBytes, formatDate, type BackupJob } from '../lib/api'

function Status({ status }: { status: string }) {
  const normalized = status.toLowerCase()
  const tone = normalized === 'completed' || normalized === 'success' ? 'success' : normalized === 'failed' || normalized === 'error' ? 'danger' : normalized === 'running' ? 'running' : normalized === 'expired' ? 'expired' : 'pending'
  const label = normalized === 'success' ? 'Completed' : status.charAt(0).toUpperCase() + status.slice(1)
  return <span className={`status-pill status-${tone}`}><i />{label}</span>
}

export function JobTable({ jobs, compact = false }: { jobs: BackupJob[]; compact?: boolean }) {
  if (jobs.length === 0) {
    return (
      <div className="empty-jobs">
        <span className="empty-icon"><FolderOpen size={21} /></span>
        <strong>No backups yet</strong>
        <span>Your first backup will appear here.</span>
      </div>
    )
  }

  const visibleJobs = compact ? jobs.slice(0, 5) : jobs
  return (
    <div className="table-scroll">
      <table className="jobs-table">
        <thead><tr><th>BACKUP SOURCE</th><th>TYPE</th><th>LAST RUN</th><th>SIZE</th><th>STATUS</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>
          {visibleJobs.map((job) => {
            const isDb = job.type === 'database'
            const isSsh = job.type === 'ssh' || job.type === 'remote'
            return (
              <tr key={job.id}>
                <td><div className="source-cell"><span className={`source-icon${isDb ? ' source-icon-db' : isSsh ? ' source-icon-ssh' : ''}`}>{isDb ? <Database size={16} /> : isSsh ? <Server size={16} /> : <FolderOpen size={16} />}</span><span className="source-copy"><strong title={job.source || `Backup #${job.id}`}>{job.source || `Backup #${job.id}`}</strong><small>{job.storage_type === 'google_drive' ? 'Google Drive' : 'Local storage'} · Job #{job.id}</small></span></div></td>
                <td><span className="type-label">{isDb ? 'Database' : isSsh ? 'SSH remote' : 'Files & folders'}</span></td>
                <td className="date-cell">{formatDate(job.created_at)}</td>
                <td className="size-cell">{formatBytes(job.size)}</td>
                <td><Status status={job.status} />{job.error && <small className="job-error">{job.error}</small>}</td>
                <td><BackupDownload job={job} /></td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function BackupDownload({ job }: { job: BackupJob }) {
  const { token } = useAuth()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const available = job.status.toLowerCase() === 'completed'

  async function handleDownload() {
    if (!token || !available || pending) return
    setError('')
    setPending(true)
    try {
      const blob = await downloadBackup(token, job.id)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = job.filename || `backup-${job.id}`
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not download this backup.')
    } finally {
      setPending(false)
    }
  }

  return (
    <span className="download-action">
      <button
        className="icon-button row-action"
        type="button"
        aria-label={`Download backup ${job.id}`}
        title={available ? 'Download backup' : 'Available after the backup completes'}
        onClick={() => void handleDownload()}
        disabled={!available || pending}
      >
        {pending ? <LoaderCircle size={16} className="spin" /> : <ArrowDownToLine size={16} />}
      </button>
      {error && <span className="download-error" role="status">{error}</span>}
    </span>
  )
}

export function SectionLink({ to }: { to: string }) {
  return <a href={to} className="section-link">View all <ArrowUpRight size={14} /></a>
}
