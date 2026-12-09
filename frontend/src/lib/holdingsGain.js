// Price change for holdings over the selected period. Used by each row on the
// Holdings tab and by the summary at the top, so both show the same numbers.

// Change from the first close in `points` to the current price (or the last
// close when there is no current price). `amount` is per share.
export function gain(points, currentPrice) {
  const valid = (points || []).filter((point) => Number.isFinite(Number(point?.close)))
  const hasPrice = currentPrice != null && currentPrice !== '' && Number.isFinite(Number(currentPrice))
  // Need a starting close plus either a later close or the current price.
  if (valid.length < 2 && !(valid.length === 1 && hasPrice)) return null
  const start = Number(valid[0].close)
  const end = hasPrice ? Number(currentPrice) : Number(valid.at(-1).close)
  return start ? { amount: end - start, percent: ((end - start) / start) * 100, start, end } : null
}

// Like gain(), but for the 1Y range falls back to the one-year return the
// server calculated when there is not enough price history.
export function gainForRow(row, points, range) {
  const fromHistory = gain(points, row?.price)
  if (fromHistory || range !== '1y' || row?.price_return_1y == null) return fromHistory
  const returnDecimal = Number(row.price_return_1y)
  const currentPrice = Number(row.price)
  if (!Number.isFinite(returnDecimal) || !Number.isFinite(currentPrice) || returnDecimal <= -1) return null
  const priorPrice = currentPrice / (1 + returnDecimal)
  return { amount: currentPrice - priorPrice, percent: returnDecimal * 100, start: priorPrice, end: currentPrice }
}

// Totals for the rows currently listed: total market value, and the dollar
// and percent change in value of the shares held now over the period.
// Positions without enough price history for the period are counted in the
// total value but left out of the change, and reported in `missing`.
export function summarizeHoldings(rows, history, range) {
  let totalValue = 0
  let startValue = 0
  let change = 0
  let priced = 0
  const missing = []
  for (const row of rows || []) {
    const shares = Number(row?.shares)
    if (!Number.isFinite(shares) || shares <= 0) continue
    const value = Number(row.market_value)
    if (Number.isFinite(value)) totalValue += value
    const rowGain = gainForRow(row, history?.[row.ticker] || [], range)
    if (!rowGain) {
      missing.push(row.ticker)
      continue
    }
    priced += 1
    startValue += shares * rowGain.start
    change += shares * rowGain.amount
  }
  return {
    totalValue,
    change: priced ? change : null,
    percent: priced && startValue ? (change / startValue) * 100 : null,
    positions: priced + missing.length,
    priced,
    missing,
  }
}

// Holdings filter -> performance modes whose results are added together.
export const PERFORMANCE_MODES_FOR_FILTER = {
  active: ['managed', 'track'],
  managed: ['managed'],
  track: ['track'],
  excluded: ['excluded'],
  all: ['all'],
}

// Gain or loss over a period from one or more /api/performance/portfolio
// responses (one per mode), based on the transaction ledger: the change in
// capital gain (market value minus money put in) between the first and last
// day of the period. Money added or withdrawn during the period is therefore
// not counted as gain, and shares bought part-way through only count from
// when they were bought. Cash from sales and dividends counts as part of the
// portfolio until it is reinvested, so selling one stock to buy another is
// neutral and dividends count as gain. The percentage is relative to the value at the start
// plus any net money added during the period.
export function periodGainFromPerformance(payloads) {
  let change = 0
  let startValue = 0
  let netAdded = 0
  let used = 0
  let startDate = null
  let endDate = null
  for (const payload of payloads || []) {
    const series = [...(payload?.series || [])]
      .filter((point) => point?.date)
      .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))
    if (series.length < 2) continue
    const first = series[0]
    const last = series.at(-1)
    const firstGain = Number(first.capital_gain_loss ?? Number(first.market_value) - Number(first.capital_basis))
    const lastGain = Number(last.capital_gain_loss ?? Number(last.market_value) - Number(last.capital_basis))
    if (!Number.isFinite(firstGain) || !Number.isFinite(lastGain)) continue
    used += 1
    change += lastGain - firstGain
    startValue += (Number(first.market_value) || 0) + (Number(first.cash) || 0)
    netAdded += (Number(last.capital_basis) || 0) - (Number(first.capital_basis) || 0)
    startDate = !startDate || first.date < startDate ? first.date : startDate
    endDate = !endDate || last.date > endDate ? last.date : endDate
  }
  if (!used) return { change: null, percent: null, startDate: null, endDate: null }
  const base = startValue + Math.max(netAdded, 0)
  return { change, percent: base > 0 ? (change / base) * 100 : null, startDate, endDate }
}

// ---------------------------------------------------------------------------
// Gain or loss of the holdings over a period, day by day.
//
// For every stock and every step in its price history (each day, or each
// sample for Today) the gain is the shares held at that point times the price
// move to the next point. The shares held at each point are worked out from
// today's share count by undoing the trades made after that point, so a stock
// sold mid-period only counts while it was held, and a stock bought
// mid-period only counts from the price paid. Trades themselves (and so money
// added or withdrawn) are never counted as gain. Dividends are not included:
// this is the change in the value of the shares.
//
// The dollar figure is the sum of those gains. The percentage is that gain
// divided by the money at work: the value at the start plus the most extra
// money put in during the period. Positions sold
// during the period are included (pass them with shares 0) for the time they
// were held.
// ---------------------------------------------------------------------------

function pointKey(point) {
  const date = String(point?.date || '').slice(0, 10)
  const ts = Number(point?.timestamp)
  return Number.isFinite(ts) && ts > 0 ? `${date}T${String(Math.trunc(ts)).padStart(12, '0')}` : date
}

const END_KEY = '~'

// Series used for Today's gain: the previous trading day's close (from a
// daily series such as the 7D range), followed by any intraday samples taken
// today. Samples from an earlier day are ignored, so stale intraday data can
// never become the starting point. `today` is the local date (YYYY-MM-DD).
//
// intradayPriors ({ ticker: { date, close } }, from the Today response) is the
// last regular-session sample of the day before: the official close, for the
// evening before the daily history has that day's close. The daily close wins
// when both are for the same day.
export function withPreviousClose(history, dailyHistory, today, intradayPriors = {}) {
  const result = {}
  const tickers = new Set([...Object.keys(history || {}), ...Object.keys(dailyHistory || {})])
  const priors = {}
  for (const ticker of tickers) {
    const daily = (dailyHistory?.[ticker] || [])
      .filter((point) => Number.isFinite(Number(point?.close)) && String(point?.date || '').slice(0, 10) < today)
      .sort((a, b) => (String(a.date) < String(b.date) ? -1 : 1))
      .at(-1)
    const intraday = intradayPriors?.[ticker]
    const usable = intraday && Number(intraday.close) > 0 && String(intraday.date || '').slice(0, 10) < today
    priors[ticker] = usable && (!daily || String(intraday.date).slice(0, 10) > String(daily.date).slice(0, 10)) ? intraday : daily
  }
  // Every previous close is the start of Today, so they all share one date
  // (the latest). Otherwise a stock whose daily history is a day behind
  // would start the period on its own, and the start value would hold only
  // that stock.
  // With no previous close at all, the day before today stands in for it.
  const startDate = Object.values(priors).reduce((latest, prior) => {
    const date = String(prior?.date || '').slice(0, 10)
    return date > latest ? date : latest
  }, '') || dayBefore(today)
  for (const ticker of tickers) {
    const prior = priors[ticker]
    const todays = (history?.[ticker] || []).filter((point) => Number.isFinite(Number(point?.close)) && String(point?.date || '').slice(0, 10) === today)
    if (!prior) {
      // No daily close: start from its first price today, still at the start
      // of the period, so it is part of the start value.
      result[ticker] = startDate && todays.length
        ? [{ date: startDate, close: Number(todays[0].close), previous_close: true }, ...todays]
        : history?.[ticker] || []
      continue
    }
    result[ticker] = [{ date: startDate, close: Number(prior.close), previous_close: true }, ...todays]
  }
  return result
}

function addDays(isoDate, days) {
  const day = new Date(`${isoDate}T12:00:00`)
  if (Number.isNaN(day.getTime())) return isoDate
  day.setDate(day.getDate() + days)
  return localDate(day)
}

function dayBefore(isoDate) {
  return addDays(isoDate, -1)
}

// Trading sessions, New York time (as backend/extended_quotes.py): regular
// 9:30 to 4, after hours to 8, a pause, overnight from 9 PM (Sunday to
// Thursday nights) to 4 AM, then pre-market.
function newYorkClock(when) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(when).map((part) => [part.type, part.value]))
  return { weekday: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].indexOf(parts.weekday), minutes: Number(parts.hour) * 60 + Number(parts.minute), date: `${parts.year}-${parts.month}-${parts.day}` }
}

export function marketSession(when = new Date()) {
  const { weekday, minutes } = newYorkClock(when)
  const weekdayOpen = weekday < 5
  if (minutes >= 9 * 60 + 30 && minutes < 16 * 60) return weekdayOpen ? 'regular' : 'closed'
  if (minutes >= 16 * 60 && minutes < 20 * 60) return weekdayOpen ? 'after_hours' : 'closed'
  if (minutes >= 21 * 60) return [6, 0, 1, 2, 3].includes(weekday) ? 'overnight' : 'closed'
  if (minutes < 4 * 60) return weekdayOpen ? 'overnight' : 'closed'
  if (minutes >= 4 * 60 && minutes < 9 * 60 + 30) return weekdayOpen ? 'pre_market' : 'closed'
  return 'closed'
}

// A sample time inside the regular session, 9:30 to 4:00 inclusive (the
// closing sample is stamped 4:00).
export function isRegularTime(seconds) {
  if (!(Number(seconds) > 0)) return false
  const { weekday, minutes } = newYorkClock(new Date(Number(seconds) * 1000))
  return weekday < 5 && minutes >= 9 * 60 + 30 && minutes <= 16 * 60
}

export const SESSION_LABELS = { after_hours: 'After hours', overnight: 'Overnight', pre_market: 'Pre-market' }

// The trading day a moment belongs to: from 8 PM New York time it is the next
// weekday's (its overnight session starts at 9), as the server dates samples.
export function tradingDate(now = new Date()) {
  const { minutes, date } = newYorkClock(now)
  let day = date
  if (minutes >= 20 * 60) day = addDays(day, 1)
  while ([0, 6].includes(new Date(`${day}T12:00:00`).getDay())) day = addDays(day, 1)
  return day
}

// An after-hours, overnight or pre-market sample (the server marks them).
export function isExtended(point) {
  return Boolean(point?.session && point.session !== 'regular')
}

// A row's gain for Today once the regular session is over: from the
// period's start (the previous close) to the latest trustworthy price. After
// the close that is the after-hours quote; before the open it is the move
// since the last close. Thin quotes (spread over 1%) leave the official gain.
export function latestRowGain(official, quote, beforeOpen) {
  if (!quote?.liquid || !(Number(quote.price) > 0)) return official
  const price = Number(quote.price)
  if (beforeOpen) {
    const close = Number(quote.close)
    return close > 0 ? { amount: price - close, percent: ((price - close) / close) * 100, start: close, end: price } : official
  }
  if (!official || !(official.start > 0)) return official
  return { amount: price - official.start, percent: ((price - official.start) / official.start) * 100, start: official.start, end: price }
}

export function localDate(now = new Date()) {
  const pad = (value) => String(value).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

// The trading day Today shows: the latest date in the history, up to today.
// On a weekend or holiday that is the last day the market was open, so Today
// shows that day's gain instead of nothing.
export function latestSessionDate(history, today = tradingDate()) {
  let latest = null
  for (const points of Object.values(history || {})) {
    for (const point of points || []) {
      const date = String(point?.date || '').slice(0, 10)
      if (date && date <= today && (!latest || date > latest)) latest = date
    }
  }
  return latest || today
}

// The period's first day: the first date most stocks' histories share (the
// earlier one on a tie). Not simply the earliest: a stock sold long ago has
// no recent prices, so its window starts earlier (e.g. Dec 1 when the others
// start Dec 8), and starting there would leave every other stock out of the
// value at the start. A stock listed during the period starts later and
// joins when its prices begin.
export function historyStartDate(history) {
  const counts = new Map()
  for (const points of Object.values(history || {})) {
    let first = null
    for (const point of points || []) {
      const date = String(point?.date || '').slice(0, 10)
      if (date && (!first || date < first)) first = date
    }
    if (first) counts.set(first, (counts.get(first) || 0) + 1)
  }
  let start = null
  for (const [date, count] of counts) {
    if (!start || count > counts.get(start) || (count === counts.get(start) && date < start)) start = date
  }
  return start
}

function signedShares(trade) {
  const shares = Math.abs(Number(trade?.shares) || 0)
  const type = String(trade?.type || '').toLowerCase()
  if (type === 'sell' || type === 'transfer_out') return -shares
  if (type === 'buy' || type === 'transfer_in' || type === 'adjustment') return shares
  return 0
}

// rows: holdings with `ticker`, `shares` (held now) and `price` (current).
// history: { ticker: [{ date, close, timestamp? }] } for the period.
// trades: { ticker: [{ date, type, shares, price_per_share }] } on or after the
//   period's first date (from /api/transactions/window).
export function periodGainFromHoldings(rows, history, trades) {
  // Decided by the stocks held now; sold stocks' windows can be out of date.
  const heldNow = (rows || []).filter((row) => Number(row?.shares) > 0 && history?.[row.ticker])
  const periodStart = historyStartDate(Object.fromEntries(heldNow.map((row) => [row.ticker, history[row.ticker]]))) || historyStartDate(history)
  const tickers = []
  const allKeys = new Set()
  const missing = []
  for (const row of rows || []) {
    const ticker = row?.ticker
    const sharesNow = Number(row?.shares)
    const tickerTrades = trades?.[ticker] || []
    if (!ticker || ((!Number.isFinite(sharesNow) || sharesNow <= 0) && !tickerTrades.length)) continue
    const points = (history?.[ticker] || [])
      .filter((point) => Number.isFinite(Number(point?.close)) && Number(point.close) > 0 && point?.date)
      // Prices before the period's start (a sold stock's older window) are left out.
      .filter((point) => !periodStart || String(point.date).slice(0, 10) >= periodStart)
      .map((point) => ({ key: pointKey(point), close: Number(point.close) }))
      .sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0))
    if (!points.length) {
      if (sharesNow > 0 || tickerTrades.length) missing.push(ticker)
      continue
    }
    const price = Number(row.price)
    if (Number.isFinite(price) && price > 0) points.push({ key: END_KEY, close: price })
    if (points.length < 2) {
      if (sharesNow > 0) missing.push(ticker)
      continue
    }
    points.forEach((point) => allKeys.add(point.key))
    tickers.push({ ticker, sharesNow: Number.isFinite(sharesNow) ? Math.max(sharesNow, 0) : 0, points, trades: tickerTrades })
  }
  const keys = [...allKeys].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))
  const startWindowEnd = addDays(keys[0]?.slice(0, 10) || '', 4)
  if (keys.length < 2 || !tickers.length) {
    return { change: null, percent: null, startDate: null, endDate: null, priced: 0, missing }
  }

  const steps = keys.slice(1).map(() => ({ gain: 0, base: 0 }))
  // Value of the shares held at each key, for the summary chart.
  const values = new Array(keys.length).fill(0)
  let startValue = 0
  const byTicker = {}
  for (const item of tickers) {
    // Closing price at each key, carrying the last close forward. Stocks'
    // histories can start a day or two apart (each is cut back from its own
    // latest price), so a stock whose prices begin within a few days of the
    // period's start counts as held from the start at its first price. That
    // adds no gain; without it the start value holds only the earliest stock.
    const startsWithPeriod = item.points[0].key.slice(0, 10) <= startWindowEnd
    const closes = []
    let j = -1
    for (const key of keys) {
      while (j + 1 < item.points.length && item.points[j + 1].key <= key) j += 1
      closes.push(j >= 0 ? item.points[j].close : startsWithPeriod ? item.points[0].close : null)
    }
    // Trades go in the step that ends on or after their date. Trades dated on
    // or before the first point happened before the period started.
    const tradesByStep = keys.slice(1).map(() => [])
    for (const trade of item.trades) {
      const date = String(trade?.date || '').slice(0, 10)
      const delta = signedShares(trade)
      if (!date || !delta) continue
      const step = keys.findIndex((key, index) => index > 0 && keys[index - 1] < date && date <= key)
      if (step > 0) tradesByStep[step - 1].push({ delta, price: Number(trade?.price_per_share), cash: trade?.cash == null || trade.cash === '' ? null : Number(trade.cash) })
    }
    // Shares held at each key: today's shares minus later trades.
    const held = new Array(keys.length).fill(0)
    let shares = item.sharesNow
    held[keys.length - 1] = shares
    for (let i = keys.length - 2; i >= 0; i -= 1) {
      for (const trade of tradesByStep[i]) shares -= trade.delta
      held[i] = Math.max(shares, 0)
    }
    // Value on the first day of the period. A stock whose prices only begin
    // later is left out, like its gain before then (matches Performance).
    if (closes[0] != null) startValue += held[0] * closes[0]
    let tickerGain = 0
    for (let i = 0; i < steps.length; i += 1) {
      const start = closes[i]
      const end = closes[i + 1]
      if (start == null || end == null) continue
      let gain = held[i] * (end - start)
      let base = held[i] * start
      for (const trade of tradesByStep[i]) {
        // What the trade actually cost (or brought in), from Fidelity's amount
        // including fees when available; otherwise shares x price.
        const perShare = Number.isFinite(trade.price) && trade.price > 0 ? trade.price : end
        const amount = Number.isFinite(trade.cash) && trade.cash !== 0 ? -trade.cash : trade.delta * perShare
        gain += trade.delta * end - amount
        if (trade.delta > 0) base += amount
      }
      steps[i].gain += gain
      steps[i].base += base
      tickerGain += gain
    }
    byTicker[item.ticker] = tickerGain
    closes.forEach((close, index) => { if (close != null) values[index] += held[index] * close })
  }

  // Percent = gain / money at work: the value held at the start plus the most
  // extra money that was put in at any point in the period (buys minus sale
  // proceeds, running total, sales on a day counted before that day's buys).
  // Selling one stock to buy another adds nothing, and the result always has
  // the same sign as the dollar gain.
  const change = steps.reduce((sum, step) => sum + step.gain, 0)
  const flows = []
  for (const item of tickers) {
    for (const trade of item.trades) {
      const date = String(trade?.date || '').slice(0, 10)
      const delta = signedShares(trade)
      const price = Number(trade?.price_per_share)
      if (!delta || !(date > keys[0].slice(0, 10)) || !Number.isFinite(price) || price <= 0) continue
      flows.push({ date, amount: delta * price })
    }
  }
  flows.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.amount - b.amount))
  let running = 0
  let peak = 0
  for (const flow of flows) {
    running += flow.amount
    peak = Math.max(peak, running)
  }
  const invested = startValue + peak
  const firstKey = keys[0]
  // Running total of the gain at each key, for the summary chart.
  let gainSoFar = 0
  const series = keys.map((key, index) => {
    if (index > 0) gainSoFar += steps[index - 1].gain
    return { key, gain: gainSoFar, value: values[index] }
  })
  return {
    change,
    percent: invested > 0 ? (change / invested) * 100 : null,
    invested,
    startValue,
    startDate: firstKey.slice(0, 10),
    endDate: keys.filter((key) => key !== END_KEY).at(-1)?.slice(0, 10) || null,
    priced: tickers.length,
    missing,
    byTicker,
    series,
  }
}

// Cash and dividends over a period, from /api/transactions/window.
//
// Uninvested cash is part of the portfolio: sale proceeds and dividends add
// to it, buys spend it, and a buy costing more than the account's cash was
// paid with new money from outside. Dividends (and interest on the money
// market fund) count as gain. Returns the cash at the start and end, the
// dividends received, and the new money added during the period.
const TRANSFER_TYPES = new Set(['transfer_in', 'adjustment', 'transfer_out'])

//
// cashStart is the balance at the end of `balancesAt` (the window's `since`),
// which can be a few days before the period's startDate: the cash trades in
// between are applied first, so the balance at the start, and so the ending
// cash, are right whatever day the period starts.
export function cashActivity(trades, cashStart, startDate, balancesAt = startDate) {
  const balances = { ...(cashStart || {}) }
  const catchUp = []
  for (const entries of Object.values(trades || {})) {
    for (const trade of entries || []) {
      const date = String(trade?.date || '').slice(0, 10)
      const cash = Number(trade?.cash)
      if (!date || date <= balancesAt || date > startDate || TRANSFER_TYPES.has(String(trade?.type || '').toLowerCase())) continue
      if (Number.isFinite(cash) && cash !== 0) catchUp.push({ date, cash, account: trade.account || '' })
    }
  }
  catchUp.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : (a.cash < 0) - (b.cash < 0)))
  for (const event of catchUp) balances[event.account] = Math.max((Number(balances[event.account]) || 0) + event.cash, 0)
  const start = Object.values(balances).reduce((sum, value) => sum + (Number(value) || 0), 0)
  const events = []
  // Shares moved in from outside (e.g. a rollover) are money put in at their
  // value that day, and shares moved out are money taken out; no cash moves.
  // Same rule as the Matthew tracker's capital base.
  const transfers = []
  for (const entries of Object.values(trades || {})) {
    for (const trade of entries || []) {
      const date = String(trade?.date || '').slice(0, 10)
      const type = String(trade?.type || '').toLowerCase()
      // Proceeds of shares the ledger never shows coming in (rolled over into
      // the account): money from outside, like the Matthew tracker counts it.
      const unrecorded = Number(trade?.unrecorded_cash)
      if (type === 'sell' && unrecorded > 0 && date && date > startDate) transfers.push({ date, amount: unrecorded })
      if (TRANSFER_TYPES.has(type)) {
        const value = Math.abs(Number(trade?.shares) || 0) * (Number(trade?.price_per_share) || 0)
        if (date && date > startDate && value > 0) transfers.push({ date, amount: type === 'transfer_out' ? -value : value })
        continue
      }
      const cash = Number(trade?.cash)
      // Never before the balance date: cashStart already includes those.
      if (!date || date <= startDate || date <= balancesAt || !Number.isFinite(cash) || cash === 0) continue
      events.push({ date, cash, account: trade.account || '', income: trade.type === 'dividend' || trade.type === 'interest' })
    }
  }
  // Within a day, money comes in before it is spent.
  events.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : (a.cash < 0) - (b.cash < 0)))
  let dividends = 0
  let newMoney = 0
  const income = []
  // Each day's new money, for the deposit-matched S&P 500 comparison.
  const deposits = []
  // Total cash after each day's events, for the summary chart.
  const cashByDate = []
  for (const event of events) {
    if (event.income) {
      dividends += event.cash
      income.push({ date: event.date, cash: event.cash })
    }
    const balance = (Number(balances[event.account]) || 0) + event.cash
    if (balance < 0) {
      newMoney -= balance
      if (deposits.at(-1)?.date === event.date) deposits.at(-1).amount -= balance
      else deposits.push({ date: event.date, amount: -balance })
    }
    balances[event.account] = Math.max(balance, 0)
    const total = Object.values(balances).reduce((sum, value) => sum + (Number(value) || 0), 0)
    if (cashByDate.at(-1)?.date === event.date) cashByDate.at(-1).total = total
    else cashByDate.push({ date: event.date, total })
  }
  for (const transfer of transfers) {
    newMoney += transfer.amount
    const sameDay = deposits.find((deposit) => deposit.date === transfer.date)
    if (sameDay) sameDay.amount += transfer.amount
    else deposits.push({ ...transfer })
  }
  deposits.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))
  const end = Object.values(balances).reduce((sum, value) => sum + (Number(value) || 0), 0)
  return { start, end, dividends, newMoney, deposits, income, cashByDate }
}

// Whole-portfolio gain for the period: price moves on the shares held each
// day (from periodGainFromHoldings) plus dividends. The percentage is that
// gain divided by the money at work: stocks and cash at the start plus new
// money added from outside during the period.
export function combinedPeriodGain(stocks, cash) {
  if (!stocks || stocks.change == null) return stocks
  const change = stocks.change + (cash?.dividends || 0)
  const invested = (stocks.startValue || 0) + (cash?.start || 0) + (cash?.newMoney || 0)
  return {
    ...stocks,
    priceChange: stocks.change,
    dividends: cash?.dividends || 0,
    change,
    percent: invested > 0 ? (change / invested) * 100 : null,
    invested,
    cashStart: cash?.start || 0,
    cashEnd: cash?.end || 0,
    newMoney: cash?.newMoney || 0,
    deposits: cash?.deposits || [],
    series: gainSeries(stocks.series, cash),
  }
}

// The gain and the value (shares plus cash) at each point of the period.
// Gain: price moves so far plus dividends received so far. Value: the shares
// held times that day's price, plus the cash on hand that day. The last point
// includes every dividend and the final cash, so it matches the headline gain
// and the total value.
function gainSeries(points, cash) {
  if (!points?.length) return []
  const income = [...(cash?.income || [])].sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))
  const cashByDate = cash?.cashByDate || []
  let incomeIndex = 0
  let received = 0
  let cashIndex = 0
  let cashNow = cash?.start || 0
  return points.map((point, position) => {
    const last = position === points.length - 1
    const date = point.key === END_KEY ? null : point.key.slice(0, 10)
    while (incomeIndex < income.length && (last || income[incomeIndex].date <= date)) {
      received += income[incomeIndex].cash
      incomeIndex += 1
    }
    while (cashIndex < cashByDate.length && (last || cashByDate[cashIndex].date <= date)) {
      cashNow = cashByDate[cashIndex].total
      cashIndex += 1
    }
    return { key: point.key, gain: point.gain + received, value: (point.value || 0) + cashNow }
  })
}

// Stocks plus uninvested cash for one Performance series point.
export function seriesValue(point) {
  return Number(point?.market_value ?? 0) + Number(point?.cash ?? 0)
}

// Gain over the selected range, by the same rule as the Holdings summary:
// change in (value + cash - money put in) between the first and last day, i.e.
// price moves and dividends; new money is not gain. Percent is of the value
// and cash at the start plus any new money added during the range.
export function periodGainFromSeries(series) {
  const points = (series || []).filter((point) => point && point.date)
  if (points.length < 2) return null
  const first = points[0]
  const last = points[points.length - 1]
  const capital = (point) => Number(point.capital_basis ?? point.cost_basis ?? 0)
  const gainOf = (point) => Number(point.capital_gain_loss ?? (seriesValue(point) - capital(point)))
  // period_gain is the server's day-by-day gain (price moves on the shares held
  // each day, trades excluded, plus dividends); fall back to the change in
  // overall gain for older responses.
  const change = last.period_gain != null && first.period_gain != null
    ? Number(last.period_gain) - Number(first.period_gain)
    : gainOf(last) - gainOf(first)
  // Same rule as the Holdings summary: value and cash on the first day plus
  // new money from outside (buys the account's cash could not cover).
  const newMoney = last.new_money != null && first.new_money != null
    ? Number(last.new_money) - Number(first.new_money)
    : Math.max(capital(last) - capital(first), 0)
  const invested = seriesValue(first) + newMoney
  return { change, percent: invested > 0 ? (change / invested) * 100 : null, startDate: first.date }
}

// What the same money would have made in a benchmark (the S&P 500 through
// SPY, price only): the portfolio's value at the start buys the benchmark on
// the first day, and each deposit of new money buys it on the day it came in.
// Gain and percent use the same base as the portfolio (start value plus new
// money), so the two percentages compare directly.
export function depositMatchedGain(points, { startDate, startAmount = 0, deposits = [] } = {}) {
  const closes = (points || [])
    .map((point) => ({ date: String(point?.date || '').slice(0, 10), close: Number(point?.close) }))
    .filter((point) => point.date && point.close > 0)
  if (closes.length < 2 || !startDate) return null
  // The close on the day, or the last one before it (a weekend or holiday);
  // before the first close, the first close.
  const closeOn = (date) => {
    let found = null
    for (const point of closes) {
      if (point.date > date) break
      found = point
    }
    return (found || closes[0]).close
  }
  let shares = 0
  let invested = 0
  // A negative amount (shares moved out) sells the benchmark the same day.
  const buy = (date, amount) => {
    if (!amount) return
    shares = Math.max(shares + amount / closeOn(date), 0)
    invested = Math.max(invested + amount, 0)
  }
  buy(startDate, Number(startAmount) || 0)
  for (const deposit of deposits || []) buy(String(deposit.date).slice(0, 10), Number(deposit.amount))
  if (!(invested > 0)) return null
  const end = shares * closes.at(-1).close
  const change = end - invested
  return { change, percent: (change / invested) * 100, invested, end }
}
