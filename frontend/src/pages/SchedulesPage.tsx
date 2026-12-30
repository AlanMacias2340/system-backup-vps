import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CalendarClock, Database, Loader2, Pause, Play, Plus, Server, Trash2 } from 'lucide-react'
import { Link } from 'react-router'
import { useAuth } from '../auth/AuthContext'
import { Notice } from '../components/Notice'
import { deleteBackupSchedule, formatDate, getBackupSchedules, setBackupScheduleEnabled, type BackupSchedule } from '../lib/api'

function frequencyLabel(schedule: BackupSchedule) {
  return schedule.frequency === 'hourly' ? 'Every hour' : 'Every day'
}

function Status({ value }: { value?: string | null }) {
  if (!value) return <span className="schedule-status schedule-status-idle">Not run yet</span>
  const normalized = value.toLowerCase()
  return <span className={`schedule-status schedule-status-${normalized}`}>{value.charAt(0).toUpperCase() + value.slice(1)}</span>
}

export function SchedulesPage() {
  const { token } = useAuth()
  const queryClient = useQueryClient()
  const query = useQuery({ queryKey: ['schedules'], queryFn: () => getBackupSchedules(token!), refetchInterval: 30_000 })
  const updateMutation = useMutation({
    mutationFn: ({ schedule, enabled }: { schedule: BackupSchedule; enabled: boolean }) => setBackupScheduleEnabled(token!, schedule.id, enabled),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ['schedules'] }) },
  })
  const deleteMutation = useMutation({
    mutationFn: (schedule: BackupSchedule) => deleteBackupSchedule(token!, schedule.id),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ['schedules'] }) },
  })
  const schedules = query.data ?? []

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
    </div>
  )
}
