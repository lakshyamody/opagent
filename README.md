# Pigeon live agent

Runs all the time on your Mac and works both LinkedIn accounts (Lakshya and Thea) every 90 seconds, instead of once an hour.

## What it does on its own

| Job | When | What goes out |
|---|---|---|
| Openers | new connections checked every 20 min, 9am–9pm IST | your opener word for word; Claude reads their website first and skips anyone who isn't a D2C brand (max 20 a day per account) |
| Replies | within ~90 s of a reply | a short answer in your voice; money beyond the two plans, legal, investors and deal changes come to you instead |
| Lists | the moment someone asks | they get a reply right away; the list is built (their site, Reddit search, your demo-list rules, best 15) and sent with your list message and the xlsx about 30 min later. People already owed a list are picked up on the first run |
| Reply alerts | within ~90 s of a reply | a push to your phone with who replied and what happened |
| Call booking | within ~90 s of someone asking for a call | your call-link message with Aman's Calendly, once per thread |
| New bookings | when Calendly gets one | push with the person and IST time |
| Call reminders | about 2 hours before each call | your reminder text, on LinkedIn in their thread, or by email if there's no thread |
| No-reply follow-ups | scanned 10:40 and 17:40 IST, sent one at a time 9am–9pm IST | FU1 to FU5, word for word, 2 days apart, stops the moment they reply |
| Won → invoice + agreement | within ~90 s of someone agreeing to pay | invoice PDF + agreement PDF by email (off until you fill billing, see below) |
| Demo lists | when a raw list lands in `~/Pigeon/demolists/inbox` | Claude builds it with your demo-list process into `review/`; you move it to `approved/`; it goes out with your list message and the file |
| Client runs (Kestrel) | daily at 10:15 IST | one Kestrel session per client, a row in `~/Pigeon/trackers/<client>.csv` |
| Mon/Sat updates | 10:00 IST | client report email per client + team update (wins, issues, replies that needed you) |
| Weekly lessons | Sunday 20:30 IST | `~/Pigeon/learning/<date>.md`: ICP fit, funnel mistakes, suggested changes. It never changes a template itself |

Replies are automatic (`jobs.auto_reply`), except the ones it flags to you. The plain-yes template is wired but off (`jobs.plain_yes`), since lists now go out on their own.

Never messaged by the agent: everyone in `do_not_contact` in config.json, anyone whose headline says SLP / speech therapy / speech-language, anyone who said no or stop.

It stops an account for 12 hours at the first 429, 999, 403, checkpoint or login wall, and tells you. It never deletes or unsends anything, never books, cancels or reschedules in Calendly, and never sends a connection request.

## Install (once, about 10 minutes)

```bash
cd ~/Downloads && git clone https://github.com/lakshyamody/opagent ~/pigeon-live && bash ~/pigeon-live/install.sh
```

Then:

1. **Sign in to LinkedIn** in the two Chrome windows it opens: Lakshya in the first, Thea in the second. They are separate Chrome profiles, so your normal Chrome and the Claude app browser aren't touched. Keep both windows open (minimised is fine).
2. **Fill in `~/.pigeon-live/config.json`** (`pigeon config` opens it):
   - `calendly.token`: Aman's Calendly → Integrations → API & Webhooks → Personal access token. Needed for bookings and reminders.
   - `gmail.address` + `gmail.app_password`: the Gmail that sends invoices, reminders by email and reports. App password: Google Account → Security → 2-Step Verification → App passwords.
   - `ntfy_topic`: install the free **ntfy** app on your phone, subscribe to a long random topic name (e.g. `pigeon-lakshya-7f3k9q`), put the same name here. Without it you only get Mac notifications.
3. **Sign in to Claude Code once**: run `claude` in Terminal and log in. The agent uses it to read replies, build demo lists and write reports.
4. **Dry run**: open a new Terminal tab and run `pigeon test`. It reads both inboxes and logs what it would send, sending nothing.
5. **Go live**: `pigeon start`. It starts again by itself after a crash or a restart.

`pigeon dashboard` (live view at http://127.0.0.1:8787) · `pigeon status` · `pigeon logs` · `pigeon stop` · `pigeon restart`

## Turning on invoices and the agreement

In `config.json` → `billing`, fill `entity`, `address`, `tax_id` (GSTIN if you have one), `tax_rate` (0.18 for 18% GST, 0 if none), `currency`, `payment` (how to pay: UPI, bank or a payment link), then read `~/.pigeon-live/app/templates/agreement.md`. When you're happy with it, set `agreement_approved: true` and `jobs.won_docs: true`, then `pigeon restart`. The email goes to the address they gave in the thread or on Calendly; if there's none, you get a push instead.

## Kestrel client runs

Install Kestrel and set up each client's Reddit profiles first, and run `kestrel agent doctor <id>` on each new account (Kestrel has only been tested against a mock of Reddit). Then list the clients in `config.json` → `kestrel.clients` (`name`, the Kestrel `tag` on their profiles, `mode`, `minutes`, `report_email`) and set `jobs.kestrel: true`. Clients are on posts and comments only since Nov 24, so keep `mode` on `find` unless you mean to send DMs.

## The Mac has to stay awake

The agent keeps the Mac from idle-sleeping while it runs, but closing the lid on battery still sleeps it. Leave it plugged in with the lid open, or plugged into a display.

## Running next to the hourly cloud tasks

Every send checks the thread first (call link already there? reminder already there? did they reply since the scan?), so the agent and the hourly tasks can't double up on the same message. Once it's been running cleanly for a day, the hourly tasks can go back to read-only.

## Files

- `~/.pigeon-live/` app, Python environment, Chrome profiles, `config.json`
- `~/Pigeon/` logs, `pigeon.db` (what was sent and seen), reports, trackers, demo lists, won clients, lessons

## Demo lists with Kestrel's reddit-leads

`"list_source": "leads"` builds every demo list the way Kestrel does (npmiaman/kestrel): Aman's reddit-leads skill
(`pigeon/leads/skill`, with its scripts in `pigeon/leads/scripts`, unchanged from Kestrel) finds the people, reading
Reddit only through Pigeon's reader on the VM over ssh, and writes `<brand>demolist.xlsx`. Lakshya's demo-list process
(`prompts/demolists_process.md`) then turns that raw sheet into `<Brand> Demo List.xlsx`, which the agent sends.

Set it up once:
1. This Mac needs key-based ssh to the reader VM: `ssh user@host echo ok` must work without a password prompt.
2. In `config.json`: `"leads": {"vm": "user@host"}` (optional: `"ssh_key"`, `"container"`, `"count"`, `"minutes"`).
3. Check it: `~/.pigeon-live/venv/bin/python ~/.pigeon-live/app/pigeon/leads/run.py check`.

Raw sheets are kept in `~/Pigeon/demolists/raw`, work folders in `~/Pigeon/demolists/work`.
