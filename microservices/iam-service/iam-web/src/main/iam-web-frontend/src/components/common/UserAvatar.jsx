import React, { useState, useEffect } from 'react'
import { cn } from '@/lib/utils'

/**
 * Computes main name letter initials:
 * - "Super Admin" -> "SA"
 * - "Leng Saroth" -> "LS"
 * - "System Administrator" -> "SA"
 * - "superadmin" -> "SA"
 */
export function getMainNameInitials(user, fallbackName) {
  if (!user && !fallbackName) return 'U'

  // 1. If givenName and familyName exist
  const given = user?.givenName || user?.firstName || ''
  const family = user?.familyName || user?.lastName || ''
  if (given && family) {
    return `${given[0]}${family[0]}`.toUpperCase()
  }

  // 2. Look at full display name, name, or fallbackName
  const rawName = [given, user?.middleName, family].filter(Boolean).join(' ') ||
    user?.name ||
    user?.displayName ||
    (typeof fallbackName === 'string' ? fallbackName : '') ||
    user?.username ||
    ''

  const trimmed = rawName.trim()
  if (!trimmed) return 'U'

  const parts = trimmed.split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase()
  }
  if (parts.length === 1) {
    const single = parts[0]
    if (single.toLowerCase() === 'superadmin') return 'SA'
    if (single.length >= 2) return single.slice(0, 2).toUpperCase()
    return single[0].toUpperCase()
  }
  return 'U'
}

/**
 * Checks whether the image source is a valid URL or data URL
 */
export function isValidPictureUrl(url) {
  if (!url || typeof url !== 'string') return false
  const trimmed = url.trim()
  if (!trimmed || trimmed === 'null' || trimmed === 'undefined' || trimmed === 'test' || trimmed === 'test123') return false
  if (trimmed.startsWith('data:image/') || trimmed.startsWith('blob:')) {
    return true
  }
  if (trimmed.startsWith('http://') || trimmed.startsWith('https://') || trimmed.startsWith('/')) {
    return trimmed.length > 5 && !trimmed.endsWith('test123')
  }
  return false
}

/**
 * Universal UserAvatar component:
 * Directly renders the image when valid, and gracefully shows the main name initials on error or when absent.
 * Avoids any broken image icon in browser.
 */
export function UserAvatar({
  user,
  name,
  src,
  className = 'h-14 w-14',
  textClassName = 'font-bold text-lg',
  alt = ''
}) {
  const pictureUrl = (src !== undefined && src !== null && src !== '')
    ? src
    : (user?.pictureUrl || user?.avatar || user?.imageUrl || user?.picture || user?.profileImage || '')
  const initials = getMainNameInitials(user, name)
  const isValid = isValidPictureUrl(pictureUrl)
  const [hasError, setHasError] = useState(false)

  useEffect(() => {
    setHasError(false)
  }, [pictureUrl])

  const showImg = isValid && !hasError

  return (
    <div
      className={cn(
        'relative rounded-full overflow-hidden bg-gradient-to-br from-blue-50 to-indigo-100 dark:from-slate-800 dark:to-slate-900 flex items-center justify-center shrink-0 select-none text-blue-700 dark:text-blue-300 font-bold',
        className
      )}
    >
      {showImg ? (
        <img
          src={pictureUrl}
          alt={alt || initials}
          onError={() => setHasError(true)}
          className="h-full w-full object-cover"
        />
      ) : (
        <span className={cn('font-bold tracking-tight text-blue-700 dark:text-blue-300', textClassName)}>
          {initials}
        </span>
      )}
    </div>
  )
}

export default UserAvatar
