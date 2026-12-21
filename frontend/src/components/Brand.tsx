import { DatabaseBackup } from 'lucide-react'

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`brand${compact ? ' brand-compact' : ''}`}>
      <span className="brand-mark"><DatabaseBackup size={20} strokeWidth={1.8} /></span>
      <span className="brand-word">vaultline<span>backup</span></span>
    </div>
  )
}
