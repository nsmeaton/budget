import { useState, useEffect } from 'react'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import api from '@/api/client'
import type { Account } from '@/types'

/**
 * Account filter built from the actual account records (Co-op, Monzo, ...)
 * — never hard-coded bank names. Value is 'all' or an account id string.
 */
export default function AccountFilter({
  value,
  onChange,
  className = 'w-[200px]',
}: {
  value: string
  onChange: (value: string) => void
  className?: string
}) {
  const [accounts, setAccounts] = useState<Account[]>([])

  useEffect(() => {
    api.get('/accounts').then(r => setAccounts(r.data)).catch(console.error)
  }, [])

  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={className} aria-label="Filter by account">
        <SelectValue placeholder="All Accounts" />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All Accounts</SelectItem>
        {accounts.map(a => (
          <SelectItem key={a.id} value={a.id.toString()}>
            {a.bank_name} — {a.account_name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function accountParams(value: string): { account_id?: number } {
  return value === 'all' ? {} : { account_id: parseInt(value, 10) }
}
