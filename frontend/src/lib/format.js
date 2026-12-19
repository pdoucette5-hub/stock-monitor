export function formatMoney(value) {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(Number(value))
}

/** A gain or loss in whole dollars with its sign: +$1,234, -$56, $0. */
export function formatSignedDollars(value) {
  if (value == null || !Number.isFinite(Number(value))) return '—'
  const rounded = Math.round(Number(value))
  const sign = rounded > 0 ? '+' : rounded < 0 ? '-' : ''
  return `${sign}$${Math.abs(rounded).toLocaleString('en-US')}`
}

export function formatNum(value) {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

/** Streamlit stores CAGR as decimal; display as percent (e.g. 0.15 → 15.00%). */
export function formatCagrDecimal(value) {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return `${(Number(value) * 100).toFixed(2)}%`
}

export function formatWeightDecimal(value) {
  if (value == null || Number.isNaN(Number(value))) return '—'
  return `${(Number(value) * 100).toFixed(2)}%`
}
