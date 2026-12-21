import { AlertCircle, CheckCircle2 } from 'lucide-react'

export function Notice({ children, tone = 'error' }: { children: string; tone?: 'error' | 'success' | 'info' }) {
  const Icon = tone === 'success' ? CheckCircle2 : AlertCircle
  return (
    <div className={`notice notice-${tone}`} role={tone === 'error' ? 'alert' : 'status'}>
      <Icon size={17} aria-hidden="true" />
      <span>{children}</span>
    </div>
  )
}
