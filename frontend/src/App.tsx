import { Navigate, Route, Routes } from 'react-router'
import { useAuth } from './auth/AuthContext'
import { AppLayout } from './layout/AppLayout'
import { LoginPage } from './pages/LoginPage'
import { NewBackupPage } from './pages/NewBackupPage'
import { OverviewPage } from './pages/OverviewPage'
import { JobsPage } from './pages/JobsPage'
import { SchedulesPage } from './pages/SchedulesPage'
import { StoragePage } from './pages/StoragePage'

function ProtectedLayout() {
  const { token } = useAuth()
  return token ? <AppLayout /> : <Navigate to="/login" replace />
}

export default function App() {
  const { token } = useAuth()
  return (
    <Routes>
      <Route path="/" element={<Navigate to={token ? '/app' : '/login'} replace />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/app" element={<ProtectedLayout />}>
        <Route index element={<OverviewPage />} />
        <Route path="new" element={<NewBackupPage />} />
        <Route path="jobs" element={<JobsPage />} />
        <Route path="schedules" element={<SchedulesPage />} />
        <Route path="storage" element={<StoragePage />} />
      </Route>
      <Route path="*" element={<Navigate to={token ? '/app' : '/login'} replace />} />
    </Routes>
  )
}
