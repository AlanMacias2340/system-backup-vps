import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CalendarClock, Database, FileText, Loader2, Pause, Play, Plus, Server, Trash2, X } from 'lucide-react'
import { Link } from 'react-router'
import { useAuth } from '../auth/AuthContext'
import { Notice } from '../components/Notice'
import { ApiError, deleteBackupSchedule, formatDate, getBackup, getBackupSchedules, setBackupScheduleEnabled, setBackupScheduleNextRun, type BackupJob, type BackupSchedule } from '../lib/api'

function frequencyLabel(schedule: BackupSchedule) {
  return schedule.frequency === 'hourly' ? 'Every hour' : 'Every day'
}

function Status({ value }: { value?: string | null }) {
  if (!value) return <span className="schedule-status schedule-status-idle">Not run yet</span>
  const normalized = value.toLowerCase()
  return <span className={`schedule-status schedule-status-${normalized}`}>{value.charAt(0).toUpperCase() + value.slice(1)}</span>
}

function toLocalDateTimeInput(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 16)
}

function ScheduleLogsDialog({ schedule, token, onClose }: { schedule: BackupSchedule; token: string; onClose: () => void }) {
  const jobId = schedule.last_job_id
  const query = useQuery({
    queryKey: ['schedule-run-log', schedule.id, jobId],
    queryFn: () => getBackup(token, jobId!),
    enabled: Boolean(jobId),
    refetchInterval: (current) => {
      const status = current.state.data?.status
      return status === 'queued' || status === 'running' ? 2_000 : false
    },
  })
  const job: BackupJob | undefined = query.data
  const logUnavailable = query.error instanceof ApiError && query.error.status === 404
  const noJobMessage = schedule.last_status === 'queued' || schedule.last_status === 'running'
    ? 'The backup is starting. Logs will appear after the worker creates its job.'
    : schedule.last_error
      ? 'The latest run failed before progress logs were available.'
      : schedule.last_status
        ? `The latest run is ${schedule.last_status}, but no job log is available.`
        : 'This schedule has not produced a backup run yet.'

  return (
    <div className="schedule-dialog-backdrop" onClick={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <section className="schedule-dialog" role="dialog" aria-modal="true" aria-labelledby="schedule-log-title">
        <div className="schedule-dialog-header">
          <div><div className="eyebrow">LATEST RUN</div><h2 id="schedule-log-title">Backup logs</h2><p>{schedule.name}</p></div>
          <button type="button" className="icon-button" aria-label="Close backup logs" onClick={onClose}><X size={16} /></button>
        </div>
        {!jobId ? (
          <div className="schedule-log-empty">
            <FileText size={18} />
            <span>{noJobMessage}</span>
          </div>
        ) : query.isLoading ? (
          <div className="schedule-log-loading"><Loader2 size={16} className="spin" /> Loading the latest run…</div>
        ) : logUnavailable ? (
          <Notice tone="info">This run is no longer in the server’s job history. Detailed progress logs are cleared when the backend restarts.</Notice>
        ) : query.isError ? (
          <Notice>{query.error.message}</Notice>
        ) : job ? (
          <>
            <div className="schedule-log-summary"><Status value={job.status} /><span>{job.progress || 'No current progress message.'}</span></div>
            <div className="schedule-log-meta"><span>Started <strong>{formatDate(job.created_at || schedule.last_run_at || undefined)}</strong></span>{job.filename && <span>File <strong>{job.filename}</strong></span>}</div>
            {job.error && <Notice>{job.error}</Notice>}
            {job.progress_log?.length ? (
              <ol className="schedule-log-list" aria-label="Backup progress log">
                {job.progress_log.map((entry, index) => <li key={`${entry.at}-${index}`}><time dateTime={entry.at}>{new Date(entry.at).toLocaleTimeString()}</time><span>{entry.message}</span></li>)}
              </ol>
            ) : <p className="schedule-log-empty-copy">No detailed progress entries were recorded for this run.</p>}
          </>
        ) : null}
        {schedule.last_error && !job && <Notice>{schedule.last_error}</Notice>}
        <div className="schedule-dialog-actions"><button type="button" className="button button-secondary" onClick={onClose}>Close</button></div>
      </section>
    </div>
  )
}

export function SchedulesPage() {
  const { token } = useAuth()
  const queryClient = useQueryClient()
  const [logsScheduleId, setLogsScheduleId] = useState<string | null>(null)
  const [timeScheduleId, setTimeScheduleId] = useState<string | null>(null)
  const [nextRunInput, setNextRunInput] = useState('')
  const query = useQuery({ queryKey: ['schedules'], queryFn: () => getBackupSchedules(token!), refetchInterval: 30_000 })
  const updateMutation = useMutation({
    mutationFn: ({ schedule, enabled }: { schedule: BackupSchedule; enabled: boolean }) => setBackupScheduleEnabled(token!, schedule.id, enabled),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ['schedules'] }) },
  })
  const deleteMutation = useMutation({
    mutationFn: (schedule: BackupSchedule) => deleteBackupSchedule(token!, schedule.id),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ['schedules'] }) },
  })
  const nextRunMutation = useMutation({
    mutationFn: ({ scheduleId, nextRunAt }: { scheduleId: string; nextRunAt: string }) => setBackupScheduleNextRun(token!, scheduleId, nextRunAt),
    onSuccess: async () => {
      setTimeScheduleId(null)
      await queryClient.invalidateQueries({ queryKey: ['schedules'] })
    },
  })
  const schedules = query.data ?? []
  const logsSchedule = schedules.find((schedule) => schedule.id === logsScheduleId) ?? null
  const timeSchedule = schedules.find((schedule) => schedule.id === timeScheduleId) ?? null
  const nextRunDate = new Date(nextRunInput).getTime()
  const nextRunIsValid = Number.isFinite(nextRunDate) && nextRunDate > Date.now()

  function remove(schedule: BackupSchedule) {
    if (window.confirm(`Delete the “${schedule.name}” schedule? Existing backup files will be kept.`)) deleteMutation.mutate(schedule)
  }

  return (
    <div className="page-stack">
      <section className="welcome-row page-title-row">
        <div><div className="eyebrow">AUTOMATION <span className="eyebrow-divider">/</span> SCHEDULES</div><h1>Backup schedules</h1><p>Review run times and how long successful backups are retained.</p></div>
        <Link className="button button-primary" to="/app/new"><Plus size={15} /> New schedule</Link>
      </section>

      <section className="recent-card schedules-card">
        <div className="section-heading"><div><div className="eyebrow">SAVED CONFIGURATIONS</div><h2>Schedules <span className="count-chip">{query.isLoading ? '…' : schedules.length}</span></h2></div><span className="live-label"><CalendarClock size={14} /> Checks every 10 seconds</span></div>
        {query.isError && <Notice>{query.error.message}</Notice>}
        {updateMutation.isError && <Notice>{updateMutation.error.message}</Notice>}
        {deleteMutation.isError && <Notice>{deleteMutation.error.message}</Notice>}
        {query.isLoading ? <div className="loading-rows"><span /><span /><span /></div> : schedules.length === 0 ? (
          <div className="schedules-empty"><span><CalendarClock size={21} /></span><strong>No schedules yet</strong><small>Save a backup selection to run it hourly or daily.</small><Link className="text-link" to="/app/new">Create a schedule <Plus size={13} /></Link></div>
        ) : (
          <div className="schedule-list">
            {schedules.map((schedule) => {
              const busy = (updateMutation.isPending && updateMutation.variables?.schedule.id === schedule.id) || (deleteMutation.isPending && deleteMutation.variables?.id === schedule.id)
              return <article className={`schedule-row${schedule.enabled ? '' : ' schedule-row-disabled'}`} key={schedule.id}>
                <div className="schedule-row-main">
                  <span className={`schedule-icon${schedule.kind === 'database' ? ' schedule-icon-database' : ''}`}>{schedule.kind === 'database' ? <Database size={17} /> : <Server size={17} />}</span>
                  <div className="schedule-title"><strong>{schedule.name}</strong><small>{schedule.kind === 'database' ? 'Database backup' : 'SSH remote files'} · {frequencyLabel(schedule)}</small><small className="schedule-folder">{schedule.storage_type === 'google_drive' ? 'Google Drive' : 'Local storage'} · {schedule.destination_folder}</small><div className="schedule-run-counts" aria-label="Scheduled backup run totals"><span className="schedule-run-count schedule-run-count-success"><strong>{schedule.successful_runs}</strong> successful</span><span className="schedule-run-count schedule-run-count-error"><strong>{schedule.failed_runs}</strong> errors</span></div></div>
                </div>
                <div className="schedule-facts"><span><small>NEXT RUN</small><strong>{schedule.enabled ? formatDate(schedule.next_run_at) : 'Paused'}</strong></span><span><small>RETAIN</small><strong>{schedule.retention_period} {schedule.frequency === 'hourly' ? 'hours' : 'days'}</strong></span><span><small>LAST RESULT</small><strong><Status value={schedule.last_status} /></strong></span></div>
                <div className="schedule-row-actions">
                  <button type="button" className="button button-secondary schedule-action" onClick={() => setLogsScheduleId(schedule.id)} disabled={!schedule.last_job_id && !schedule.last_status} title={schedule.last_job_id ? 'View the latest backup run log' : 'View the latest schedule status'}><FileText size={14} /> View logs</button>
                  <button type="button" className="button button-secondary schedule-action" onClick={() => { setTimeScheduleId(schedule.id); setNextRunInput(toLocalDateTimeInput(schedule.next_run_at)) }} disabled={busy}><CalendarClock size={14} /> Configure time</button>
                  <button type="button" className="button button-secondary schedule-action" onClick={() => updateMutation.mutate({ schedule, enabled: !schedule.enabled })} disabled={busy}>{busy ? <Loader2 size={14} className="spin" /> : schedule.enabled ? <Pause size={14} /> : <Play size={14} />}{schedule.enabled ? 'Pause' : 'Resume'}</button>
                  <button type="button" className="icon-button" aria-label={`Delete ${schedule.name}`} title="Delete schedule" onClick={() => remove(schedule)} disabled={busy}><Trash2 size={15} /></button>
                </div>
                {schedule.last_error && <p className="schedule-last-error">{schedule.last_error}</p>}
              </article>
            })}
          </div>
        )}
      </section>
      <p className="schedules-retention-note">Retention applies to successful scheduled runs only. A failed run never removes the last good backup.</p>
      <p className="schedules-retention-note">Run counts start with runs recorded after this update; older totals were not stored.</p>
      {logsSchedule && token && <ScheduleLogsDialog schedule={logsSchedule} token={token} onClose={() => setLogsScheduleId(null)} />}
      {timeSchedule && <div className="schedule-dialog-backdrop" onClick={(event) => { if (event.target === event.currentTarget) setTimeScheduleId(null) }}>
        <section className="schedule-dialog" role="dialog" aria-modal="true" aria-labelledby="schedule-time-title">
          <div className="schedule-dialog-header">
            <div><div className="eyebrow">NEXT RUN</div><h2 id="schedule-time-title">Configure backup time</h2><p>{timeSchedule.name}</p></div>
            <button type="button" className="icon-button" aria-label="Close time settings" onClick={() => setTimeScheduleId(null)}><X size={16} /></button>
          </div>
          <form onSubmit={(event) => { event.preventDefault(); if (nextRunIsValid) nextRunMutation.mutate({ scheduleId: timeSchedule.id, nextRunAt: new Date(nextRunInput).toISOString() }) }}>
            <div className="form-field schedule-dialog-time-field"><label className="field-label" htmlFor="schedule-next-run">Next backup date and time</label><input id="schedule-next-run" type="datetime-local" required min={toLocalDateTimeInput(new Date(Date.now() + 60_000).toISOString())} value={nextRunInput} onChange={(event) => setNextRunInput(event.target.value)} /><small className="field-help">This changes the next run. The {timeSchedule.frequency} cadence continues after it.</small></div>
            {nextRunMutation.isError && <Notice>{nextRunMutation.error.message}</Notice>}
            <div className="schedule-dialog-actions"><button type="button" className="button button-secondary" onClick={() => setTimeScheduleId(null)} disabled={nextRunMutation.isPending}>Cancel</button><button type="submit" className="button button-primary" disabled={!nextRunIsValid || nextRunMutation.isPending}>{nextRunMutation.isPending ? <><Loader2 size={14} className="spin" /> Saving…</> : 'Save time'}</button></div>
          </form>
        </section>
      </div>}
    </div>
  )
}
