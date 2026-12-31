# Verification emails: links and one-time codes

Many company sites send a **link to click** or a **code to type** after you sign up or sign in. The agent can read that email by itself and carry on.

## What it does and never does
* Finds the newest email **received after the action that made the site send it** (a code from earlier is never used), preferring mail from the site's own domain / company.
  Spam and Promotions are searched too. If the site was told to resend, only the newer mail counts.
* **Code:** typed into the code box (one box, or one box per digit) and confirmed. **Link:** opened in a new tab of the same browser; the application continues from there.
  A link is only opened if it belongs to the site (or its known applicant-tracking / sign-in hosts), or the mail clearly came from the site.
* **Read-only.** It never sends, deletes, moves, archives or marks an email. Only the part of a mail that looks like a code or a verification link is used; **email bodies,
  codes and links are never written to a log**, and the AI model never sees a code.
* Codes are found with plain pattern matching first (no AI call). Only if that fails, a redacted snippet (no addresses, no links) may be sent to the AI, and that call
  counts toward its budget. A code the AI returns is accepted only if it really appears in the email.
* If the mailbox is not connected, or nothing arrives within `agent_apply.mail_wait_seconds` (120), the job stops as **needs review** with a notification that has the job link.
  It never guesses a code. **CAPTCHAs are never solved or bypassed.**

## Two ways to connect (per user: Edit user -> Company sites)
1. **Connect Gmail (default, no password stored).** A window opens; you sign in to Gmail yourself. Only the browser session is saved
   (`<user folder>/gmail_state.json`, private). If Google signs it out, the page says **Session expired: connect again**.
2. **Google app password over IMAP (more reliable).** In your Google account turn on 2-Step Verification, switch IMAP on in Gmail, create an **App password**
   (16 letters; this is NOT your Gmail password), then put the Gmail address and that code on the Edit-user page, or in `share/.env` (`GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`).
   Uses only Python's standard library; folders are opened read-only and messages fetched without marking them read.

The **Test Gmail** button reads the newest email of the last day and shows only its subject and sender.
The official Gmail API with OAuth is **not** implemented: it needs an OAuth app registered with Google. Say so if you want it.

## Where the values live (first hit wins)
real environment variable > `config/profiles/<name>/.env` (this user, private) > `share/.env` > default. `share/.env.example` explains every line in plain language.
