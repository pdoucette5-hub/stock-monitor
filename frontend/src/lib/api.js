const API_BASE =
  import.meta.env.VITE_API_BASE ?? (import.meta.env.PROD ? '' : 'http://127.0.0.1:8000')
const GET_CACHE_TTL_MS = 10 * 60 * 1000
const getCache = new Map()
let authToken = ''
let authExpiredHandler = null

export function setAuthToken(token) {
  authToken = token || ''
  getCache.clear()
}

// Called when the server rejects the current sign-in (HTTP 401), so the app
// can sign in again instead of showing empty data.
export function onAuthExpired(handler) {
  authExpiredHandler = handler
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function request(path, options = {}) {
  let response
  if (options.method && options.method !== 'GET') {
    getCache.clear()
  }

  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      response = await fetch(`${API_BASE}${path}`, {
        headers: {
          'Content-Type': 'application/json',
          ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
          ...options.headers,
        },
        ...options,
      })
      break
    } catch (err) {
      if (attempt === 1) {
        throw new Error(
          'Could not reach the stock-monitor server. Refresh the page and try again.',
          { cause: err },
        )
      }

      await sleep(500)
    }
  }

  if (!response.ok) {
    if (response.status === 401 && authToken && authExpiredHandler) {
      authExpiredHandler()
    }
    const detail = await response.text()
    try {
      const payload = JSON.parse(detail)
      throw new Error(payload?.detail || detail || `Request failed: ${response.status}`)
    } catch (err) {
      if (err instanceof SyntaxError) {
        throw new Error(detail || `Request failed: ${response.status}`)
      }
      throw err
    }
  }

  if (response.status === 204) return null
  return response.json()
}

export function fetchAuthConfig() {
  return request('/api/auth/config')
}

// Exchange the current sign-in for the app's own long-lived session token.
export function createAuthSession() {
  return request('/api/auth/session', { method: 'POST' })
}

export function fetchAuthUser() {
  return request('/api/auth/me')
}

function cachedRequest(path, ttlMs = GET_CACHE_TTL_MS) {
  const cached = getCache.get(path)
  if (cached && Date.now() - cached.createdAt < ttlMs) {
    return cached.promise
  }

  const promise = request(path).catch((error) => {
    if (getCache.get(path)?.promise === promise) getCache.delete(path)
    throw error
  })
  getCache.set(path, { createdAt: Date.now(), promise })
  return promise
}

export function fetchPortfolioScenarios() {
  return cachedRequest('/api/portfolio')
}

export function fetchPortfolioView(forceRefresh = false) {
  const query = forceRefresh ? '?force_refresh=true' : ''
  return request(`/api/portfolio/view${query}`)
}

export function savePortfolioControls(updates, forceRefresh = false) {
  const query = forceRefresh ? '?force_refresh=true' : ''
  return request(`/api/portfolio/controls${query}`, {
    method: 'PUT',
    body: JSON.stringify({ updates }),
  })
}

export function savePortfolioShares(ticker, shares, forceRefresh = false) {
  const query = forceRefresh ? '?force_refresh=true' : ''
  return request(`/api/portfolio/shares${query}`, {
    method: 'PUT',
    body: JSON.stringify({ ticker, shares }),
  })
}

export function fetchTickersConfig() {
  return request('/api/config/tickers')
}

export function fetchTickerRegistry() {
  return cachedRequest('/api/tickers')
}

export function syncSheetTickers() {
  return request('/api/sheets/tickers/sync', {
    method: 'POST',
  })
}

export function addPortfolioTicker(ticker, shares) {
  return request('/api/tickers/portfolio', {
    method: 'PUT',
    body: JSON.stringify({ ticker, shares }),
  })
}

export function addWatchlistTicker(ticker) {
  return request('/api/tickers/watchlist', {
    method: 'PUT',
    body: JSON.stringify({ ticker }),
  })
}

export function archiveTicker(ticker) {
  return request('/api/tickers/archive', {
    method: 'PUT',
    body: JSON.stringify({ ticker }),
  })
}

export function restoreTicker(ticker, list) {
  return request('/api/tickers/restore', {
    method: 'PUT',
    body: JSON.stringify({ ticker, list }),
  })
}

export function removeTicker(ticker) {
  return request(`/api/tickers/${encodeURIComponent(String(ticker).trim().toUpperCase())}`, {
    method: 'DELETE',
  })
}

export function fetchGlobalSettings() {
  return request('/api/settings')
}

export function fetchStockScenario(ticker) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return cachedRequest(`/api/stock/${normalized}`)
}

export function fetchAccounts() {
  return cachedRequest('/api/accounts')
}

export function fetchManagementSettings() {
  return cachedRequest('/api/management')
}

export function saveManagementSettings(updates) {
  return request('/api/management', {
    method: 'PUT',
    body: JSON.stringify({ updates }),
  })
}

export function saveManualAllocation(ticker, account, shares, mode = 'track') {
  return request('/api/management/allocation', {
    method: 'PUT',
    body: JSON.stringify({
      ticker,
      account,
      shares,
      mode,
    }),
  })
}

export function importTransactions(files, accountMappings = {}, commit = false) {
  return request('/api/transactions/import', {
    method: 'POST',
    body: JSON.stringify({
      files,
      account_mappings: accountMappings,
      commit,
    }),
  })
}

// The latest after-hours, overnight or pre-market trade per ticker, against
// its last official close (empty during the regular session).
export function fetchExtendedPrices(tickers) {
  return request(`/api/prices/extended?tickers=${encodeURIComponent(tickers.join(','))}`)
}

// News on held stocks from the scheduled Claude task.
export function fetchNews() {
  return request('/api/news')
}

export function answerNewsSuggestion(ticker, suggestionId, action) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/news/${normalized}/suggestions/${encodeURIComponent(suggestionId)}`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
}

export function saveStockScenario(ticker, payload) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/stock/${normalized}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

// Share-changing trades on or after `since` (YYYY-MM-DD) for every ticker,
// limited to the given management modes ('all', or any of managed/track/excluded).
export function fetchTransactionsWindow(since, modes = ['all']) {
  const query = new URLSearchParams({ since, modes: (modes || ['all']).join(',') })
  return request(`/api/transactions/window?${query.toString()}`)
}

export function fetchTransactions(ticker) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/transactions/${normalized}`)
}

export function createTransaction(ticker, payload) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/transactions/${normalized}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateTransaction(ticker, transactionId, payload) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/transactions/${normalized}/${encodeURIComponent(transactionId)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function deleteTransaction(ticker, transactionId) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/transactions/${normalized}/${encodeURIComponent(transactionId)}`, {
    method: 'DELETE',
  })
}

export function fetchPositionSummary(ticker) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  return request(`/api/position/${normalized}`)
}

export function fetchPriceHistory(ticker, range = '3y', forceRefresh = false) {
  const normalized = encodeURIComponent(String(ticker).trim().toUpperCase())
  const query = new URLSearchParams({
    ticker: normalized,
    range,
    force_refresh: forceRefresh ? 'true' : 'false',
  })
  const path = `/api/prices/history?${query.toString()}`
  return forceRefresh ? request(path) : cachedRequest(path)
}

export function fetchPortfolioPerformance(range = '3y', accounts = [], mode = 'all', forceRefresh = false) {
  const query = new URLSearchParams({ range, mode })
  const selectedAccounts = (accounts || [])
    .map((account) => String(account).trim())
    .filter(Boolean)

  if (selectedAccounts.length > 0) {
    query.set('accounts', selectedAccounts.join(','))
  }
  if (forceRefresh) {
    query.set('force_refresh', 'true')
    query.set('_', String(Date.now()))
  }

  const path = `/api/performance/portfolio?${query.toString()}`
  return forceRefresh ? request(path) : cachedRequest(path)
}

export function fetchCompensation(range = '1y', benchmark = 'SPY', sharePct = 0.33, forceRefresh = false) {
  const query = new URLSearchParams({
    range,
    benchmark,
    share_pct: String(sharePct),
  })
  if (forceRefresh) {
    query.set('_', String(Date.now()))
  }

  const path = `/api/compensation?${query.toString()}`
  return forceRefresh ? request(path) : cachedRequest(path)
}

export function fetchPriceComparison(tickers, range = '3y', forceRefresh = false) {
  const cleaned = (tickers || [])
    .map((ticker) => String(ticker).trim().toUpperCase())
    .filter(Boolean)

  const query = new URLSearchParams({
    tickers: cleaned.join(','),
    range,
    force_refresh: forceRefresh ? 'true' : 'false',
  })

  const path = `/api/prices/compare?${query.toString()}`
  return forceRefresh ? request(path) : cachedRequest(path)
}

export function refreshIntradayPrices() {
  return request('/api/prices/intraday/refresh', { method: 'POST' })
}

export function fetchChangeLog({ ticker = '', limit = 250 } = {}) {
  const query = new URLSearchParams({
    limit: String(limit),
  })

  if (ticker) {
    query.set('ticker', String(ticker).trim().toUpperCase())
  }

  return request(`/api/events?${query.toString()}`)
}

export function fetchForecastScorecard() {
  return request('/api/forecasts')
}

export function fetchForecastHistory(ticker) {
  return cachedRequest(`/api/forecasts/${encodeURIComponent(String(ticker).trim().toUpperCase())}/history`)
}

export function fetchEpsHistory(ticker) {
  return cachedRequest(`/api/fundamentals/${encodeURIComponent(String(ticker).trim().toUpperCase())}/eps-history`)
}

export function refreshReportedFundamentals(tickers = []) {
  return request('/api/fundamentals/reported/refresh', {
    method: 'POST',
    body: JSON.stringify({ tickers }),
  })
}

export function fetchReportedFundamentals() {
  return request('/api/fundamentals/reported')
}

export function refreshEarningsCalendar(tickers = [], daysAhead = 180) {
  return request('/api/earnings-calendar/refresh', {
    method: 'POST',
    body: JSON.stringify({ tickers, days_ahead: daysAhead }),
  })
}

// Price-move push alerts (see backend/push_alerts.py).
export function fetchPushConfig(endpoint) {
  return request(`/api/push/config${endpoint ? `?endpoint=${encodeURIComponent(endpoint)}` : ''}`)
}

export function subscribePush(subscription) {
  return request('/api/push/subscribe', { method: 'POST', body: JSON.stringify(subscription) })
}

export function unsubscribePush(endpoint) {
  return request('/api/push/unsubscribe', { method: 'POST', body: JSON.stringify({ endpoint }) })
}
