import { useEffect, useState } from 'react'
import { fetchPushConfig, subscribePush, unsubscribePush } from '../lib/api'

const buttonClass = 'rounded-md border border-slate-200 px-2.5 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-60 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white'

// Why this browser can't get alerts, or '' when it can.
function unsupportedReason() {
  if ('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window) return ''
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  if (!ios) return "This browser can't receive push alerts. Try Chrome, Edge, Firefox or Safari."
  // iPhone and iPad allow push only in the app added to the home screen
  // (iOS 16.4 and later).
  if (!navigator.standalone) return 'On iPhone, alerts work only in the installed app: tap Share → Add to Home Screen, then open Stocks from the home screen and turn on alerts there.'
  return 'Alerts need iOS 16.4 or later. Update in Settings → General → Software Update, then reopen the app.'
}

// The service worker, or an error if it hasn't started within a few seconds.
function serviceWorker() {
  return Promise.race([
    navigator.serviceWorker.ready,
    new Promise((_, reject) => setTimeout(() => reject(new Error("The app's alert service didn't start. Close the app completely and reopen it.")), 8000)),
  ])
}

function keyBytes(base64) {
  const padded = (base64 + '='.repeat((4 - (base64.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/')
  return Uint8Array.from(atob(padded), (char) => char.charCodeAt(0))
}

// Turns push alerts for big price moves in the managed holdings on or off
// for this browser or installed app.
export default function PriceAlertsButton() {
  const [on, setOn] = useState(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  const reason = unsupportedReason()

  useEffect(() => {
    if (reason) return undefined
    let cancelled = false
    serviceWorker()
      .then((registration) => registration.pushManager.getSubscription())
      .then(async (subscription) => {
        if (!subscription) return false
        // Off if the server no longer has it (for example after it expired).
        const config = await fetchPushConfig(subscription.endpoint)
        return config.subscribed
      })
      .then((value) => { if (!cancelled) setOn(value) })
      .catch(() => { if (!cancelled) setOn(false) })
    return () => { cancelled = true }
  }, [reason])

  useEffect(() => {
    if (!message) return undefined
    const timer = setTimeout(() => setMessage(''), 6000)
    return () => clearTimeout(timer)
  }, [message])

  const status = message && <span role="status" className="absolute right-0 top-11 z-30 w-64 rounded-lg bg-slate-900 px-3 py-2 text-xs text-white shadow-lg">{message}</span>

  if (reason) {
    return <span className="relative">
      <button type="button" className={buttonClass} onClick={() => setMessage(reason)} title="Price alerts aren't available here">Alerts</button>
      {status}
    </span>
  }

  const toggle = async () => {
    setBusy(true); setMessage('')
    try {
      const registration = await serviceWorker()
      const existing = await registration.pushManager.getSubscription()
      if (on) {
        if (existing) {
          await unsubscribePush(existing.endpoint)
          await existing.unsubscribe()
        }
        setOn(false); setMessage('Price alerts off')
        return
      }
      const permission = await Notification.requestPermission()
      if (permission !== 'granted') {
        setMessage('Notifications are blocked. Allow them in your browser or phone settings, then try again.')
        return
      }
      const config = await fetchPushConfig()
      const subscription = existing || await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(config.public_key) })
      const result = await subscribePush(subscription.toJSON())
      setOn(true)
      setMessage(result.sent ? `Alerts on: a test alert is on its way. You'll get one when a holding moves ${config.step_pct}%+.` : 'Alerts on, but the test alert did not send.')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Could not change price alerts')
    } finally {
      setBusy(false)
    }
  }

  return <span className="relative">
    <button type="button" onClick={toggle} disabled={busy} className={`${buttonClass} ${on ? 'border-emerald-300 text-emerald-700 dark:border-emerald-700 dark:text-emerald-300' : ''}`} aria-pressed={Boolean(on)} title={on ? 'Turn off price alerts' : 'Get an alert when a holding moves 5% or more'}>
      {on ? 'Alerts on' : 'Alerts'}
    </button>
    {status}
  </span>
}
