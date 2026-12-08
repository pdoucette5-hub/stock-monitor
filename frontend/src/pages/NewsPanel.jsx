import { useState } from 'react'
import { answerNewsSuggestion } from '../lib/api'
import { DAY_MS } from '../lib/newsFlag'

// News on held stocks, written by the scheduled Claude task (see
// backend/routers/news.py). Suggested assumption changes wait here for
// Accept or Dismiss; nothing changes the forecast until accepted.

const IMPACT = {
  thesis: { label: 'Changes the thesis', badge: 'bg-red-50 text-red-700 border-red-200' },
  watch: { label: 'Watch', badge: 'bg-amber-50 text-amber-800 border-amber-200' },
  noise: { label: 'Noise', badge: 'bg-slate-100 text-slate-600 border-slate-200' },
}
const SCENARIO_LABELS = { bear: 'Bear', base: 'Base', bull: 'Bull' }
const FIELD_LABELS = { rev_growth_rates: 'Revenue growth', net_income_growth_rates: 'Net income growth', durable_growth_view: 'Durable growth' }
const ACTUALS_LABELS = { latest_quarter_revenue: 'Latest quarter revenue', latest_quarter_net_income: 'Latest quarter net income', shares_outstanding: 'Shares outstanding' }
// Short enough to sit on the ticker line without making the row taller;
// the tooltip says what each means.
const LABELS = {
  review: ['Review', 'A suggested forecast change is waiting on the News tab', 'bg-blue-600 text-white'],
  material: ['News', 'Material news: it moves the forecast. Open the News tab', 'bg-red-600 text-white'],
  watch: ['News', 'New stories worth watching, or a check on a sharp move. Open the News tab', 'border border-amber-200 bg-amber-50 text-amber-800'],
}

export function NewsLabel({ flag }) {
  const label = LABELS[flag]
  if (!label) return null
  return <span title={label[1]} className={`shrink-0 self-center whitespace-nowrap rounded-full px-1 text-[10px] font-semibold leading-4 ${label[2]}`}>{label[0]}</span>
}

function when(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

function rates(value) {
  if (Array.isArray(value)) return value.map((v) => `${Number(v).toFixed(1)}%`).join(' / ')
  if (value === null || value === undefined) return '—'
  return `${Number(value).toFixed(1)}%`
}

function big(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const n = Number(value); const abs = Math.abs(n)
  if (abs >= 1e9) return `${(n / 1e9).toFixed(2)}B`
  if (abs >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  return n.toLocaleString()
}

function money(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString(undefined, { style: 'currency', currency: 'USD', maximumFractionDigits: 2 })
}

function yearly(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return `${(Number(value) * 100).toFixed(1)}%/yr`
}

// Each scenario's 3-year target and yearly return before and after the
// change, from the app's own forecast math at the time of the suggestion.
function TargetImpact({ impact }) {
  if (!impact?.scenarios) return null
  return <div className="mt-3 grid gap-2 sm:grid-cols-3">{['bear', 'base', 'bull'].map((scenario) => {
    const s = impact.scenarios[scenario] || {}
    const pct = s.target_change_pct
    const moved = pct !== null && pct !== undefined && Math.abs(pct) >= 0.05
    return <div key={scenario} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs">
      <div className="font-semibold text-slate-500">{SCENARIO_LABELS[scenario]} 3-year target</div>
      {moved ? <>
        <div className="mt-0.5 font-bold text-slate-950">{money(s.price_y3_before)} → {money(s.price_y3_after)} <span className={pct >= 0 ? 'text-emerald-600' : 'text-red-600'}>{pct >= 0 ? '+' : ''}{pct.toFixed(1)}%</span></div>
        <div className="text-slate-500">{yearly(s.cagr_y3_before)} → {yearly(s.cagr_y3_after)}</div>
      </> : <div className="mt-0.5 text-slate-500">{money(s.price_y3_before)} · unchanged</div>}
    </div>
  })}</div>
}

// The latest check on a sharp move in the last 3 days: why the stock moved.
function MoveCheck({ checks }) {
  const [openedAt] = useState(() => Date.now())
  const check = (checks || []).at(-1)
  if (!check || openedAt - Date.parse(check.checked_at) > 3 * 24 * 60 * 60 * 1000) return null
  const up = check.move_pct >= 0
  return <section className="rounded-xl border border-slate-200 bg-white p-4">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-sm font-bold text-slate-950">Why it moved · <span className={up ? 'text-emerald-600' : 'text-red-600'}>{up ? 'up' : 'down'} {Math.abs(check.move_pct).toFixed(1)}%{SESSION_NAMES[check.session] ? ` ${SESSION_NAMES[check.session]}` : ''}</span>{check.market_move_pct != null && <span className="font-medium text-slate-500"> · Nasdaq {check.market_move_pct >= 0 ? '+' : ''}{Number(check.market_move_pct).toFixed(1)}%</span>}</h3>
      <span className="text-[11px] text-slate-500">{when(check.checked_at)}{check.cause_found ? '' : ' · no clear cause'}</span>
    </div>
    <p className="mt-2 whitespace-pre-line text-sm text-slate-700">{check.explanation}</p>
  </section>
}

function Impact({ impact }) {
  const style = IMPACT[impact] || IMPACT.noise
  return <span className={`whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-semibold ${style.badge}`}>{style.label}</span>
}

function SuggestionCard({ ticker, suggestion, answered }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const answer = async (action) => {
    setBusy(true); setError(null)
    try { await answerNewsSuggestion(ticker, suggestion.id, action); await answered(action) }
    catch (err) { setError(err.message) }
    finally { setBusy(false) }
  }
  const pending = suggestion.status === 'pending'
  return <section className={`rounded-xl border p-4 ${pending ? 'border-blue-200 bg-blue-50' : 'border-slate-200 bg-white'}`}>
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-sm font-bold text-slate-950">Suggested forecast change</h3>
      <span className="text-[11px] text-slate-500">{when(suggestion.created_at)}{pending ? '' : ` · ${suggestion.status}`}</span>
    </div>
    <p className="mt-2 whitespace-pre-line text-sm text-slate-700">{suggestion.reason}</p>
    <table className="mt-3 w-full text-left text-xs">
      <thead><tr className="text-slate-500"><th className="py-1 pr-3 font-semibold">Scenario</th><th className="py-1 pr-3 font-semibold">Input</th><th className="py-1 pr-3 font-semibold">Now</th><th className="py-1 font-semibold">Suggested</th></tr></thead>
      <tbody>{Object.entries(suggestion.changes || {}).flatMap(([scenario, fields]) => Object.entries(fields).map(([field, value]) => <tr key={`${scenario}-${field}`} className="border-t border-slate-200">
        <td className="py-1.5 pr-3 font-semibold text-slate-700">{SCENARIO_LABELS[scenario] || scenario}</td>
        <td className="py-1.5 pr-3 text-slate-600">{FIELD_LABELS[field] || field}</td>
        <td className="py-1.5 pr-3 text-slate-500">{rates(suggestion.before?.[scenario]?.[field])}</td>
        <td className="py-1.5 font-semibold text-slate-950">{rates(value)}</td>
      </tr>)).concat(Object.entries(suggestion.actuals || {}).map(([field, value]) => <tr key={field} className="border-t border-slate-200">
        <td className="py-1.5 pr-3 font-semibold text-slate-700">All</td>
        <td className="py-1.5 pr-3 text-slate-600">{ACTUALS_LABELS[field] || field}</td>
        <td className="py-1.5 pr-3 text-slate-500">{big(suggestion.before?.actuals?.[field])}</td>
        <td className="py-1.5 font-semibold text-slate-950">{big(value)}</td>
      </tr>))}</tbody>
    </table>
    <TargetImpact impact={suggestion.impact} />
    {suggestion.sources?.length > 0 && <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px]">{suggestion.sources.map((url, i) => <a key={url} href={url} target="_blank" rel="noreferrer noopener" className="text-blue-700 underline">Source {i + 1}</a>)}</div>}
    {error && <div className="mt-2 text-xs text-red-700">{error}</div>}
    {pending && <div className="mt-3 flex gap-2">
      <button type="button" disabled={busy} onClick={() => answer('accept')} className="rounded-lg bg-slate-950 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-60">Accept</button>
      <button type="button" disabled={busy} onClick={() => answer('dismiss')} className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 disabled:opacity-60">Dismiss</button>
    </div>}
  </section>
}

const RECENT_DAYS = 14
const SESSION_NAMES = { after_hours: 'after hours', overnight: 'overnight', pre_market: 'pre-market' }

function StoryList({ items }) {
  return <ul className="mt-2 divide-y divide-slate-200">{items.map((item) => <li key={item.id || item.url} className="py-3">
    <div className="flex flex-wrap items-center gap-2"><Impact impact={item.impact} /><a href={item.url} target="_blank" rel="noreferrer noopener" className="text-sm font-semibold text-slate-950 hover:underline">{item.headline}</a></div>
    <div className="mt-0.5 text-[11px] text-slate-500">{[item.source, when(item.published_at || item.found_at)].filter(Boolean).join(' · ')}</div>
    {item.summary && <p className="mt-1 text-sm text-slate-700">{item.summary}</p>}
  </li>)}</ul>
}

// Shown: the summary, key facts, open material stories and the last two
// weeks of stories. Older stories, archived ones and past quarters' recaps sit
// behind "Older". The server archives stories as they age (see tidy() in
// backend/routers/news.py).
export function NewsPanel({ ticker, entry, lastRunAt, answered }) {
  const [showOlder, setShowOlder] = useState(false)
  const [openedAt] = useState(() => Date.now())
  if (!entry) return <div className="px-5 py-10 text-center text-sm text-slate-500 sm:px-7">No news for {ticker} yet.{lastRunAt ? ` Last checked ${when(lastRunAt)}.` : ' The scheduled news check has not run yet.'}</div>
  const stories = [...(entry.items || [])].filter((item) => item.impact !== 'noise').reverse()
  const recent = stories.filter((item) => item.impact === 'thesis' || openedAt - Date.parse(item.found_at) < RECENT_DAYS * DAY_MS)
  const olderShown = stories.filter((item) => !recent.includes(item))
  const archived = [...(entry.archive || [])].reverse()
  const recaps = [...(entry.quarter_recaps || [])].reverse()
  const olderCount = olderShown.length + archived.length + recaps.length
  const suggestions = [...(entry.suggestions || [])].reverse().filter((s) => s.status !== 'superseded').slice(0, 3)
  return <div className="space-y-4 px-5 py-5 sm:px-7">
    {entry.summary && <section><div className="flex items-baseline justify-between gap-2"><h2 className="text-sm font-bold uppercase tracking-wide text-slate-500">Where it stands</h2><span className="text-[11px] text-slate-500">{when(entry.summary_at)}</span></div><p className="mt-2 whitespace-pre-line text-sm leading-relaxed text-slate-800">{entry.summary}</p></section>}
    {entry.key_facts?.length > 0 && <section><h2 className="text-sm font-bold uppercase tracking-wide text-slate-500">Key facts</h2><ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-800">{entry.key_facts.map((fact) => <li key={fact}>{fact}</li>)}</ul></section>}
    <MoveCheck checks={entry.move_checks} />
    {(entry.earnings_reviews || []).slice(-1).map((review) => <section key={review.for_date} className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2"><h3 className="text-sm font-bold text-slate-950">Earnings check-in · {review.for_date}</h3><span className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${review.verdict === 'holds' ? 'border-emerald-200 bg-emerald-50 text-emerald-700' : 'border-blue-200 bg-blue-50 text-blue-700'}`}>{review.verdict === 'holds' ? 'Assumptions hold' : 'Change suggested'}</span></div>
      <p className="mt-2 whitespace-pre-line text-sm text-slate-700">{review.notes}</p>
    </section>)}
    {suggestions.map((suggestion) => <SuggestionCard key={suggestion.id} ticker={ticker} suggestion={suggestion} answered={answered} />)}
    <section>
      <h2 className="text-sm font-bold uppercase tracking-wide text-slate-500">Recent stories</h2>
      {recent.length ? <StoryList items={recent} /> : <p className="mt-2 text-sm text-slate-500">Nothing new in the last two weeks.</p>}
    </section>
    {olderCount > 0 && <section>
      <button type="button" onClick={() => setShowOlder((v) => !v)} className="text-xs font-semibold text-blue-700">{showOlder ? 'Hide older' : `Older (${olderCount})`}</button>
      {showOlder && <div className="mt-2 space-y-4">
        {recaps.length > 0 && <div><h3 className="text-xs font-bold uppercase tracking-wide text-slate-500">Past quarters</h3><div className="mt-2 space-y-3">{recaps.map((recap) => <div key={recap.for_date}><div className="text-sm font-semibold text-slate-950">{recap.quarter}</div><p className="mt-0.5 whitespace-pre-line text-sm text-slate-700">{recap.text}</p></div>)}</div></div>}
        {olderShown.length + archived.length > 0 && <div><h3 className="text-xs font-bold uppercase tracking-wide text-slate-500">Older stories</h3><StoryList items={[...olderShown, ...archived]} /></div>}
      </div>}
    </section>}
    {lastRunAt && <div className="text-[11px] text-slate-500">News last checked {when(lastRunAt)}</div>}
  </div>
}
