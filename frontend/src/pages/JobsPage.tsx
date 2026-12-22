import { useQuery } from '@tanstack/react-query'
import { ArrowDownToLine, RefreshCw, ShieldCheck } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { Notice } from '../components/Notice'
import { JobTable } from '../components/JobTable'
import { getBackups } from '../lib/api'

export function JobsPage() {
  const { token } = useAuth()
  const query = useQuery({ queryKey: ['backups'], queryFn: () => getBackups(token!), refetchInterval: 15_000 })
  const jobs = query.data ?? []

  return (
    <div className="page-stack">
      <section className="welcome-row page-title-row">
        <div><div className="eyebrow">ACTIVITY LOG <span className="eyebrow-divider">/</span> ALL JOBS</div><h1>Backup history</h1><p>Every backup run, in one place.</p></div>
        <div className="page-actions"><button className="button button-secondary" onClick={() => void query.refetch()} disabled={query.isFetching}><RefreshCw size={15} className={query.isFetching ? 'spin' : ''} /> Refresh</button><button className="button button-quiet" disabled title="Export is not available yet"><ArrowDownToLine size={15} /> Export</button></div>
      </section>
      <section className="recent-card jobs-full-card">
        <div className="section-heading"><div><div className="eyebrow">ALL ACTIVITY</div><h2>All backup jobs <span className="count-chip">{query.isLoading ? '…' : jobs.length}</span></h2></div><span className="live-label"><span className="online-dot" /> Updates every 15 seconds</span></div>
        {query.isError && <Notice>{query.error.message}</Notice>}
        {query.isLoading ? <div className="loading-rows"><span /><span /><span /><span /></div> : <JobTable jobs={jobs} />}
      </section>
      <div className="footnote-row"><ShieldCheck size={15} /><span>Scheduled backups keep successful files within the configured time window. Older scheduled files are marked expired after retention removes them.</span></div>
    </div>
  )
}
