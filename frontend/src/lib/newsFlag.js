export const DAY_MS = 24 * 60 * 60 * 1000
const MATERIAL_NEWS_DAYS = 7

// The label on a stock in the Holdings list: a forecast change waiting for an
// answer, or material ("changes the thesis") news from the last week that
// came in after the stock's News tab was last opened.
export function newsFlag(entry, seenAt, now = Date.now()) {
  if (!entry) return null
  if ((entry.suggestions || []).some((s) => s.status === 'pending')) return 'review'
  const seen = seenAt ? Date.parse(seenAt) : 0
  const fresh = (entry.items || []).some((item) => {
    const found = Date.parse(item.found_at)
    return item.impact === 'thesis' && found > seen && now - found < MATERIAL_NEWS_DAYS * DAY_MS
  })
  return fresh ? 'material' : null
}

