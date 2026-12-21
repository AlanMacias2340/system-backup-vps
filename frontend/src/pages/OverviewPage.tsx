import { useQuery } from '@tanstack/react-query'
import { ArrowRight, ArrowUpRight, Clock3, Database, Files, Plus, ShieldCheck, Sparkles } from 'lucide-react'
import { Link } from 'react-router'
import { useAuth } from '../auth/AuthContext'
import { JobTable } from '../components/JobTable'
import { Notice } from '../components/Notice'
import { getBackups } from '../lib/api'

export function OverviewPage() {
  const { token, username } = useAuth()
  const backupsQuery = useQuery({ queryKey: ['backups'], queryFn: () => getBackups(token!), refetchInterval: 15_000 })
  const jobs = backupsQuery.data ?? []
  const completed = jobs.filter((job) => ['completed', 'success'].includes(job.status.toLowerCase())).length
  const running = jobs.filter((job) => job.status.toLowerCase() === 'running').length
  const today = new Intl.DateTimeFormat(undefined, { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }).format(new Date()).toUpperCase()

  return (
    <div className="page-stack">
      <section className="welcome-row">
        <div><div className="eyebrow">{today} <span className="eyebrow-divider">/</span> SYSTEM OVERVIEW</div><h1>Good to have you here{username ? `, ${username}` : ''}.</h1><p>Your data protection, at a glance.</p></div>
        <Link to="/app/new" className="button button-primary"><Plus size={17} /> Create backup</Link>
      </section>

      <section className="metrics-grid" aria-label="Backup summary">
        <article className="metric-card"><div className="metric-top"><span className="metric-icon metric-icon-teal"><Files size={18} /></span><span className="metric-caption">TOTAL JOBS</span><span className="metric-more">···</span></div><div className="metric-value">{backupsQuery.isLoading ? '—' : jobs.length.toString().padStart(2, '0')}</div><div className="metric-foot"><span className="metric-foot-mark">↗</span> All configured backups</div></article>
        <article className="metric-card"><div className="metric-top"><span className="metric-icon metric-icon-blue"><ShieldCheck size={18} /></span><span className="metric-caption">SUCCESSFUL</span><span className="metric-more">···</span></div><div className="metric-value">{backupsQuery.isLoading ? '—' : completed.toString().padStart(2, '0')}</div><div className="metric-foot"><span className="mini-status-dot" /> Completed successfully</div></article>
        <article className="metric-card"><div className="metric-top"><span className="metric-icon metric-icon-amber"><Clock3 size={18} /></span><span className="metric-caption">IN PROGRESS</span><span className="metric-more">···</span></div><div className="metric-value">{backupsQuery.isLoading ? '—' : running.toString().padStart(2, '0')}</div><div className="metric-foot">Jobs currently running</div></article>
      </section>

      <section className="hero-banner">
        <div className="hero-orb hero-orb-one" /><div className="hero-orb hero-orb-two" />
        <div className="hero-copy"><span className="hero-eyebrow"><Sparkles size={13} /> BACKUP WORKSPACE</span><h2>Protect what<br />you've built.</h2><p>Bring server files and database tables<br />into one reliable backup routine.</p><Link to="/app/new" className="hero-link">Set up a backup <ArrowRight size={15} /></Link></div>
        <div className="hero-illustration" aria-hidden="true"><div className="hero-ring ring-outer" /><div className="hero-ring ring-inner" /><div className="hero-server"><div className="server-face"><span /><span /><span /></div><div className="server-side" /></div><div className="hero-shield"><ShieldCheck size={25} /></div><div className="hero-node node-a"><Database size={13} /></div><div className="hero-node node-b"><Files size={13} /></div></div>
        <span className="hero-coordinate">VL / 001</span>
      </section>

      <section className="recent-card">
        <div className="section-heading"><div><div className="eyebrow">YOUR ACTIVITY</div><h2>Recent backups</h2></div><Link to="/app/jobs" className="text-link">View history <ArrowUpRight size={14} /></Link></div>
        {backupsQuery.isError && <Notice>{backupsQuery.error.message}</Notice>}
        {backupsQuery.isLoading ? <div className="loading-rows"><span /><span /><span /></div> : <JobTable jobs={jobs} compact />}
      </section>

      <section className="quick-cards">
        <Link to="/app/new?type=files" className="quick-card"><span className="quick-icon quick-icon-teal"><Files size={18} /></span><span><strong>Back up a folder</strong><small>Choose files and directories on this server.</small></span><ArrowRight size={17} className="quick-arrow" /></Link>
        <Link to="/app/new?type=database" className="quick-card"><span className="quick-icon quick-icon-blue"><Database size={18} /></span><span><strong>Back up a database</strong><small>Select tables from PostgreSQL, MySQL, or SQL Server.</small></span><ArrowRight size={17} className="quick-arrow" /></Link>
      </section>
    </div>
  )
}
