export const DAY_MS = 24 * 60 * 60 * 1000
const MATERIAL_NEWS_DAYS = 7
const WATCH_NEWS_DAYS = 3

// The label on a stock in the Holdings list: a forecast change waiting for an
// answer, or material ("changes the thesis") news from the last week that
// came in after the stock's News tab was last opened, or, more quietly,
// unopened "worth watching" news or an unopened check on a sharp move, from
// the last 3 days.
export function newsFlag(entry, seenAt, now = Date.now()) {
  if (!entry) return null
  if ((entry.suggestions || []).some((s) => s.status === 'pending')) return 'review'
  const seen = seenAt ? Date.parse(seenAt) : 0
  const unread = (impact, days) => (entry.items || []).some((item) => {
    const found = Date.parse(item.found_at)
    return item.impact === impact && found > seen && now - found < days * DAY_MS
  })
  if (unread('thesis', MATERIAL_NEWS_DAYS)) return 'material'
  const unreadMove = (entry.move_checks || []).some((check) => {
    const checked = Date.parse(check.checked_at)
    return checked > seen && now - checked < WATCH_NEWS_DAYS * DAY_MS
  })
  return unread('watch', WATCH_NEWS_DAYS) || unreadMove ? 'watch' : null
}
