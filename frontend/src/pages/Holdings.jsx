/* eslint-disable react-hooks/set-state-in-effect */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import StockDetail from './StockDetail'
import { NewsLabel, NewsPanel } from './NewsPanel'
import { newsFlag } from '../lib/newsFlag'
import { clearPortfolioViewCache, usePortfolioView } from '../hooks/usePortfolioView'
import {
  addPortfolioTicker, archiveTicker, fetchEpsHistory, fetchNews, fetchForecastHistory, fetchPriceComparison, fetchStockScenario, fetchTransactionsWindow,
  refreshEarningsCalendar, removeTicker, savePortfolioControls, savePortfolioShares,
  saveStockScenario, syncSheetTickers, refreshIntradayPrices, fetchExtendedPrices,
} from '../lib/api'
import { apiToForm, formToApi } from '../lib/scenarioForm'
import { cashActivity, combinedPeriodGain, depositMatchedGain, gain, gainForRow, historyStartDate, isExtended, isRegularTime, latestSessionDate, marketSession, PERFORMANCE_MODES_FOR_FILTER, periodGainFromHoldings, localDate, SESSION_LABELS, summarizeHoldings, withPreviousClose } from '../lib/holdingsGain'
import { useAuth } from '../auth/AuthContext'
import { formatMoney, formatSignedDollars } from '../lib/format'
import { withEarnings } from '../lib/earningsOverlay'

const FILTERS = [
  ['active', 'Managed + tracked'], ['managed', 'Managed'], ['track', 'Track only'],
  ['excluded', 'Excluded'], ['all', 'All'], ['hidden', 'Hidden'],
]
const RANGES = [['1d', 'Today'], ['7d', '7D'], ['1m', '1M'], ['3m', '3M'], ['6m', '6M'], ['ytd', 'YTD'], ['1y', '1Y'], ['3y', '3Y'], ['5y', '5Y']]
const DETAIL_TABS = [['overview', 'Overview'], ['news', 'News'], ['forecast', 'Forecast'], ['financials', 'Financials'], ['activity', 'Activity']]
const NEWS_SEEN_KEY = 'stock-monitor:news-seen'
// Only full-access users see these tabs.
const FULL_ONLY_TABS = new Set(['news', 'activity'])
const SCENARIOS = [
  { id: 'bull', label: 'Bull', bar: 'bg-emerald-500', head: 'bg-emerald-50 text-emerald-800', line: '#10b981' },
  { id: 'base', label: 'Base', bar: 'bg-blue-500', head: 'bg-blue-50 text-blue-800', line: '#3b82f6' },
  { id: 'bear', label: 'Bear', bar: 'bg-amber-500', head: 'bg-amber-50 text-amber-800', line: '#f59e0b' },
]
const inputClass = 'w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20'

function sharesFor(row, filter) {
  if (filter === 'managed') return Number(row.managed_shares || 0)
  if (filter === 'track') return Number(row.track_shares || 0)
  if (filter === 'excluded') return Number(row.excluded_shares || 0)
  if (filter === 'active') return Number(row.managed_shares || 0) + Number(row.track_shares || 0)
  return Number(row.shares || 0)
}
// Average cost for the accounts in the filter, from each account's own
// ledger (row.cost_by_mode). "All" and "Hidden" keep the all-accounts figure.
const FILTER_MODES = { managed: ['managed'], track: ['track'], excluded: ['excluded'], active: ['managed', 'track'] }
function averageCostFor(row, filter) {
  const modes = FILTER_MODES[filter]
  if (!modes || !row?.cost_by_mode) return row?.average_cost_per_share ?? null
  const cost = modes.reduce((sum, mode) => sum + Number(row.cost_by_mode[mode]?.cost || 0), 0)
  const shares = modes.reduce((sum, mode) => sum + Number(row.cost_by_mode[mode]?.shares || 0), 0)
  return shares > 0 ? cost / shares : null
}
function date(value) {
  if (!value) return '—'
  const parsed = new Date(`${value}T00:00:00`)
  return Number.isNaN(parsed.getTime()) ? '—' : parsed.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}
function pointDate(point) {
  if (point?.timestamp != null) {
    const parsed = new Date(Number(point.timestamp) * 1000)
    if (!Number.isNaN(parsed.getTime())) return parsed
  }
  const parsed = new Date(`${point?.date}T00:00:00`)
  return parsed
}
function number(value, digits = 2) {
  return value == null || Number.isNaN(Number(value)) ? '—' : Number(value).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })
}
function percent(value, digits = 1) {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return `${Number(value) > 0 ? '+' : ''}${Number(value).toFixed(digits)}%`
}
const LIVE_REFRESH_MS = 5 * 60 * 1000
const LIVE_MIN_GAP_MS = 60 * 1000
// The S&P 500 (through SPY), shown under the portfolio gain for the same period.
const BENCHMARK = 'SPY'
// Index funds charted at the bottom of the page.
const INDEXES = [['SPY', 'S&P 500', 'SPY'], ['ONEQ', 'Nasdaq Composite', 'ONEQ']]
const INDEX_TICKERS = INDEXES.map(([symbol]) => symbol)
const YEAR_SECONDS = 365.25 * 24 * 3600
// Regular US trading hours, 9:30 to 4:00 New York time on weekdays (with a
// few minutes after the close to pick up the closing price).
// The latest after-hours, overnight or pre-market trade, next to the regular price.
function ExtendedPrice({ quote }) {
  if (!quote) return null
  const traded = new Date(quote.traded_at)
  const time = traded.toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' })
  const up = quote.change_pct >= 0
  const title = quote.spread_pct == null
    ? `${quote.label}: the last trade (no bid and ask), against the last official close of ${formatMoney(quote.close)}.`
    : `${quote.label}: the last trade ${formatMoney(quote.last_trade)}, kept within the bid ${formatMoney(quote.bid)} and ask ${formatMoney(quote.ask)} (${Number(quote.spread_pct).toFixed(2)}% apart), against the last official close of ${formatMoney(quote.close)}.`
  return <span title={title} className="whitespace-nowrap rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700">{quote.label} {formatMoney(quote.price)} <span className={up ? 'text-emerald-600' : 'text-red-600'}>{up ? '+' : ''}{Number(quote.change_pct).toFixed(2)}%</span> <span className="font-normal text-slate-500">· {time}</span></span>
}

function usMarketOpen(now = new Date()) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(now).map((part) => [part.type, part.value]))
  if (parts.weekday === 'Sat' || parts.weekday === 'Sun') return false
  const minutes = Number(parts.hour) * 60 + Number(parts.minute)
  return minutes >= 9 * 60 + 30 && minutes <= 16 * 60 + 5
}
// Each sampling round prices every stock within a minute or so, one stock at
// a time, so the summary gets a point per stock per round. Keep only the last
// point of each round (the value once every stock has its new price);
// otherwise the chart climbs in near-vertical steps with flat lines between.
function oneRoundPerPoint(points) {
  const kept = []
  let roundStart = null
  for (const point of points) {
    const time = Number(point?.timestamp)
    const last = kept.at(-1)
    if (Number.isFinite(time) && time > 0 && roundStart != null && !point.label && !last?.label && time - roundStart < 120) {
      kept[kept.length - 1] = point
      continue
    }
    kept.push(point)
    roundStart = Number.isFinite(time) && time > 0 ? time : null
  }
  return kept
}
// Short money labels with just enough decimals that no two are the same
// ($1M, $1M -> $1.00M, $1.01M).
function compactLabels(values) {
  for (let digits = 1; digits <= 3; digits += 1) {
    const labels = values.map((value) => compactMoney(value, digits))
    if (new Set(labels).size === labels.length) return labels
  }
  return values.map((value) => formatMoney(value))
}
// Ticks on round clock times between two timestamps (seconds): every 5,
// 10, 15 or 30 minutes or every few hours, whichever gives at most six.
function roundTimeTicks(first, last) {
  const step = [5, 10, 15, 30, 60, 120, 180, 240].map((minutes) => minutes * 60).find((seconds) => (last - first) / seconds <= 6) || 360 * 60
  const ticks = []
  for (let time = Math.ceil(first / step) * step; time <= last; time += step) {
    ticks.push({ time, label: new Date(time * 1000).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }), key: `time-${time}` })
  }
  return ticks
}
// A forecast line's end label: the scenario and its end value, plus the
// implied annual rate for lines that are not a single CAGR (the portfolio).
function projectionLabel(projection, compact) {
  const end = projection.points.at(-1)
  const money = compact ? compactMoney(end.value, 2) : formatMoney(end.value)
  const years = (end.time - projection.start) / YEAR_SECONDS
  const start = projection.points[0].time === projection.start ? projection.points[0].value : null
  const rate = projection.showRate && start > 0 && years > 0 ? (end.value / start) ** (1 / years) - 1 : null
  return `${projection.label} ${money}${rate == null ? '' : ` · ${rate >= 0 ? '+' : ''}${(rate * 100).toFixed(0)}%/yr`}`
}

function compactMoney(value, digits = 1) {
  return Number(value).toLocaleString(undefined, { style: 'currency', currency: 'USD', notation: 'compact', minimumFractionDigits: digits > 1 ? digits : 0, maximumFractionDigits: digits })
}
function Sparkline({ points, positive }) {
  const values = (points || []).map((point) => Number(point?.close)).filter(Number.isFinite)
  if (values.length < 2) return <div className="h-9 rounded bg-slate-100/50" />
  const [width, height] = [100, 34]
  const min = Math.min(...values); const span = Math.max(...values) - min || 1
  const path = values.map((value, index) => `${index ? 'L' : 'M'} ${(index / (values.length - 1)) * width} ${height - 2 - ((value - min) / span) * (height - 4)}`).join(' ')
  return <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" className="h-9 w-full" aria-hidden="true"><path d={path} fill="none" stroke={positive ? '#10b981' : '#ef4444'} strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
}

// "Q ended Sep 30, 2026" for a quarter's period end date.
function quarterLabel(periodEnd) {
  const parsed = new Date(`${periodEnd}T00:00:00`)
  return Number.isNaN(parsed.getTime()) ? '' : `Q ended ${parsed.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}`
}

function Chart({ points, positive, signed = false, compact = false, fill = false, heightClass = 'h-72', label = 'Interactive price history chart', empty = 'No price history for this window.', projections = null, projectUntil = null, logScale = false, showEarnings = false, showPe = false }) {
  const [hoveredIndex, setHoveredIndex] = useState(null)
  // fill: draw at the container's actual size, so the chart uses all the
  // space it is given instead of keeping a fixed shape.
  const boxRef = useRef(null)
  const [box, setBox] = useState(null)
  const valid = (points || []).filter((point) => Number.isFinite(Number(point?.close)))
  const hasData = valid.length >= 2
  useEffect(() => {
    const element = boxRef.current
    if (!fill || !element) return undefined
    const observer = new ResizeObserver(([entry]) => setBox({ width: entry.contentRect.width, height: entry.contentRect.height }))
    observer.observe(element)
    return () => observer.disconnect()
  }, [fill, hasData])
  if (!hasData) return <div className={`flex ${heightClass} items-center justify-center text-sm text-slate-500`}>{empty}</div>
  if (fill && !box?.width) return <div ref={boxRef} className={`${heightClass} w-full`} />
  const earningsValues = showEarnings ? valid.map((point) => Number(point?.earnings) > 0 ? Number(point.earnings) : null) : []
  const peValues = showPe ? valid.map((point) => Number(point?.pe) > 0 ? Number(point.pe) : null) : []
  const hasEarnings = earningsValues.some((value) => value != null)
  const hasPe = peValues.some((value) => value != null)
  // P/E shares the price axis, scaled so the first day's P/E sits on the
  // first day's price: all three lines start together, and the P/E line
  // ending above or below that start shows the multiple rising or falling.
  const peAnchor = valid.findIndex((point, i) => peValues[i] != null && Number(point.close) > 0)
  const peScale = hasPe && peAnchor >= 0 ? Number(valid[peAnchor].close) / peValues[peAnchor] : null
  const peScaled = peScale ? peValues.map((value) => value == null ? null : value * peScale) : []
  const [width, height, right, top, bottom] = fill ? [Math.round(box.width), Math.round(box.height), 8, 10, 26] : [900, 310, hasPe ? 52 : 18, 16, 40]
  const plotHeight = height - top - bottom
  const values = valid.map((point) => Number(point.close))
  // Times along the x axis. Intraday charts are spaced by time, so an extra
  // sample (from Update prices) does not stretch part of the day; a labelled
  // point without a time (the previous close) sits 15 minutes before the
  // first sample. Daily charts with forecast lines are spaced by date too,
  // so the axis can run on into the future.
  const intraday = valid.some((point) => point?.timestamp != null)
  const stamps = valid.map((point) => Number(point?.timestamp) > 0 ? Number(point.timestamp) : null)
  const firstStamp = stamps.find((stamp) => stamp != null)
  const showProjections = !intraday && Boolean(projections?.length) && Number.isFinite(projectUntil)
  const times = intraday
    ? stamps.map((stamp, index) => stamp ?? (index < stamps.indexOf(firstStamp) ? firstStamp - 15 * 60 : null))
    : showProjections ? valid.map((point) => Date.parse(`${String(point.date).slice(0, 10)}T00:00:00`) / 1000) : null
  const domainStart = times?.[0]
  const domainEnd = times ? Math.max(times.at(-1), showProjections ? projectUntil : 0) : null
  const timeScale = Boolean(times && times.every((time) => Number.isFinite(time)) && domainEnd > domainStart)
  // Forecast lines: each compounds from its start price at its CAGR, drawn
  // from where the chart (or the forecast) starts to its own end (a past
  // quarter's lines stop at the next quarter) or the chosen horizon, and no
  // further than the forecast's own three years.
  const projectionLines = showProjections && timeScale ? projections.map((projection) => {
    const from = Math.max(projection.start, domainStart)
    const to = Math.min(projection.end ?? projectUntil, projectUntil, projection.start + 3 * YEAR_SECONDS)
    if (!(to > from)) return null
    const samples = Array.from({ length: 61 }, (_, i) => from + ((to - from) * i) / 60)
    const valueAt = projection.valueAt || ((years) => projection.price * (1 + projection.cagr) ** years)
    return { ...projection, points: samples.map((time) => ({ time, value: valueAt((time - projection.start) / YEAR_SECONDS) })).filter((point) => point.value > 0) }
  }).filter(Boolean) : []
  const allValues = [...values, ...projectionLines.flatMap((line) => line.points.map((point) => point.value)), ...earningsValues.filter((value) => value != null), ...peScaled.filter((value) => value != null)]
  const rawMin = Math.min(...allValues); const rawMax = Math.max(...allValues); const rawSpan = rawMax - rawMin || Math.max(rawMax * .05, 1)
  const useLog = logScale && !signed && rawMin > 0
  const min = useLog ? rawMin / 1.08 : signed ? rawMin - rawSpan * .06 : Math.max(0, rawMin - rawSpan * .06)
  const max = useLog ? rawMax * 1.08 : rawMax + rawSpan * .06; const span = max - min
  const yTicks = Array.from({ length: 5 }, (_, i) => ({ value: useLog ? max * (min / max) ** (i / 4) : max - (span * i) / 4, y: top + (plotHeight * i) / 4 }))
  const yLabels = signed || compact ? compactLabels(yTicks.map((tick) => tick.value)) : yTicks.map((tick) => formatMoney(tick.value))
  // Leave room for the longest value label.
  const left = fill ? Math.max(44, Math.ceil(Math.max(...yLabels.map((text) => text.length)) * 6.6) + 14) : 66
  const plotWidth = width - left - right
  const xTime = (time) => left + ((time - domainStart) / (domainEnd - domainStart)) * plotWidth
  const xs = valid.map((_, i) => timeScale ? xTime(times[i]) : left + (i / (valid.length - 1)) * plotWidth)
  const x = (i) => xs[i]
  const y = (v) => useLog ? top + (Math.log(max / v) / Math.log(max / min)) * plotHeight : top + ((max - v) / span) * plotHeight
  const line = values.map((v, i) => `${i ? 'L' : 'M'} ${x(i)} ${y(v)}`).join(' ')
  // After hours, overnight and pre-market (marked by the server, or by the
  // summary): those stretches of the line are dashed.
  const extendedAt = valid.map((point) => Boolean(point?.extended) || isExtended(point))
  const hasExtended = extendedAt.some(Boolean)
  const segmentsPath = (dashed) => values.map((v, i) => {
    if (!i) return ''
    if ((extendedAt[i] || extendedAt[i - 1]) !== dashed) return ''
    return `M ${x(i - 1)} ${y(values[i - 1])} L ${x(i)} ${y(v)}`
  }).join(' ')
  // A path that breaks wherever the value is missing (loss-making stretches).
  const gappedPath = (series, toY) => series.map((v, i) => v == null ? '' : `${i && series[i - 1] != null ? 'L' : 'M'} ${x(i)} ${toY(v)}`).join(' ')
  const peLabel = (value) => { const pe = value / peScale; return `${pe >= 10 ? Math.round(pe) : pe.toFixed(1)}x` }
  const base = signed ? y(Math.min(Math.max(0, min), max)) : top + plotHeight
  const area = `${line} L ${x(values.length - 1)} ${base} L ${x(0)} ${base} Z`
  const color = positive ? '#059669' : '#dc2626'; const id = `${signed ? 'signed-' : ''}${positive ? 'gain-fill' : 'loss-fill'}`
  const firstYear = String(valid[0].date).slice(0, 4); const lastYear = String(valid.at(-1).date).slice(0, 4); const showYears = firstYear !== lastYear
  const axisDate = (point) => point?.label ? point.label : intraday
    ? pointDate(point).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
    : pointDate(point).toLocaleDateString(undefined, { month: 'short', day: showYears ? undefined : 'numeric', year: showYears ? '2-digit' : undefined })
  const tooltipDate = (point) => point?.label ? point.label : intraday
    ? `${pointDate(point).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}${extendedAt[valid.indexOf(point)] ? ` · ${SESSION_LABELS[point.session] || SESSION_LABELS[marketSession(pointDate(point))] || 'extended'}` : ''}`
    : date(point.date)
  // Intraday: ticks on round times (every 15 minutes, half hour, hour, ...)
  // plus any labelled point such as the previous close. Daily: evenly spaced.
  const xTicks = timeScale && !intraday
    ? Array.from({ length: 6 }, (_, i) => domainStart + ((domainEnd - domainStart) * i) / 5).map((time) => ({ px: xTime(time), key: `date-${time}`, label: new Date(time * 1000).toLocaleDateString(undefined, { month: 'short', year: '2-digit' }) }))
    : timeScale
    ? [
        ...valid.flatMap((point, index) => point?.label ? [{ px: x(index), label: point.label, key: `label-${index}` }] : []),
        ...roundTimeTicks(domainStart, domainEnd).map((tick) => ({ ...tick, px: xTime(tick.time) })),
      ].reduce((kept, tick) => {
        // Keep labelled points; drop a time whose text would touch a kept label.
        const span = (t) => { const w = String(t.label).length * 6.5; const anchor = t.px <= left + 1 ? 0 : t.px > width - right - 40 ? 1 : 0.5; return [t.px - w * anchor, t.px + w * (1 - anchor)] }
        const [a, b] = span(tick)
        return tick.key.startsWith('label') || !kept.some((other) => { const [c, d] = span(other); return a < d + 10 && c < b + 10 }) ? [...kept, tick] : kept
      }, [])
    : Array.from({ length: Math.min(7, valid.length) }, (_, i) => Math.round((i * (valid.length - 1)) / (Math.min(7, valid.length) - 1))).map((index) => ({ px: x(index), label: axisDate(valid[index]), key: `${valid[index].timestamp || valid[index].date}-${index}` }))
  const hover = hoveredIndex == null ? null : valid[hoveredIndex]
  const hoverX = hover ? x(hoveredIndex) : 0; const hoverY = hover ? y(Number(hover.close)) : 0
  const hoverExtras = hover ? [
    hasEarnings && hover.quarter_eps != null && { key: 'earnings', color: '#fbbf24', text: `Quarter EPS ${formatMoney(hover.quarter_eps)}${hover.quarter_end ? ` · ${quarterLabel(hover.quarter_end)}` : ''}` },
    hasPe && peValues[hoveredIndex] != null && { key: 'pe', color: '#c4b5fd', text: `P/E ${peValues[hoveredIndex].toFixed(1)}x · quarter EPS × 4 ${formatMoney(hover.eps)}` },
  ].filter(Boolean) : []
  const tooltipWidth = hoverExtras.length ? 230 : hover && extendedAt[hoveredIndex] ? 196 : 136; const tooltipX = hoverX > width - tooltipWidth - 44 ? hoverX - tooltipWidth - 10 : hoverX + 10; const tooltipY = Math.max(8, Math.min(height - 64 - hoverExtras.length * 15, hoverY - 58))
  // Hover picks the point nearest the pointer along the x axis.
  const onPointerMove = (event) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const pointerX = left + ((event.clientX - rect.left) / rect.width) * plotWidth
    let nearest = 0
    for (let i = 1; i < xs.length; i += 1) if (Math.abs(xs[i] - pointerX) < Math.abs(xs[nearest] - pointerX)) nearest = i
    setHoveredIndex(nearest)
  }
  const svg = <svg viewBox={`0 0 ${width} ${height}`} className={`${fill ? 'h-full' : heightClass} w-full touch-none select-none`} role="img" aria-label={label}>
    <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={color} stopOpacity=".28" /><stop offset="100%" stopColor={color} stopOpacity="0" /></linearGradient></defs>
    {yTicks.map((tick, tickIndex) => <g key={tick.y}><line x1={left} x2={width - right} y1={tick.y} y2={tick.y} stroke="#e2e8f0" strokeDasharray="4 6" /><text x={left - 9} y={tick.y + 4} textAnchor="end" fontSize="11" fill="#64748b">{yLabels[tickIndex]}</text></g>)}
    {xTicks.map((tick) => <g key={tick.key}><line x1={tick.px} x2={tick.px} y1={top} y2={top + plotHeight} stroke="#f1f5f9" /><text x={tick.px} y={height - 10} textAnchor={tick.px <= left + 1 ? 'start' : tick.px > width - right - 40 ? 'end' : 'middle'} fontSize="11" fill="#64748b">{tick.label}</text></g>)}
    {signed && min < 0 && max > 0 && <line x1={left} x2={width - right} y1={y(0)} y2={y(0)} stroke="#94a3b8" />}
    <path d={area} fill={`url(#${id})`} />{hasExtended ? <><path d={segmentsPath(false)} fill="none" stroke={color} strokeWidth="3" strokeLinejoin="round" strokeLinecap="round" /><path d={segmentsPath(true)} fill="none" stroke={color} strokeWidth="2" strokeDasharray="5 4" strokeLinecap="round" opacity=".7" /></> : <path d={line} fill="none" stroke={color} strokeWidth="3" strokeLinejoin="round" strokeLinecap="round" />}
    {projectionLines.map((projection) => projection.past ? <g key={projection.id} opacity=".8"><path d={projection.points.map((point, i) => `${i ? 'L' : 'M'} ${xTime(point.time)} ${y(point.value)}`).join(' ')} fill="none" stroke={projection.color} strokeWidth="1.75" strokeDasharray="3 3" /><circle cx={xTime(projection.points[0].time)} cy={y(projection.points[0].value)} r="2.5" fill={projection.color} /></g> : <g key={projection.id}><path d={projection.points.map((point, i) => `${i ? 'L' : 'M'} ${xTime(point.time)} ${y(point.value)}`).join(' ')} fill="none" stroke={projection.color} strokeWidth="2" strokeDasharray="6 5" /><text x={Math.min(xTime(projection.points.at(-1).time) - 4, width - right - 4)} y={y(projection.points.at(-1).value) - 6} textAnchor="end" fontSize="11" fontWeight="600" fill={projection.color}>{projectionLabel(projection, compact)}</text></g>)}
    {hasEarnings && <path d={gappedPath(earningsValues, y)} fill="none" stroke={EARNINGS_COLOR} strokeWidth="2" strokeLinejoin="round" />}
    {peScale && <><path d={gappedPath(peScaled, y)} fill="none" stroke={PE_COLOR} strokeWidth="1.5" strokeLinejoin="round" opacity=".85" />{yTicks.map((tick) => <text key={`pe-${tick.y}`} x={width - right + 6} y={tick.y + 4} fontSize="11" fill={PE_COLOR}>{peLabel(tick.value)}</text>)}</>}
    {projectionLines.some((projection) => !projection.past) && <line x1={x(valid.length - 1)} x2={x(valid.length - 1)} y1={top} y2={top + plotHeight} stroke="#94a3b8" strokeDasharray="2 4" />}
    {hover && <g pointerEvents="none"><line x1={hoverX} x2={hoverX} y1={top} y2={top + plotHeight} stroke="#475569" strokeWidth="1" strokeDasharray="4 4" /><circle cx={hoverX} cy={hoverY} r="5" fill="white" stroke={color} strokeWidth="3" /><rect x={tooltipX} y={tooltipY} width={tooltipWidth} height={50 + hoverExtras.length * 15} rx="8" fill="#0f172a" opacity=".96" /><text x={tooltipX + 10} y={tooltipY + 20} fontSize="12" fontWeight="700" fill="white">{signed && Number(hover.close) >= 0 ? '+' : ''}{formatMoney(hover.close)}</text>{hoverExtras.map((extra, i) => <text key={extra.key} x={tooltipX + 10} y={tooltipY + 36 + i * 15} fontSize="10" fill={extra.color}>{extra.text}</text>)}<text x={tooltipX + 10} y={tooltipY + 38 + hoverExtras.length * 15} fontSize="10" fill="#cbd5e1">{tooltipDate(hover)}</text></g>}
    <rect x={left} y={top} width={plotWidth} height={plotHeight} fill="transparent" onPointerMove={onPointerMove} onPointerLeave={() => setHoveredIndex(null)} />
  </svg>
  return fill ? <div ref={boxRef} className={`${heightClass} w-full`}>{svg}</div> : svg
}

function Metric({ label, value, large }) {
  return <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-4 py-3"><div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">{label}</div><div className={`mt-1 font-semibold text-slate-900 ${large ? 'text-xl' : 'text-base'}`}>{value}</div></div>
}

function GrowthRow({ label, values, onChange }) {
  return <fieldset><legend className="text-xs font-medium text-slate-600">{label} (%)</legend><div className="mt-1 grid grid-cols-3 gap-2">{values.map((value, i) => <label key={i} className="text-[10px] font-semibold uppercase text-slate-400">Y{i + 1}<input aria-label={`${label} year ${i + 1}`} type="number" step="0.1" value={value} onChange={(event) => onChange(i, event.target.value)} className={`mt-1 ${inputClass}`} /></label>)}</div></fieldset>
}

function AssumptionsModal({ ticker, close, saved }) {
  const [form, setForm] = useState(null); const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false); const [error, setError] = useState(null)
  useEffect(() => {
    let cancelled = false
    fetchStockScenario(ticker).then((payload) => { if (!cancelled) setForm(apiToForm(payload?.scenario)) }).catch((err) => { if (!cancelled) setError(err.message) }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [ticker])
  useEffect(() => { const key = (event) => event.key === 'Escape' && close(); window.addEventListener('keydown', key); return () => window.removeEventListener('keydown', key) }, [close])
  const update = (scenario, field, value) => setForm((current) => ({ ...current, [scenario]: { ...current[scenario], [field]: value } }))
  const submit = async (event) => {
    event.preventDefault(); setSaving(true); setError(null)
    try { await saveStockScenario(ticker, formToApi(form)); clearPortfolioViewCache(); await saved(); close() }
    catch (err) { setError(err.message || 'Failed to save assumptions') }
    finally { setSaving(false) }
  }
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/55 p-4 backdrop-blur-sm" role="dialog" aria-modal="true" onMouseDown={(event) => event.target === event.currentTarget && close()}><div className="max-h-[92vh] w-full max-w-5xl overflow-y-auto rounded-2xl bg-white shadow-2xl"><header className="sticky top-0 z-10 flex justify-between border-b border-slate-200 bg-white/95 px-6 py-5 backdrop-blur"><div><div className="text-xs font-bold uppercase tracking-[.18em] text-blue-600">{ticker}</div><h2 className="mt-1 text-xl font-bold text-slate-950">Growth assumptions</h2><p className="mt-1 text-sm text-slate-500">Adjust revenue, earnings, and durable growth for each scenario.</p></div><button type="button" onClick={close} className="rounded-full p-2 text-2xl leading-none text-slate-500 hover:bg-slate-100">×</button></header>{loading ? <div className="p-12 text-center text-slate-500">Loading assumptions…</div> : form ? <form onSubmit={submit} className="p-6">{error && <div className="mb-5 rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</div>}<label className="mb-4 block max-w-xs text-xs font-medium text-slate-600">Growth-view weight (%)<input type="number" min="0" max="100" value={form.growthWeightPct} onChange={(event) => setForm((current) => ({ ...current, growthWeightPct: event.target.value }))} className={`mt-1 ${inputClass}`} /><span className="mt-1 block text-[11px] font-normal text-slate-500">Applies to all three scenarios: the exit P/E is this share of the growth-view P/E plus the rest at today's P/E.</span></label><div className="grid gap-4 lg:grid-cols-3">{SCENARIOS.map((scenario) => { const v = form[scenario.id]; return <section key={scenario.id} className="overflow-hidden rounded-xl border border-slate-200"><div className={`border-b border-slate-200 px-4 py-3 text-sm font-bold ${scenario.head}`}>{scenario.label} scenario</div><div className="space-y-4 p-4"><GrowthRow label="Revenue growth" values={[v.revGrowthY1, v.revGrowthY2, v.revGrowthY3]} onChange={(i, value) => update(scenario.id, `revGrowthY${i + 1}`, value)} /><GrowthRow label="Net income growth" values={[v.netIncomeGrowthY1, v.netIncomeGrowthY2, v.netIncomeGrowthY3]} onChange={(i, value) => update(scenario.id, `netIncomeGrowthY${i + 1}`, value)} /><label className="block text-xs font-medium text-slate-600">Durable growth view (%)<input type="number" step=".1" value={v.durableGrowthView} onChange={(event) => update(scenario.id, 'durableGrowthView', event.target.value)} className={`mt-1 ${inputClass}`} /></label></div></section> })}</div><footer className="mt-6 flex justify-end gap-3 border-t border-slate-200 pt-5"><button type="button" onClick={close} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-700">Cancel</button><button disabled={saving} className="rounded-lg bg-slate-950 px-5 py-2 text-sm font-semibold text-white disabled:opacity-60">{saving ? 'Saving…' : 'Save assumptions'}</button></footer></form> : <div className="p-12 text-center text-red-700">{error || 'Could not load assumptions.'}</div>}</div></div>
}

export default function Holdings() {
  const { authEnabled, user } = useAuth(); const full = !authEnabled || user?.role !== 'limited'
  const [searchParams, setSearchParams] = useSearchParams()
  const { view, setView, loading, error, lastUpdated, load } = usePortfolioView()
  const [filter, setFilter] = useState('managed')
  const [ticker, setTicker] = useState(''); const [range, setRange] = useState('1y'); const [history, setHistory] = useState({})
  const [livePrices, setLivePrices] = useState({}); const [liveUpdatedAt, setLiveUpdatedAt] = useState(null)
  // Each stock's after-hours, overnight or pre-market quote, while the market is closed.
  const [extended, setExtended] = useState({})
  const closedQuotes = useMemo(() => usMarketOpen() ? null : extended, [extended])
  const latestPrices = useMemo(() => {
    const prices = { ...livePrices }
    for (const [symbol, quote] of Object.entries(closedQuotes || {})) if (Number(quote?.price) > 0) prices[symbol] = Number(quote.price)
    return prices
  }, [livePrices, closedQuotes])
  // Today: each stock's previous official close, from the intraday samples.
  const [prevCloses, setPrevCloses] = useState({})
  const [loadingHistory, setLoadingHistory] = useState(false); const [modal, setModal] = useState(false)
  const [addOpen, setAddOpen] = useState(false); const [menu, setMenu] = useState(false); const [maintenanceMenu, setMaintenanceMenu] = useState(false)
  const [newTicker, setNewTicker] = useState(''); const [newShares, setNewShares] = useState(''); const [shareDraft, setShareDraft] = useState('')
  const [savingTicker, setSavingTicker] = useState(null); const [formError, setFormError] = useState(null); const [message, setMessage] = useState(null)
  const [syncing, setSyncing] = useState(false); const [refreshingEarnings, setRefreshingEarnings] = useState(false); const autoRefresh = useRef(false)
  const requestedTab = searchParams.get('tab')
  const [detailTab, setDetailTab] = useState(DETAIL_TABS.some(([id]) => id === requestedTab) ? requestedTab : 'overview')
  // Forecast lines on the stock chart: on/off, how far ahead, which saved
  // forecast to draw (or the current one), and log scale. The choices are
  // remembered in this browser.
  const [forecastPrefs, setForecastPrefs] = useState(() => {
    try { return { on: true, log: false, earnings: true, pe: true, ...JSON.parse(localStorage.getItem(FORECAST_PREFS_KEY) || '{}') } } catch { return { on: true, log: false, earnings: true, pe: true } }
  })
  const updateForecastPrefs = (change) => setForecastPrefs((current) => {
    const next = { ...current, ...change }
    try { localStorage.setItem(FORECAST_PREFS_KEY, JSON.stringify({ on: next.on, log: next.log, earnings: next.earnings, pe: next.pe })) } catch { /* not saved; still works */ }
    return next
  })
  const [forecastHistory, setForecastHistory] = useState({ ticker: '', forecasts: [] })

  useEffect(() => {
    const nextTab = DETAIL_TABS.some(([id]) => id === requestedTab) && (full || requestedTab !== 'activity') ? requestedTab : 'overview'
    if (nextTab !== detailTab) setDetailTab(nextTab)
  }, [detailTab, full, requestedTab])

  useEffect(() => {
    if (!full || !view || autoRefresh.current) return
    autoRefresh.current = true; const key = 'stock-monitor-earnings-last-refresh'; const last = Number(localStorage.getItem(key) || 0)
    if (Date.now() - last < 3 * 86400000) return
    // A background job: if it fails (Nasdaq slow or down), say nothing and
    // try again next time the page opens. The saved dates stay as they are.
    setRefreshingEarnings(true); refreshEarningsCalendar([], 120).then(() => { localStorage.setItem(key, String(Date.now())); clearPortfolioViewCache() }).catch((err) => console.warn('Automatic earnings refresh failed:', err.message)).finally(() => setRefreshingEarnings(false))
  }, [full, load, view])

  const rows = useMemo(() => {
    let source = filter === 'hidden'
      ? (view?.portfolio || []).filter((row) => row.show_in_holdings === false)
      : (view?.portfolio || []).filter((row) => row.show_in_holdings !== false)
    // Every range prices each stock at its latest price, so the total value
    // is the same whichever range is shown: in the session the latest
    // intraday sample, outside it the latest extended-hours quote (see the
    // auto refreshes below).
    source = source.map((row) => latestPrices[row.ticker] ? { ...row, price: latestPrices[row.ticker], market_value: Number.isFinite(Number(row.shares)) ? Number(row.shares) * latestPrices[row.ticker] : row.market_value } : row)
    const requestedTicker = searchParams.get('ticker')?.trim().toUpperCase()
    const requestedWatchlistRow = (view?.watchlist || []).find((row) => row.ticker === requestedTicker)
    if (requestedWatchlistRow && !source.some((row) => row.ticker === requestedTicker)) {
      source = [{ ...requestedWatchlistRow, management_mode: 'watchlist' }, ...source]
    }
    if (!full) return source
    return source.map((row) => { const shares = sharesFor(row, filter); return { ...row, total_shares: row.shares, shares, average_cost_per_share: averageCostFor(row, filter), market_value: Number.isFinite(Number(row.price)) ? shares * Number(row.price) : null } }).filter((row) => filter === 'all' || Number(row.shares) > 0 || Number(row.total_shares || 0) <= 0)
  }, [filter, full, searchParams, view, latestPrices])
  useEffect(() => {
    if (!rows.length) return setTicker('')
    if (rows.some((row) => row.ticker === ticker)) return
    const requestedTicker = searchParams.get('ticker')?.trim().toUpperCase()
    setTicker(rows.some((row) => row.ticker === requestedTicker) ? requestedTicker : rows[0].ticker)
  }, [rows, searchParams, ticker])
  // Reload price history only when the tickers change, not when a live price
  // update gives the rows new prices (that would bring back cached history).
  const tickerList = useMemo(() => rows.map((row) => row.ticker).join(','), [rows])
  // Price requests also fetch the benchmark.
  const fetchList = useMemo(() => [...new Set([...tickerList.split(','), ...INDEX_TICKERS])].filter(Boolean), [tickerList])
  useEffect(() => {
    if (!tickerList) return; let cancelled = false; setLoadingHistory(true)
    fetchPriceComparison(fetchList, range).then((result) => { if (!cancelled) { setHistory(result?.price_series || result?.series || {}); setPrevCloses(result?.previous_close || {}) } }).catch(() => { if (!cancelled) setHistory({}) }).finally(() => { if (!cancelled) setLoadingHistory(false) })
    return () => { cancelled = true }
  }, [range, tickerList, fetchList])
  // For Today, gains start from the previous close rather than the first intraday sample.
  const [dailyHistory, setDailyHistory] = useState({})
  useEffect(() => {
    if (range !== '1d' || !tickerList) return; let cancelled = false
    fetchPriceComparison(fetchList, '7d').then((result) => { if (!cancelled) setDailyHistory(result?.price_series || result?.series || {}) }).catch(() => { if (!cancelled) setDailyHistory({}) })
    return () => { cancelled = true }
  }, [range, tickerList, fetchList])
  // Today: while the US market is open and the page is visible, take a new
  // price sample every 5 minutes and reload today's prices, so the summary
  // and charts keep up. The latest sample becomes each stock's price. It also
  // runs on opening the page and on coming back to it (phones pause timers in
  // the background), unless the last update was under a minute ago.
  const lastLiveUpdate = useRef(0)
  useEffect(() => {
    if (!full || !tickerList) return undefined
    let cancelled = false
    let running = false
    const update = async () => {
      if (document.hidden || !usMarketOpen() || running) return
      if (Date.now() - lastLiveUpdate.current < LIVE_MIN_GAP_MS) return
      running = true; lastLiveUpdate.current = Date.now()
      try {
        await refreshIntradayPrices()
        const result = await fetchPriceComparison(fetchList, '1d', true)
        if (cancelled) return
        const series = result?.price_series || result?.series || {}
        const latest = {}
        for (const [symbol, points] of Object.entries(series)) {
          // Prices stay official: pre-market samples never become the price.
          const last = (points || []).filter((point) => point?.timestamp != null && Number(point.close) > 0 && !isExtended(point)).at(-1)
          if (last) latest[symbol] = Number(last.close)
        }
        // Other ranges keep their own history and take only the prices.
        if (range === '1d') { setHistory(series); setPrevCloses(result?.previous_close || {}) }
        setLivePrices(latest); setLiveUpdatedAt(new Date())
      } catch {
        // Keep showing the last good prices, and let the next try run at once.
        lastLiveUpdate.current = 0
      } finally {
        running = false
      }
    }
    const onReturn = () => { if (!document.hidden) update() }
    update()
    const timer = setInterval(update, LIVE_REFRESH_MS)
    document.addEventListener('visibilitychange', onReturn)
    window.addEventListener('focus', onReturn)
    window.addEventListener('online', onReturn)
    return () => {
      cancelled = true; clearInterval(timer)
      document.removeEventListener('visibilitychange', onReturn)
      window.removeEventListener('focus', onReturn)
      window.removeEventListener('online', onReturn)
    }
  }, [range, full, tickerList, fetchList])
  // Outside the regular session (after hours, overnight, pre-market): each
  // stock's latest quote against its last close, every 5 minutes while the
  // page is visible, and Today's chart reloaded with the extended-hours
  // samples (taken every 15 minutes). The day's change stays official.
  useEffect(() => {
    if (!tickerList) return undefined
    let cancelled = false
    let first = true
    const update = async () => {
      if (document.hidden) return
      const open = usMarketOpen()
      try {
        const result = open ? null : await fetchExtendedPrices(tickerList.split(','))
        if (!cancelled) setExtended(result?.quotes || {})
        if (!open && range === '1d' && !first) {
          const prices = await fetchPriceComparison(fetchList, '1d', true)
          if (!cancelled && prices) { setHistory(prices?.price_series || prices?.series || {}); setPrevCloses(prices?.previous_close || {}) }
        }
      } catch { /* keep the last prices */ }
      first = false
    }
    update()
    const timer = setInterval(update, 5 * 60 * 1000)
    return () => { cancelled = true; clearInterval(timer) }
  }, [tickerList, range, fetchList])
  // Today on a weekend or holiday shows the last trading day.
  const sessionDay = useMemo(() => range === '1d' ? latestSessionDate(history) : null, [range, history])
  const gainHistory = useMemo(() => range === '1d' ? withPreviousClose(history, dailyHistory, sessionDay, prevCloses) : history, [range, history, dailyHistory, sessionDay, prevCloses])
  // The summary adds up only the listed holdings, so it gets the benchmark separately.
  const summaryHistory = useMemo(() => {
    const held = new Set(rows.map((row) => row.ticker))
    return Object.fromEntries(Object.entries(gainHistory).filter(([symbol]) => held.has(symbol) || !INDEX_TICKERS.includes(symbol)))
  }, [gainHistory, rows])
  // The S&P comparison stays on official prices.
  const benchmarkPoints = useMemo(() => (gainHistory[BENCHMARK] || []).filter((point) => !isExtended(point)), [gainHistory])
  // Today before its regular session (overnight, pre-market): the day has no
  // official change yet, so gains are the move since the last close, from
  // each stock's latest quote.
  const beforeOpen = useMemo(() => range === '1d' && Boolean(sessionDay) && !usMarketOpen()
    && Object.values(history).some((points) => (points || []).some((point) => point?.date === sessionDay && isExtended(point)))
    && !Object.values(history).some((points) => (points || []).some((point) => point?.date === sessionDay && point?.timestamp != null && !isExtended(point))), [range, history, sessionDay])
  // Each row runs to its latest price (see rows), in the session or out.
  const period = usePeriodGain({ rows, history: summaryHistory, range, filter, view, sessionDay, enabled: full && rows.length > 0 })
  // The stock's own price move over the period (the chart and the header).
  const priceGainFor = (row) => gainForRow(row, gainHistory[row?.ticker] || history[row?.ticker] || [], range)
  // Each row: how much your position grew over the period, counting only the
  // time you held it and the money you put in (see periodGainFromHoldings).
  // Limited users (no transactions) and hidden holdings (no performance
  // mode) show the price move instead.
  const byPosition = full && Boolean(period.modes)
  const positionGains = period.result?.positions
  const loadingPositions = byPosition && !positionGains && !(period.state.key === period.key && period.state.error)
  const rowGainFor = (row) => !byPosition ? priceGainFor(row) : positionGains?.[row?.ticker] ?? null
  // The same gain in dollars. The price-move fallback is per share, so it is
  // times the shares held now.
  const rowDollarsFor = (row, rowGain) => {
    if (!rowGain) return null
    if (byPosition) return rowGain.change
    return row.shares == null ? null : rowGain.amount * Number(row.shares)
  }
  const selected = rows.find((row) => row.ticker === ticker); const points = history[ticker] || []; const selectedGain = selected ? priceGainFor(selected) : null
  const selectTicker = (nextTicker) => {
    setTicker(nextTicker)
    const next = new URLSearchParams(searchParams)
    next.set('ticker', nextTicker)
    if (detailTab !== 'overview') next.set('tab', detailTab)
    setSearchParams(next, { replace: true })
  }
  // News: loaded once, and again after a forecast change is accepted.
  const [news, setNews] = useState(null)
  // When each stock's News tab was last opened, in this browser, so a
  // "Material news" label clears once you've looked.
  const [newsSeen, setNewsSeen] = useState(() => { try { return JSON.parse(localStorage.getItem(NEWS_SEEN_KEY) || '{}') } catch { return {} } })
  useEffect(() => {
    if (detailTab !== 'news' || !ticker) return
    setNewsSeen((current) => {
      const next = { ...current, [ticker]: new Date().toISOString() }
      try { localStorage.setItem(NEWS_SEEN_KEY, JSON.stringify(next)) } catch { /* private window */ }
      return next
    })
  }, [detailTab, ticker, news])
  const loadNews = () => fetchNews().then(setNews).catch(() => null)
  useEffect(() => { if (full) loadNews() }, [full])
  const newsAnswered = async (action) => {
    await loadNews()
    if (action === 'accept') { clearPortfolioViewCache(); await refresh() }
  }
  const selectDetailTab = (nextTab) => {
    setDetailTab(nextTab)
    const next = new URLSearchParams(searchParams)
    if (ticker) next.set('ticker', ticker)
    if (nextTab === 'overview') next.delete('tab'); else next.set('tab', nextTab)
    setSearchParams(next, { replace: true })
  }
  useEffect(() => { setShareDraft(selected?.total_shares ?? selected?.shares ?? ''); setMenu(false) }, [selected])
  useEffect(() => {
    if (!forecastPrefs.on || !full || !ticker) return undefined
    let cancelled = false
    fetchForecastHistory(ticker)
      .then((result) => { if (!cancelled) setForecastHistory({ ticker, forecasts: result?.forecasts || [] }) })
      .catch(() => { if (!cancelled) setForecastHistory({ ticker, forecasts: [] }) })
    return () => { cancelled = true }
  }, [forecastPrefs.on, full, ticker])
  const savedForecasts = forecastHistory.ticker === ticker ? forecastHistory.forecasts : []
  // Trailing EPS after each quarterly report, for the earnings and P/E lines.
  const [epsHistory, setEpsHistory] = useState({ ticker: '', history: [] })
  const showEarnings = range !== '1d' && (forecastPrefs.earnings || forecastPrefs.pe)
  useEffect(() => {
    if (!showEarnings || !ticker) return undefined
    let cancelled = false
    fetchEpsHistory(ticker)
      .then((result) => { if (!cancelled) setEpsHistory({ ticker, history: result?.history || [] }) })
      .catch(() => { if (!cancelled) setEpsHistory({ ticker, history: [] }) })
    return () => { cancelled = true }
  }, [showEarnings, ticker])
  // Today outside the regular session: the line runs on (dashed) to the
  // latest trade, the price shown above it, when that is newer than the last
  // sample (after 7 PM Central tonight's trades count toward the next day,
  // which Today switches to once most stocks have them).
  // Today also starts at the previous close, like the summary chart, so a
  // move since then (overnight, say) shows from where it began.
  const todayPoints = useMemo(() => {
    if (range !== '1d') return points
    const day = (gainHistory[ticker] || []).map((point) => point?.timestamp == null ? { ...point, label: 'Prev close' } : point)
    const quote = closedQuotes?.[ticker]
    const time = quote?.traded_at ? Date.parse(quote.traded_at) / 1000 : NaN
    const last = day.at(-1)
    if (!(Number(quote?.price) > 0) || !Number.isFinite(time) || !last || !(time > Number(last.timestamp || 0))) return day
    return [...day, { date: sessionDay || last.date, timestamp: time, close: Number(quote.price), extended: true }]
  }, [range, gainHistory, closedQuotes, ticker, points, sessionDay])
  const chartPoints = useMemo(() => showEarnings && epsHistory.ticker === ticker
    ? withEarnings(todayPoints, epsHistory.history).points
    : todayPoints, [showEarnings, epsHistory, ticker, todayPoints])
  // The current forecast runs from the latest price on the chart to the
  // chosen horizon. Each past quarter gets the forecast in effect when it
  // began (the latest one saved by its first trading day), drawn from that
  // day's close to the next quarter's start.
  const lastPointTime = points.length ? Date.parse(`${String(points.at(-1).date).slice(0, 10)}T00:00:00`) / 1000 : null
  const forecastLines = (key, start, price, cagrs, extra) => SCENARIOS
    .map((scenario) => ({ id: `${key}-${scenario.id}`, label: scenario.label, color: scenario.line, start, price, cagr: Number(cagrs[`${scenario.id}_cagr_y3`]), ...extra }))
    .filter((item) => Number.isFinite(item.cagr))
  const projections = forecastPrefs.on && range !== '1d' && selected && lastPointTime && Number(selected.price) > 0
    ? [
        ...quarterStarts(points).flatMap(({ index, end }) => {
          const day = String(points[index].date).slice(0, 10)
          const forecast = savedForecasts.filter((item) => localDay(item.timestamp) <= day).at(-1)
          const price = Number(points[index].close)
          return forecast && price > 0 ? forecastLines(`q${day}`, Date.parse(`${day}T00:00:00`) / 1000, price, forecast, { end, past: true }) : []
        }),
        ...forecastLines('current', lastPointTime, Number(selected.price), selected),
      ]
    : null
  const projectUntil = lastPointTime ? lastPointTime + forecastHorizon(points) : null
  // Reload holdings after a save. The server drops its cached view on every
  // save, so a normal load returns the change in about a second; a forced
  // load would also re-fetch live quotes for every ticker (like "Update
  // prices"), which took ~40s and made saves look like they did nothing.
  const refresh = async () => { clearPortfolioViewCache(); await load(false) }
  const guard = async (work, success) => { setSavingTicker(ticker); setFormError(null); try { await work(); await refresh(); if (success) setMessage(success) } catch (err) { setFormError(err.message) } finally { setSavingTicker(null) } }
  const add = async (event) => { event.preventDefault(); const symbol = newTicker.trim().toUpperCase(); const shares = Number(newShares); if (!symbol || newShares === '' || !Number.isFinite(shares) || shares < 0) return setFormError('Enter a ticker and a non-negative share count.'); try { await addPortfolioTicker(symbol, shares); if (full) await syncSheetTickers().catch(() => null); setNewTicker(''); setNewShares(''); setAddOpen(false); await refresh(); setTicker(symbol); setMessage(`Added ${symbol} to the portfolio.`) } catch (err) { setFormError(err.message) } }
  const saveShares = () => { const value = Number(shareDraft); if (Number.isFinite(value) && value >= 0) guard(() => savePortfolioShares(ticker, value), `Updated ${ticker} shares.`) }
  const toggle = () => guard(() => savePortfolioControls([{ ticker, show_in_holdings: selected.show_in_holdings === false }]))
  const archive = () => guard(() => archiveTicker(ticker), `Archived ${ticker}.`)
  const remove = async () => {
    const removedTicker = ticker
    if (!window.confirm(`Remove ${removedTicker} from tracking?`)) return
    const previousView = view
    setMenu(false); setFormError(null); setSavingTicker(removedTicker)
    setView((current) => current ? { ...current, portfolio: (current.portfolio || []).filter((row) => row.ticker !== removedTicker) } : current)
    try {
      await removeTicker(removedTicker)
      clearPortfolioViewCache()
      setMessage(`Removed ${removedTicker}.`)
    } catch (err) {
      setView(previousView)
      setTicker(removedTicker)
      setFormError(err.message)
    } finally {
      setSavingTicker(null)
    }
  }
  const sync = async () => { setSyncing(true); try { const result = await syncSheetTickers(); setMessage(`Synced ${result.ticker_count ?? 0} tickers to Google Sheets.`) } catch (err) { setFormError(err.message) } finally { setSyncing(false) } }
  const refreshEarnings = async () => { setRefreshingEarnings(true); try { const result = await refreshEarningsCalendar(); await refresh(); setMessage(`Refreshed earnings dates for ${result?.refreshed?.length ?? 0} tickers.${result?.days_missed ? ` Nasdaq didn't answer for ${result.days_missed} days, so their saved dates were kept.` : ''}`) } catch (err) { setFormError(err.message) } finally { setRefreshingEarnings(false) } }
  const updatePrices = async () => {
    setFormError(null); setLoadingHistory(true); clearPortfolioViewCache(); setLivePrices({}); setLiveUpdatedAt(null)
    try {
      if (range === '1d') await refreshIntradayPrices()
      const [, result] = await Promise.all([
        load(true),
        rows.length ? fetchPriceComparison(rows.map((row) => row.ticker), range, true) : Promise.resolve(null),
      ])
      if (result) { setHistory(result?.price_series || result?.series || {}); setPrevCloses(result?.previous_close || {}) }
    } catch (err) { setFormError(err.message) }
    finally { setLoadingHistory(false) }
  }

  return <div className="mx-auto w-full max-w-[1600px] px-4 py-3 lg:px-6"><header className="mb-3 flex flex-wrap items-center justify-between gap-3"><h1 className="text-2xl font-bold tracking-tight text-slate-950">Holdings</h1><div className="flex items-center gap-2"><button type="button" onClick={updatePrices} disabled={loading || loadingHistory} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-60">{loading || loadingHistory ? 'Updating…' : 'Update prices'}</button><button onClick={() => setAddOpen((v) => !v)} className="rounded-lg bg-slate-950 px-4 py-2 text-xs font-semibold text-white">+ Add holding</button><div className="relative"><button type="button" aria-label="More holdings actions" aria-expanded={maintenanceMenu} onClick={() => setMaintenanceMenu((v) => !v)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-lg leading-none text-slate-700">…</button>{maintenanceMenu && <div className="absolute right-0 top-11 z-30 w-52 overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-xl">{full && <button type="button" onClick={() => { setMaintenanceMenu(false); sync() }} disabled={syncing} className="block w-full px-4 py-2 text-left text-sm hover:bg-slate-50 disabled:opacity-60">{syncing ? 'Syncing sheet…' : 'Sync Google Sheet'}</button>}{full && <button type="button" onClick={() => { setMaintenanceMenu(false); refreshEarnings() }} disabled={refreshingEarnings} className="block w-full px-4 py-2 text-left text-sm hover:bg-slate-50 disabled:opacity-60">{refreshingEarnings ? 'Refreshing earnings…' : 'Refresh earnings'}</button>}</div>}</div></div></header>
    {full && rows.length > 0 && <HoldingsSummary period={period} rows={rows} history={summaryHistory} benchmarkPoints={benchmarkPoints} benchmarkAll={gainHistory[BENCHMARK]} beforeOpen={beforeOpen} quotes={closedQuotes} loadingBenchmark={loadingHistory} range={range} setRange={setRange} filter={filter} liveUpdatedAt={range === '1d' ? liveUpdatedAt : null} sessionDay={sessionDay} forecastPrefs={forecastPrefs} updateForecastPrefs={updateForecastPrefs} />}
    {(error || formError) && <div role="alert" className="mb-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">{formError || error}</div>}
    {message && <div role="status" className="mb-4 flex justify-between rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900"><span>{message}</span><button onClick={() => setMessage(null)}>×</button></div>}
    {addOpen && <form onSubmit={add} className="mb-4 flex flex-wrap items-end gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm"><label className="text-xs font-medium text-slate-600">Ticker<input autoFocus value={newTicker} onChange={(e) => setNewTicker(e.target.value.toUpperCase())} className={`mt-1 block w-32 ${inputClass}`} /></label><label className="text-xs font-medium text-slate-600">Shares<input type="number" min="0" step=".01" value={newShares} onChange={(e) => setNewShares(e.target.value)} className={`mt-1 block w-32 ${inputClass}`} /></label><button className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-semibold text-white">Add</button><button type="button" onClick={() => setAddOpen(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm">Cancel</button></form>}
    <div className="grid min-h-[680px] overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm lg:grid-cols-[340px_minmax(0,1fr)]"><aside className="border-b border-slate-200 bg-slate-50/60 lg:border-b-0 lg:border-r"><div className="flex items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3"><div><h2 className="font-bold text-slate-950">Your stocks</h2><p className="text-xs text-slate-500">{rows.length} positions</p></div>{full && <select aria-label="Filter holdings" value={filter} onChange={(event) => setFilter(event.target.value)} className="max-w-40 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs font-semibold text-slate-700">{FILTERS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select>}</div><div>{loading && !rows.length ? <Empty text="Loading holdings…" /> : !rows.length ? <Empty text="No holdings match this filter." /> : rows.map((row) => { const rowPoints = history[row.ticker] || []; const rowGain = rowGainFor(row); const rowDollars = rowDollarsFor(row, rowGain); const positive = (rowGain?.percent ?? 0) >= 0; const active = ticker === row.ticker; const rowFlag = newsFlag(news?.tickers?.[row.ticker], newsSeen[row.ticker]); return <button key={row.ticker} onClick={() => selectTicker(row.ticker)} className={`grid w-full grid-cols-[minmax(0,1fr)_52px_82px] items-center gap-2 border-b border-slate-200 px-4 py-3 text-left ${active ? 'bg-slate-950 text-white' : 'bg-white hover:bg-slate-50'}`}><div className="min-w-0"><div className="flex min-w-0 items-baseline gap-1.5 overflow-hidden"><span className="shrink-0 font-bold">{row.ticker}</span><NewsLabel flag={rowFlag} />{Number.isFinite(Number(row.base_cagr_y3)) && row.base_cagr_y3 != null && <span title="Base forecast, annual return to the year-3 target" className={`min-w-0 truncate text-[11px] font-semibold ${active ? 'text-blue-300' : 'text-blue-600'}`}>{percent(Number(row.base_cagr_y3) * 100, 0)}{rowFlag ? '' : '/yr'}</span>}</div><div className={`truncate text-xs ${active ? 'text-slate-400' : 'text-slate-500'}`}>{formatMoney(row.market_value)} · {number(row.shares)} sh</div></div><Sparkline points={rowPoints} positive={positive} /><div className="text-right tabular-nums">{rowDollars != null && <div title="Your gain or loss in dollars over the selected period" className={`text-sm font-bold ${positive ? 'text-emerald-500' : 'text-red-500'}`}>{formatSignedDollars(rowDollars)}</div>}<div className={`text-xs font-bold ${rowGain ? positive ? 'text-emerald-500' : 'text-red-500' : 'text-slate-500'}`}>{(loadingHistory && !rowPoints.length && !rowGain) || (loadingPositions && !rowGain) ? '…' : percent(rowGain?.percent)}</div><div className={`text-[10px] ${active ? 'text-slate-400' : 'text-slate-500'}`}>{row.price == null ? '—' : formatMoney(row.price)}</div></div></button> })}</div>{(lastUpdated || news?.last_run_at) && <div className="border-t border-slate-200 px-4 py-2 text-[11px] text-slate-500">{lastUpdated && `Updated ${lastUpdated.toLocaleTimeString()}`}{lastUpdated && news?.last_run_at && ' · '}{news?.last_run_at && `News checked ${new Date(news.last_run_at).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`}</div>}</aside>
      <main className="min-w-0">{!selected ? <Empty text="Select a holding to see details." /> : <><header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-3 sm:px-7"><div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1"><h1 className="text-2xl font-black text-slate-950">{ticker}</h1><span className="rounded-full bg-slate-100 px-2.5 py-1 text-[11px] font-semibold text-slate-700">{selected.action || 'Needs input'}</span><span className="text-xl font-bold text-slate-950">{formatMoney(selected.price)}</span><ExtendedPrice quote={extended[ticker]} /><span className={`text-sm font-bold ${selectedGain ? selectedGain.percent >= 0 ? 'text-emerald-600' : 'text-red-600' : 'text-slate-500'}`}>{percent(selectedGain?.percent, 2)} <span className="font-medium text-slate-500">· {number(selected.shares)} shares</span></span></div><div className="flex gap-2"><button onClick={() => setModal(true)} className="rounded-lg bg-blue-600 px-3 py-2 text-xs font-semibold text-white">Edit assumptions</button><div className="relative"><button onClick={() => setMenu((v) => !v)} className="rounded-lg border border-slate-300 px-3 py-2 text-lg leading-none">…</button>{menu && <div className="absolute right-0 top-11 z-20 w-48 overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-xl"><button onClick={toggle} className="block w-full px-4 py-2 text-left text-sm hover:bg-slate-50">{selected.show_in_holdings === false ? 'Show in holdings' : 'Hide from holdings'}</button>{full && <button onClick={archive} className="block w-full px-4 py-2 text-left text-sm hover:bg-slate-50">Archive ticker</button>}<button onClick={remove} className="block w-full px-4 py-2 text-left text-sm text-red-700 hover:bg-red-50">Remove ticker</button></div>}</div></div></header><DetailTabs value={detailTab} set={selectDetailTab} full={full} />{detailTab === 'overview' ? <><div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-3 sm:px-7"><span className="text-xs font-semibold text-slate-500">Price history · {Object.fromEntries(RANGES)[range] || range}</span><div className="flex flex-wrap items-center gap-3">{range !== '1d' && <EarningsControls prefs={forecastPrefs} update={updateForecastPrefs} />}{!full && <>{range !== '1d' && <ForecastControls prefs={forecastPrefs} update={updateForecastPrefs} />}<RangeButtons value={range} set={setRange} /></>}</div></div><div className="px-4 sm:px-7"><Chart points={chartPoints} positive={(selectedGain?.percent ?? 0) >= 0} projections={projections} projectUntil={projectUntil} logScale={forecastPrefs.log} showEarnings={forecastPrefs.earnings} showPe={forecastPrefs.pe} /></div><div className="grid gap-4 px-5 pb-7 sm:px-7 xl:grid-cols-[minmax(0,1.35fr)_minmax(300px,.65fr)]"><section><div className="mb-3 flex items-center justify-between"><h2 className="text-sm font-bold uppercase tracking-wide text-slate-500">Position & valuation</h2>{full && <div className="flex gap-2"><input aria-label="Shares" type="number" min="0" step=".01" value={shareDraft} onChange={(e) => setShareDraft(e.target.value)} className="w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm" /><button onClick={saveShares} disabled={savingTicker === ticker} className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-semibold">Save shares</button></div>}</div><div className="grid grid-cols-2 gap-3 sm:grid-cols-3"><Metric label="Market value" value={formatMoney(selected.market_value)} large /><Metric label="Average cost" value={formatMoney(selected.average_cost_per_share)} /><Metric label="Current P/E" value={selected.current_pe == null ? '—' : `${number(selected.current_pe)}x`} /><Metric label="Bear target" value={formatMoney(selected.bear_price_y3)} /><Metric label="Base target" value={formatMoney(selected.base_price_y3)} /><Metric label="Bull target" value={formatMoney(selected.bull_price_y3)} /></div></section><section className="rounded-xl border border-slate-200 bg-slate-50/60 p-4"><div className="flex justify-between"><div><h2 className="text-sm font-bold text-slate-950">Three-year outlook</h2><p className="text-[11px] text-slate-500">Annual return (CAGR) to each year-3 target</p></div><button onClick={() => setModal(true)} className="text-xs font-semibold text-blue-700">Change</button></div><div className="mt-4 space-y-4">{SCENARIOS.map((scenario) => { const cagr = selected[`${scenario.id}_cagr_y3`]; const width = Math.max(4, Math.min(100, (Number(cagr || 0) * 100 + 20) * 2)); return <div key={scenario.id}><div className="mb-1 flex justify-between text-xs"><span className="font-semibold text-slate-600">{scenario.label}</span><span><span className="font-bold">{cagr == null ? '—' : `${percent(Number(cagr) * 100)}/yr`}</span>{selected[`${scenario.id}_price_y3`] != null && <span className="ml-1 text-slate-500">to {formatMoney(selected[`${scenario.id}_price_y3`])}</span>}</span></div><div className="h-2 rounded-full bg-slate-200"><div className={`h-full rounded-full ${scenario.bar}`} style={{ width: `${width}%` }} /></div></div> })}</div><div className="mt-5 border-t border-slate-200 pt-4"><div className="text-[11px] font-semibold uppercase text-slate-500">Next earnings</div><div className="mt-1 font-semibold">{date(selected.next_earnings_date)}</div>{selected.next_earnings_eps_forecast && <div className="text-xs text-slate-500">EPS forecast {selected.next_earnings_eps_forecast}</div>}</div></section></div></> : detailTab === 'news' ? <NewsPanel ticker={ticker} entry={news?.tickers?.[ticker]} lastRunAt={news?.last_run_at} answered={newsAnswered} /> : <StockDetail key={ticker} embeddedTicker={ticker} embeddedSection={detailTab} />}</>}</main></div>
    {full && <IndexCharts history={gainHistory} range={range} loading={loadingHistory} />}
    {modal && selected && <AssumptionsModal ticker={ticker} close={() => setModal(false)} saved={refresh} />}
  </div>
}

// The S&P 500 and Nasdaq Composite (through SPY and ONEQ) over the selected period,
// with each one's change, below the holdings.
function IndexCharts({ history, range, loading }) {
  const rangeLabel = Object.fromEntries(RANGES)[range] || range
  return <section aria-label="Market indexes" className="mt-3 grid gap-3 lg:grid-cols-2">
    {INDEXES.map(([symbol, name, fund]) => {
      const points = history?.[symbol] || []
      // The change is the official one; the chart also shows extended hours.
      const change = gain(points.filter((point) => !isExtended(point)))
      const positive = (change?.percent ?? 0) >= 0
      return <div key={symbol} className="rounded-2xl border border-slate-200 bg-white px-5 py-4 shadow-sm">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <div><h2 className="font-bold text-slate-950">{name}</h2><div className="text-[11px] text-slate-500">{fund} · {rangeLabel}</div></div>
          <div className="text-right"><div className="text-lg font-bold text-slate-950">{change ? formatMoney(change.end) : '—'}</div><div className={`text-sm font-bold ${change ? positive ? 'text-emerald-600' : 'text-red-600' : 'text-slate-500'}`}>{change ? percent(change.percent, 2) : loading ? '…' : '—'}</div></div>
        </div>
        {loading && !points.length ? <div className="flex h-48 items-center justify-center text-sm text-slate-500">Loading…</div> : <Chart points={points} positive={positive} compact fill heightClass="h-48" label={`${name} over the period`} empty="No price history for this period yet." />}
      </div>
    })}
  </section>
}

// The period's gain from the transaction history (see periodGainFromHoldings):
// the summary's total and each position's own gain. Off (null) when `enabled`
// is false, as for limited users, who have no transactions.
function usePeriodGain({ rows, history, range, filter, view, sessionDay, enabled }) {
  const stockRows = useMemo(() => rows.filter((row) => !NON_SECURITIES.has(row.ticker)), [rows])
  const modes = PERFORMANCE_MODES_FOR_FILTER[filter]
  const since = useMemo(() => historyStartDate(history), [history])
  const rowTickers = useMemo(() => rows.map((row) => row.ticker).join(','), [rows])
  const [state, setState] = useState({ key: '', loading: true, error: null, trades: null, cashStart: {}, soldHistory: {} })
  const key = `${since}|${filter}|${range}|${rowTickers}`
  useEffect(() => {
    if (!enabled || !modes || !since) return undefined
    let cancelled = false
    setState({ key, loading: true, error: null, trades: null, cashStart: {}, soldHistory: {} })
    ;(async () => {
      const result = await fetchTransactionsWindow(since, modes)
      const trades = result?.trades || {}
      // Positions sold during the period still count while they were held.
      const held = new Set(rowTickers.split(','))
      const sold = Object.keys(trades).filter((ticker) => !held.has(ticker) && !NON_SECURITIES.has(ticker) && trades[ticker].some((trade) => SHARE_TRADES.has(trade.type)))
      let soldHistory = {}
      if (sold.length) {
        const prices = await fetchPriceComparison(sold, range === '1d' ? '7d' : range).catch(() => null)
        soldHistory = prices?.price_series || prices?.series || {}
        if (range === '1d') soldHistory = withPreviousClose(soldHistory, soldHistory, sessionDay || localDate())
      }
      if (!cancelled) setState({ key, loading: false, error: null, trades, cashStart: result?.cash_start || {}, soldHistory, loadedAt: Date.now() / 1000 })
    })().catch((err) => { if (!cancelled) setState({ key, loading: false, error: err.message, trades: null, cashStart: {}, soldHistory: {} }) })
    return () => { cancelled = true }
    // view: reload after holdings change (e.g. a share edit or import)
  }, [key, view]) // eslint-disable-line react-hooks/exhaustive-deps
  const ready = Boolean(modes && since && state.key === key && !state.loading && state.trades)
  const result = useMemo(() => {
    if (!ready) return null
    const soldRows = Object.keys(state.soldHistory).map((ticker) => ({ ticker, shares: 0, price: null }))
    const stocks = periodGainFromHoldings([...stockRows, ...soldRows], { ...state.soldHistory, ...history }, state.trades)
    return combinedPeriodGain(stocks, cashActivity(state.trades, state.cashStart, stocks?.startDate || since, since))
  }, [ready, stockRows, history, state.trades, state.cashStart, state.soldHistory, since])
  return { result, state, key, since, modes }
}

// Total value of the listed positions and their gain or loss over the selected
// period: for each stock and day, the shares held that day times that day's
// price move (see periodGainFromHoldings). Trades in the period come from the
// transaction history, so buying and selling is never counted as gain. Follows
// the period buttons and the holdings filter.
function HoldingsSummary({ rows, history, benchmarkPoints, benchmarkAll, beforeOpen, quotes, loadingBenchmark, range, setRange, filter, liveUpdatedAt, sessionDay, forecastPrefs, updateForecastPrefs, period }) {
  const stockRows = useMemo(() => rows.filter((row) => !NON_SECURITIES.has(row.ticker)), [rows])
  const stockValue = useMemo(() => summarizeHoldings(stockRows, history, range).totalValue, [stockRows, history, range])
  const { result, state, key, since, modes } = period
  // Today after the close, overnight or before the open: the line runs on
  // with the extended-hours samples (dashed) to "now", at the latest prices.
  const lastStamp = Math.max(0, ...(result?.series || []).map((item) => Number(item.key.split('T')[1]) || 0))
  const extendedNow = range === '1d' && lastStamp > 0 && !isRegularTime(lastStamp)
  const chartPoints = useMemo(() => oneRoundPerPoint((result?.series || []).map((point) => {
    if (point.key === '~') {
      // "Now" is the latest live update (or the page load), kept just after
      // the last sample: never before it, which would bend the line back on
      // itself once newer samples arrive, and no more than 15 minutes after
      // it, so the chart does not stretch flat into the evening. Outside the
      // regular session it is the latest trade among the quotes (the value
      // is at those prices), so tonight's overnight move shows when it
      // happened, and a weekend still ends at Friday evening's last trade.
      const lastStamp = Math.max(0, ...(result?.series || []).map((item) => Number(item.key.split('T')[1]) || 0))
      const latest = liveUpdatedAt ? liveUpdatedAt.getTime() / 1000 : state.loadedAt
      const traded = Math.max(0, ...Object.values(quotes || {}).map((quote) => (Date.parse(quote?.traded_at) / 1000) || 0))
      const now = range !== '1d' ? null
        : lastStamp && traded > lastStamp ? traded
        : lastStamp ? Math.min(Math.max(latest || 0, lastStamp + 60), lastStamp + 15 * 60) : latest
      return { date: sessionDay || localDate(), timestamp: now, close: point.value }
    }
    const [day, stamp] = point.key.split('T')
    return { date: day, timestamp: stamp ? Number(stamp) : null, close: point.value, label: range === '1d' && !stamp ? 'Prev close' : undefined, extended: range === '1d' && Boolean(stamp) && !isRegularTime(Number(stamp)) }
  })), [result, range, state.loadedAt, liveUpdatedAt, sessionDay, quotes])
  const cash = result?.cashEnd ?? null
  // The same in every range: each stock at its latest price, plus cash.
  const totalValue = stockValue + (cash || 0)
  // How far the latest prices are from the last official close, for the
  // line under Today's gain: each stock's quote against its close.
  const extendedMove = useMemo(() => {
    if (!extendedNow || !quotes) return null
    let amount = 0
    for (const row of stockRows) {
      const quote = quotes[row.ticker]
      if (Number(quote?.price) > 0 && Number(quote?.close) > 0 && Number(row.shares) > 0) amount += Number(row.shares) * (Number(quote.price) - Number(quote.close))
    }
    const official = totalValue - amount
    if (!(official > 0)) return null
    return { label: SESSION_LABELS[marketSession(new Date())] || 'Extended hours', official, amount, percent: (amount / official) * 100 }
  }, [extendedNow, quotes, stockRows, totalValue])
  // The S&P 500 with the same money: the portfolio's start value and each
  // deposit buy SPY on the same days (see depositMatchedGain).
  const benchmarkGain = useMemo(() => result?.startDate
    ? depositMatchedGain(benchmarkPoints, { startDate: result.startDate, startAmount: (result.startValue || 0) + (result.cashStart || 0), deposits: result.deposits })
    : null, [benchmarkPoints, result])
  // Forecast lines for the total: each holding's value compounds at its own
  // scenario CAGR and they are added up, so larger positions weigh more.
  // Cash and holdings without a forecast stay flat.
  const lastPoint = chartPoints.at(-1)
  const projections = useMemo(() => {
    if (!forecastPrefs.on || range === '1d' || !lastPoint) return null
    const start = Date.parse(`${String(lastPoint.date).slice(0, 10)}T00:00:00`) / 1000
    const total = Number(lastPoint.close)
    if (!(total > 0) || !Number.isFinite(start)) return null
    return SCENARIOS.map((scenario) => {
      const growing = stockRows
        .map((row) => ({ value: Number(row.shares) > 0 ? Number(row.market_value) : 0, cagr: Number(row[`${scenario.id}_cagr_y3`]) }))
        .filter((item) => item.value > 0 && Number.isFinite(item.cagr) && item.cagr > -1)
      const flat = total - growing.reduce((sum, item) => sum + item.value, 0)
      return { id: `total-${scenario.id}`, label: scenario.label, color: scenario.line, start, showRate: true, valueAt: (years) => flat + growing.reduce((sum, item) => sum + item.value * (1 + item.cagr) ** years, 0) }
    })
  }, [forecastPrefs.on, range, lastPoint, stockRows])
  const projectUntil = projections ? projections[0].start + forecastHorizon(chartPoints) : null
  // Today on a weekend or holiday is the last trading day; name it.
  const rangeLabel = range === '1d' && sessionDay && sessionDay !== localDate()
    ? new Date(`${sessionDay}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })
    : Object.fromEntries(RANGES)[range] || range
  const filterLabel = Object.fromEntries(FILTERS)[filter] || 'All'
  const loading = Boolean(modes) && (!since || (state.key === key ? state.loading : true))
  const error = state.key === key ? state.error : null
  // The headline runs to the latest prices. Before the open that is the
  // move since the last close (see beforeOpen), with the official value it
  // starts from under it; after the close, the day's gain with the part
  // since the close under it.
  const early = Boolean(beforeOpen && extendedMove)
  const late = Boolean(!early && extendedMove && result?.change != null)
  const change = result?.change ?? null
  const changePercent = result?.percent
  const shownBenchmark = early || late ? (() => { const spy = gain(benchmarkAll || []); return spy ? { percent: spy.percent } : null })() : benchmarkGain
  const tone = change == null ? 'text-slate-500' : change >= 0 ? 'text-emerald-600' : 'text-red-600'
  const note = !modes ? 'Gain / loss is not available for hidden holdings.' : error ? `Gain / loss unavailable: ${error}` : null
  return <section aria-label="Holdings summary" className="mb-3 rounded-2xl border border-slate-200 bg-white px-5 py-4 shadow-sm">
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2"><div className="flex overflow-x-auto"><RangeButtons value={range} set={setRange} /></div>{range !== '1d' && <ForecastControls prefs={forecastPrefs} update={updateForecastPrefs} />}</div>
    <div className="grid gap-x-6 gap-y-4 md:grid-cols-[230px_minmax(0,1fr)]">
    <div className="flex flex-col justify-center gap-5">
      <div><div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Total value</div><div className="text-2xl font-black text-slate-950">{formatMoney(totalValue)}</div>{cash != null && <div className="text-[11px] text-slate-500">incl. {formatMoney(cash)} cash</div>}</div>
      <div><div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">{early ? `${extendedMove.label} · since the close` : `Gain / loss · ${rangeLabel}`}</div><div className={`text-2xl font-black ${tone}`}>{!modes ? '—' : loading ? '…' : change == null ? '—' : `${change >= 0 ? '+' : ''}${formatMoney(change)}`}<span className="ml-2 whitespace-nowrap text-base font-bold">{modes && !loading && result ? percent(changePercent, 2) : ''}</span></div><div className="mt-1 text-xs text-slate-500" title={early || late ? `The S&P 500 (SPY) ${early ? 'since the same close' : 'over the same day, including after hours'}, at its last trade within its bid and ask` : 'What the same money would have made in the S&P 500 (SPY, price only): your value at the start of the period and each deposit buy SPY on the same day'}>{early || late ? 'S&P 500' : 'S&P 500, same deposits'} <span className={`font-bold ${shownBenchmark ? shownBenchmark.percent >= 0 ? 'text-emerald-600' : 'text-red-600' : ''}`}>{shownBenchmark ? percent(shownBenchmark.percent, 2) : loadingBenchmark || loading ? '…' : '—'}</span>{shownBenchmark && modes && !loading && result && Number.isFinite(changePercent) && <span title="Your gain minus the S&P 500's, in percentage points"> · you {changePercent - shownBenchmark.percent >= 0 ? '+' : '−'}{Math.abs(changePercent - shownBenchmark.percent).toFixed(2)} pts</span>}</div>{early ? <div className="mt-1 text-xs text-slate-500" title="Each stock at its last trade, kept within its bid and ask. The official day starts at the 9:30 AM New York open.">From the official close of {formatMoney(extendedMove.official)}</div> : extendedMove && <div className="mt-1 text-xs text-slate-500" title="Included in the gain and the total value above. Each stock at its last trade, kept within its bid and ask, against the official close.">At the close {result?.change != null ? `${result.change - extendedMove.amount >= 0 ? '+' : '−'}${formatMoney(Math.abs(result.change - extendedMove.amount))}` : '—'} · {extendedMove.label.toLowerCase()} <span className={`font-bold ${extendedMove.amount >= 0 ? 'text-emerald-600' : 'text-red-600'}`}>{extendedMove.amount >= 0 ? '+' : '−'}{formatMoney(Math.abs(extendedMove.amount))} ({extendedMove.percent >= 0 ? '+' : ''}{extendedMove.percent.toFixed(2)}%)</span></div>}</div>
      <div className="text-xs text-slate-500"><div>{filterLabel} · {rows.length} positions</div>{liveUpdatedAt && <div>Live · updated {liveUpdatedAt.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}</div>}{note && <div>{note}</div>}</div>
    </div>
    <div className="min-w-0">{loading ? <div className="flex h-64 items-center justify-center text-sm text-slate-500">Loading…</div> : <Chart points={chartPoints} positive={(change ?? 0) >= 0} compact fill heightClass="h-64" label="Portfolio value over the period" empty="No price history for this period." projections={projections} projectUntil={projectUntil} logScale={forecastPrefs.log} />}</div>
    </div>
  </section>
}

// Money market funds and cash entries: counted as cash, not as stocks.
// (Not USD: that is ProShares Ultra Semiconductors, a real holding.)
const NON_SECURITIES = new Set(['SPAXX', 'FDRXX', 'FZFXX', 'SPRXX', 'FCASH', 'CORE'])
const SHARE_TRADES = new Set(['buy', 'sell', 'transfer_in', 'transfer_out', 'adjustment'])

const FORECAST_PREFS_KEY = 'stock-monitor.holdings.forecast.v1'
const EARNINGS_COLOR = '#d97706'
const PE_COLOR = '#7c3aed'

// The first chart point of each calendar quarter that starts inside the
// chart, with the next quarter's start (seconds) as where its lines end.
function quarterStarts(points) {
  const days = points.map((point) => String(point.date).slice(0, 10))
  const starts = []
  for (let i = 1; i < days.length; i += 1) {
    const [year, month] = days[i].split('-').map(Number)
    const quarter = `${year}-${Math.floor((month - 1) / 3)}`
    const [prevYear, prevMonth] = days[i - 1].split('-').map(Number)
    if (quarter === `${prevYear}-${Math.floor((prevMonth - 1) / 3)}`) continue
    const nextMonth = Math.floor((month - 1) / 3) * 3 + 3
    starts.push({ index: i, end: new Date(year + Math.floor(nextMonth / 12), nextMonth % 12, 1).getTime() / 1000 })
  }
  return starts
}

// A timestamp's calendar day (YYYY-MM-DD) in this browser's time zone.
function localDay(timestamp) {
  const when = new Date(timestamp)
  return Number.isNaN(when.getTime()) ? '' : `${when.getFullYear()}-${String(when.getMonth() + 1).padStart(2, '0')}-${String(when.getDate()).padStart(2, '0')}`
}

// How far ahead forecast lines run: as far as the chart's history goes back,
// so actuals fill the left half and the forecast the right, but no further
// than the forecasts' own three years.
function forecastHorizon(points) {
  const time = (point) => Date.parse(`${String(point?.date).slice(0, 10)}T00:00:00`) / 1000
  const span = points?.length > 1 ? time(points.at(-1)) - time(points[0]) : 0
  return Number.isFinite(span) && span > 0 ? Math.min(span, 3 * YEAR_SECONDS) : YEAR_SECONDS
}

// Forecast on/off and log scale; the time window (range buttons) sets how
// far back and ahead the charts go.
function EarningsControls({ prefs, update }) {
  return <div className="flex flex-wrap items-center gap-3 text-xs">
      <label className="flex items-center gap-1.5 font-semibold text-slate-600" title="Each quarter's EPS (from SEC filings, from the day it was filed), scaled to start at the price on the chart's first day. Price above the line means the stock has risen faster than quarterly earnings."><input type="checkbox" checked={prefs.earnings} onChange={(event) => update({ earnings: event.target.checked })} /><span className="inline-block h-0.5 w-3 rounded" style={{ background: EARNINGS_COLOR }} />Earnings</label>
      <label className="flex items-center gap-1.5 font-semibold text-slate-600" title="Price over the latest quarter's EPS times 4 (right-hand axis), started at the price on the chart's first day. Ending above that start means the P/E has risen."><input type="checkbox" checked={prefs.pe} onChange={(event) => update({ pe: event.target.checked })} /><span className="inline-block h-0.5 w-3 rounded" style={{ background: PE_COLOR }} />P/E</label>
  </div>
}

function ForecastControls({ prefs, update }) {
  return <div className="flex flex-wrap items-center gap-3 text-xs">
    <label className="flex items-center gap-1.5 font-semibold text-slate-600"><input type="checkbox" checked={prefs.on} onChange={(event) => update({ on: event.target.checked })} />Forecast</label>
    <label className="flex items-center gap-1.5 font-semibold text-slate-600"><input type="checkbox" checked={prefs.log} onChange={(event) => update({ log: event.target.checked })} />Log scale</label>
  </div>
}

function RangeButtons({ value, set, compact = false }) {
  return <div className={`flex rounded-lg bg-slate-100 p-1 ${compact ? 'w-full justify-between' : ''}`}>{RANGES.map(([id, label]) => <button key={id} onClick={() => set(id)} className={`rounded-md font-bold ${compact ? 'px-1.5 py-1 text-[10px]' : 'px-3 py-1.5 text-xs'} ${value === id ? 'bg-white text-slate-950 shadow-sm' : 'text-slate-500'}`}>{label}</button>)}</div>
}
function DetailTabs({ value, set, full }) {
  return <div className="flex gap-1 overflow-x-auto border-b border-slate-200 bg-slate-50/70 px-5 pt-3 sm:px-7">{DETAIL_TABS.filter(([id]) => full || !FULL_ONLY_TABS.has(id)).map(([id, label]) => <button key={id} type="button" onClick={() => set(id)} className={`whitespace-nowrap border-b-2 px-3 py-2 text-sm font-semibold ${value === id ? 'border-blue-600 text-blue-700' : 'border-transparent text-slate-500 hover:text-slate-900'}`}>{label}</button>)}</div>
}
function Empty({ text }) { return <div className="flex min-h-40 items-center justify-center p-10 text-center text-sm text-slate-500">{text}</div> }
