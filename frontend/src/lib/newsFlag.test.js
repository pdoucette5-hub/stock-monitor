import test from 'node:test'
import assert from 'node:assert/strict'
import { newsFlag } from './newsFlag.js'

const now = Date.parse('2026-12-01T18:00:00Z')
const item = (impact, foundAt) => ({ impact, found_at: foundAt, url: foundAt })

test('a pending forecast change asks for a review', () => {
  assert.equal(newsFlag({ items: [], suggestions: [{ status: 'pending' }] }, null, now), 'review')
  assert.equal(newsFlag({ items: [], suggestions: [{ status: 'accepted' }] }, null, now), null)
})

test('material news shows until the News tab is opened', () => {
  const entry = { items: [item('thesis', '2026-12-01T16:00:00Z')], suggestions: [] }
  assert.equal(newsFlag(entry, null, now), 'material')
  assert.equal(newsFlag(entry, '2026-12-01T17:00:00Z', now), null)
  assert.equal(newsFlag(entry, '2026-12-01T15:00:00Z', now), 'material')
})

test('worth-watching news gets a quieter label for 3 days', () => {
  assert.equal(newsFlag({ items: [item('watch', '2026-12-01T16:00:00Z')] }, null, now), 'watch')
  assert.equal(newsFlag({ items: [item('watch', '2026-12-01T16:00:00Z')] }, '2026-12-01T17:00:00Z', now), null)
  assert.equal(newsFlag({ items: [item('watch', '2026-11-27T16:00:00Z')] }, null, now), null)
  assert.equal(newsFlag({ items: [item('noise', '2026-12-01T16:00:00Z')] }, null, now), null)
  assert.equal(newsFlag({ items: [item('watch', '2026-12-01T16:00:00Z'), item('thesis', '2026-12-01T15:00:00Z')] }, null, now), 'material')
})

test('only thesis news from the last week counts as material', () => {
  assert.equal(newsFlag({ items: [item('thesis', '2026-11-20T16:00:00Z')] }, null, now), null)
  assert.equal(newsFlag(undefined, null, now), null)
})

test('an unopened check on a sharp move gets the quieter label', () => {
  const entry = { items: [], move_checks: [{ checked_at: '2026-12-01T16:00:00Z', move_pct: -7.1 }] }
  assert.equal(newsFlag(entry, null, now), 'watch')
  assert.equal(newsFlag(entry, '2026-12-01T17:00:00Z', now), null)
  assert.equal(newsFlag({ items: [], move_checks: [{ checked_at: '2026-11-27T16:00:00Z' }] }, null, now), null)
})
