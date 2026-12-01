import { useState } from 'react'
import { answerNewsSuggestion } from '../lib/api'
import { DAY_MS } from '../lib/newsFlag'

// News on held stocks, written by the scheduled Claude task (see
// backend/routers/news.py). Suggested assumption changes wait here for
// Accept or Dismiss; nothing changes the forecast until accepted.

const IMPACT = {
  thesis: { label: 'Changes the thesis', badge: 'bg-red-50 text-red-700 border-red-200' },
  watch: { label: 'Worth watching', badge: 'bg-amber-50 text-amber-800 border-amber-200' },
  noise: { label: 'Noise', badge: 'bg-slate-100 text-slate-600 border-slate-200' },
}
const SCENARIO_LABELS = { bear: 'Bear', base: 'Base', bull: 'Bull' }
const FIELD_LABELS = { rev_growth_rates: 'Revenue growth', net_income_growth_rates: 'Net income growth', durable_growth_view: 'Durable growth' }
const ACTUALS_LABELS = { latest_quarter_revenue: 'Latest quarter revenue', latest_quarter_net_income: 'Latest quarter net income', shares_outstanding: 'Shares outstanding' }
export function NewsLabel({ flag }) {
  if (!flag) return null
  return flag === 'review'
    ? <span title="A suggested forecast change is waiting on the News tab" className="whitespace-nowrap rounded-full bg-blue-600 px-1.5 py-px text-[10px] font-semibold text-white">Review forecast</span>
    : <span title="News that moves the forecast; open the News tab" className="whitespace-nowrap rounded-full bg-red-600 px-1.5 py-px text-[10px] font-semibold text-white">Material news</span>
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

export function NewsPanel({ ticker, entry, lastRunAt, answered }) {
  const [showNoise, setShowNoise] = useState(false)
  if (!entry) return <div className="px-5 py-10 text-center text-sm text-slate-500 sm:px-7">No news for {ticker} yet.{lastRunAt ? ` Last checked ${when(lastRunAt)}.` : ' The scheduled news check has not run yet.'}</div>
  const items = [...(entry.items || [])].reverse()
  const shown = showNoise ? items : items.filter((item) => item.impact !== 'noise')
  const suggestions = [...(entry.suggestions || [])].reverse().filter((s) => s.status !== 'superseded').slice(0, 3)
  return <div className="space-y-4 px-5 py-5 sm:px-7">
    {entry.summary && <section><div className="flex items-baseline justify-between gap-2"><h2 className="text-sm font-bold uppercase tracking-wide text-slate-500">What&apos;s going on</h2><span className="text-[11px] text-slate-500">{when(entry.summary_at)}</span></div><p className="mt-2 whitespace-pre-line text-sm leading-relaxed text-slate-800">{entry.summary}</p></section>}
    {(entry.earnings_reviews || []).slice(-1).map((review) => <section key={review.for_date} className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2"><h3 className="text-sm font-bold text-slate-950">Earnings check-in · {review.for_date}</h3><span className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${review.verdict === 'holds' ? 'border-emerald-200 bg-emerald-50 text-emerald-700' : 'border-blue-200 bg-blue-50 text-blue-700'}`}>{review.verdict === 'holds' ? 'Assumptions hold' : 'Change suggested'}</span></div>
      <p className="mt-2 whitespace-pre-line text-sm text-slate-700">{review.notes}</p>
    </section>)}
    {suggestions.map((suggestion) => <SuggestionCard key={suggestion.id} ticker={ticker} suggestion={suggestion} answered={answered} />)}
    <section>
      <div className="flex items-center justify-between gap-2"><h2 className="text-sm font-bold uppercase tracking-wide text-slate-500">Stories</h2>{items.some((item) => item.impact === 'noise') && <button type="button" onClick={() => setShowNoise((v) => !v)} className="text-xs font-semibold text-blue-700">{showNoise ? 'Hide noise' : `Show noise (${items.filter((item) => item.impact === 'noise').length})`}</button>}</div>
      {!shown.length ? <p className="mt-2 text-sm text-slate-500">Nothing beyond noise lately.</p> : <ul className="mt-2 divide-y divide-slate-200">{shown.map((item) => <li key={item.id || item.url} className="py-3">
        <div className="flex flex-wrap items-center gap-2"><Impact impact={item.impact} /><a href={item.url} target="_blank" rel="noreferrer noopener" className="text-sm font-semibold text-slate-950 hover:underline">{item.headline}</a></div>
        <div className="mt-0.5 text-[11px] text-slate-500">{[item.source, when(item.published_at || item.found_at)].filter(Boolean).join(' · ')}</div>
        {item.summary && <p className="mt-1 text-sm text-slate-700">{item.summary}</p>}
      </li>)}</ul>}
    </section>
    {lastRunAt && <div className="text-[11px] text-slate-500">News last checked {when(lastRunAt)}</div>}
  </div>
}

// Top of Holdings: pending forecast changes and important stories from the last day.
export function NewsDigest({ news, open }) {
  const tickers = news?.tickers || {}
  const rows = Object.entries(tickers).map(([ticker, entry]) => {
    const recent = (entry.items || []).filter((item) => item.impact !== 'noise' && Date.now() - Date.parse(item.found_at) < DAY_MS)
    const pending = (entry.suggestions || []).filter((s) => s.status === 'pending').length
    const top = recent.some((item) => item.impact === 'thesis') ? 'thesis' : recent.length ? 'watch' : null
    return { ticker, recent, pending, top }
  }).filter((row) => row.pending || row.recent.length)
    .sort((a, b) => (b.pending - a.pending) || ((b.top === 'thesis') - (a.top === 'thesis')) || (b.recent.length - a.recent.length))
  if (!news) return null
  return <section aria-label="News" className="mb-3 rounded-2xl border border-slate-200 bg-white px-5 py-3 shadow-sm">
    <div className="flex flex-wrap items-baseline justify-between gap-2"><h2 className="text-sm font-bold text-slate-950">News</h2><span className="text-[11px] text-slate-500">{news.last_run_at ? `Last checked ${when(news.last_run_at)}` : 'The scheduled news check has not run yet'}</span></div>
    {!rows.length ? <p className="mt-1 text-sm text-slate-500">Nothing important in the last day.</p> : <div className="mt-2 flex flex-wrap gap-2">{rows.map((row) => <button key={row.ticker} type="button" onClick={() => open(row.ticker)} className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-1.5 text-left text-xs hover:bg-slate-50">
      <span className="font-bold text-slate-950">{row.ticker}</span>
      {row.top && <Impact impact={row.top} />}
      {row.recent.length > 0 && <span className="text-slate-500">{row.recent.length} {row.recent.length === 1 ? 'story' : 'stories'}</span>}
      {row.pending > 0 && <span className="rounded-full bg-blue-600 px-2 py-0.5 text-[11px] font-semibold text-white">Forecast change to review</span>}
    </button>)}</div>}
  </section>
}
