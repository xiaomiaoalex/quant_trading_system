interface FactCardProps {
  label: string
  value: string | null | undefined
  detail?: string | null
  unknownText?: string
}

export function FactCard({
  label,
  value,
  detail,
  unknownText = '未知',
}: FactCardProps) {
  const present = value !== null && value !== undefined && value !== ''
  return (
    <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
      <div className="text-xs text-gray-400">{label}</div>
      <div className={`mt-2 break-words font-mono text-sm ${present ? 'text-white' : 'text-amber-300'}`}>
        {present ? value : unknownText}
      </div>
      {detail && <div className="mt-1 text-xs text-gray-400">{detail}</div>}
    </div>
  )
}
