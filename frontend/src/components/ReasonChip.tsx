const FAILED = ['page_load_failed', 'apply_button_missing', 'upload_failed', 'validation_error', 'site_blocked_automation', 'login_failed', 'session_expired', 'timeout',
  'no_confirmation', 'too_many_steps', 'company_site_problem', 'unexpected_error', 'form_not_opened']
const REVIEW = ['captcha', 'otp_required', 'email_verification_required', 'gmail_not_connected', 'missing_required_answer', 'missing_profile_fact',
  'account_creation_disabled', 'form_too_long', 'unclear_form', 'needs_manual_finish']

type Tone = { icon: string; cls: string; word: string }
function tone(code: string): Tone {
  if (code === 'applied') return { icon: '✓', word: 'applied', cls: 'bg-emerald-100 text-emerald-900' }
  if (FAILED.includes(code)) return { icon: '✕', word: 'failed', cls: 'bg-red-100 text-red-800' }
  if (REVIEW.includes(code)) return { icon: '!', word: 'needs you', cls: 'bg-amber-100 text-amber-900' }
  if (code === 'queued_for_apply') return { icon: '…', word: 'waiting', cls: 'bg-sky-100 text-sky-800' }
  return { icon: '–', word: 'skipped', cls: 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-200' }
}

/** A coloured reason chip. Colour is never the only signal: every chip also has an icon and its label, and a screen-reader word. */
export default function ReasonChip({ code, label }: { code: string; label: string }) {
  const t = tone(code || 'unknown')
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold ${t.cls}`} data-code={code}>
      <span aria-hidden>{t.icon}</span><span className="sr-only">{t.word}: </span>{label}
    </span>
  )
}
