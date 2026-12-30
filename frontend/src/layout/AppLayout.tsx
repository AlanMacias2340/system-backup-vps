import { NavLink, Outlet, useLocation, useNavigate } from 'react-router'
import { Activity, CalendarClock, Clock3, DatabaseBackup, Files, LayoutDashboard, LogOut, Moon, Plus, ShieldCheck, Sun } from 'lucide-react'
import { useState } from 'react'
import { useAuth } from '../auth/AuthContext'
import { Brand } from '../components/Brand'

const navItems = [
  { to: '/app', label: 'Overview', icon: LayoutDashboard, end: true },
  { to: '/app/jobs', label: 'Backup history', icon: Clock3, end: false },
  { to: '/app/schedules', label: 'Schedules', icon: CalendarClock, end: false },
]

export function AppLayout() {
  const { username, signOut } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [theme, setTheme] = useState<'light' | 'dark'>(() => document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light')
  const pageTitle = location.pathname.includes('/new') ? 'Create backup' : location.pathname.includes('/jobs') ? 'Backup history' : location.pathname.includes('/schedules') ? 'Backup schedules' : location.pathname.includes('/storage') ? 'Storage' : 'Overview'
  const initials = username?.slice(0, 1).toUpperCase() ?? 'A'

  function toggleTheme() {
    const nextTheme = theme === 'dark' ? 'light' : 'dark'
    setTheme(nextTheme)
    document.documentElement.dataset.theme = nextTheme
    try {
      window.localStorage.setItem('vaultline-theme', nextTheme)
    } catch {
      // Keep the current theme for this session when storage is unavailable.
    }
  }

  function handleSignOut() {
    signOut()
    navigate('/login', { replace: true })
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand"><Brand /></div>
        <div className="workspace-label">WORKSPACE</div>
        <div className="workspace-switcher">
          <span className="workspace-icon"><DatabaseBackup size={18} /></span>
          <span className="workspace-copy"><strong>Primary server</strong><small>Self-hosted</small></span>
          <span className="workspace-status"><span aria-hidden="true" />Connected</span>
        </div>
        <nav className="side-nav" aria-label="Main navigation">
          <NavLink to="/app/new" end aria-label="New backup" title="New backup" className={({ isActive }) => `nav-link nav-link-create${isActive ? ' nav-link-active' : ''}`}>
            <Plus size={18} strokeWidth={2} />
            <span>New backup</span>
          </NavLink>
          <div className="nav-section-label">YOUR WORKSPACE</div>
          {navItems.map(({ to, label, icon: Icon, end }) => (
            <NavLink key={to} to={to} end={end} aria-label={label} title={label} className={({ isActive }) => `nav-link${isActive ? ' nav-link-active' : ''}`}>
              <Icon size={18} strokeWidth={1.8} />
              <span>{label}</span>
            </NavLink>
          ))}
          <div className="nav-section-label nav-section-spaced">SYSTEM</div>
          <NavLink to="/app/storage" aria-label="Storage" title="Storage" className={({ isActive }) => `nav-link${isActive ? ' nav-link-active' : ''}`}>
            <Files size={18} strokeWidth={1.8} /><span>Storage</span>
          </NavLink>
          <div className="nav-link nav-link-muted" aria-label="System activity coming soon" title="System activity coming soon">
            <Activity size={18} strokeWidth={1.8} /><span>Activity</span><span className="soon-tag">SOON</span>
          </div>
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-security"><ShieldCheck size={16} /><span>Server controls backup access</span></div>
          <button className="profile-button" onClick={handleSignOut}>
            <span className="avatar">{initials}</span>
            <span className="profile-copy"><strong>{username ?? 'Administrator'}</strong><small>Administrator</small></span>
            <LogOut size={16} className="logout-icon" />
          </button>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb"><span>Vaultline</span><span className="crumb-separator">/</span><strong>{pageTitle}</strong></div>
          <div className="topbar-right"><span className="api-indicator"><span className="online-dot" />Session active</span><span className="topbar-divider" /><button className="theme-toggle" type="button" onClick={toggleTheme} aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`} aria-pressed={theme === 'dark'} title={`Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`}>{theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}</button><span className="topbar-avatar">{initials}</span></div>
        </header>
        <div className="page-content"><Outlet /></div>
        <footer className="app-footer"><span><ShieldCheck size={13} /> Sign-in required for API access</span><span>Vaultline Backup <span className="footer-version">v0.1</span></span></footer>
      </main>
    </div>
  )
}
