# Reaction Tagger — Telegram Multi-Account Reaction Manager

Owner-only Telegram bot that logs in to multiple Telegram accounts, stores the
sessions encrypted in **MongoDB Atlas**, and automatically reacts to new messages
in every group/channel each account has joined.

Built with **aiogram 3**, **Telethon**, **Motor** and **MongoDB Atlas**. It is
designed to survive restarts, Railway redeploys and VPS reinstalls: accounts,
groups, settings and history live in Atlas, not on the local disk.

> **Private by design.** Only the configured `OWNER_ID` can use the bot, and only
> in a private chat. OTPs and 2FA passwords are never stored, logged or displayed
> after use.

---

## Quick start (Hinglish)

1. MongoDB Atlas cluster banao, database user banao, network access me apna IP
   (ya Railway ke liye `0.0.0.0/0`) allow karo.
2. `@BotFather` se bot token lo, `my.telegram.org` se `API_ID` / `API_HASH` lo.
3. `python scripts/generate_key.py` chala kar `SESSION_ENCRYPTION_KEY` generate
   karo aur password manager me safe rakho.
4. `.env.example` ko `.env` me copy karke values bharo.
5. `pip install -r requirements.txt` phir `python -m app.main`.
6. Bot ko private chat me `/start` bhejo → **ACCOUNTS → ADD ACCOUNT**.
7. Phone number, session file ya session ZIP se account add karo.
8. Group add karke reaction settings set karo.

**Important:** `SESSION_ENCRYPTION_KEY` ko backup se alag rakho. Key badalne par
purane encrypted sessions decrypt nahi honge.

---

## Features

- **Phone-number login** with Telethon: phone → OTP → optional 2FA password.
- **Session file upload**: `.session`, `.txt` (StringSession) and `.json`.
- **Session ZIP upload**: imports many sessions, verifies each one, skips
  duplicates, and never extracts files outside a temporary directory.
- **Single Account Manager** for phone, file and ZIP accounts. There is no
  second account system.
- **AES-256-GCM encryption** for sessions at rest, bound to `owner_id` and
  `account_id` as associated data.
- **MongoDB Atlas persistence** for users, accounts, encrypted sessions, groups,
  assignments, reaction settings, reaction history, login history, bot settings
  and activity logs.
- **Persistent FSM**: MongoDB by default; Redis optional via `REDIS_URL`.
- **Automatic reactions** to every group/channel the account is in, through
  Telethon `NewMessage` handlers and `SendReactionRequest`. No manual group
  registration is required; default emojis, probability and delay are used.
- **Statistics dashboard** and **database panel** (status, info, backup,
  restore).
- **Owner-only, private-chat-only** access enforced by middleware and a router
  filter.
- **Railway / Docker** deployment files.

---

## Architecture

```text
app/
  main.py                 startup, polling, shutdown, background tasks
  config.py               strict environment validation
  constants.py            enums and collection names
  context.py              shared service container for handlers
  health.py               optional /healthz, /readyz, /metrics
  auth/
    states.py             phone/OTP validation, PendingLogin, AuthResult
    errors.py             Telegram exception -> safe outcome mapping
    gateway.py            transport-neutral login protocol
    telethon_gateway.py   real Telethon client for login
    service.py            phone -> OTP -> 2FA state machine
  accounts/
    client.py             connected Telethon account client
    manager.py            central Account Manager (all account types)
  sessions/
    store.py              encrypt/decrypt + MongoDB session persistence
    importer.py           .session / StringSession / ZIP import
  db/
    mongo.py              Atlas connection, indexes, health, counts
    repositories.py       typed repositories for every collection
    models.py             document helpers
  services/
    groups.py             group resolution and account assignment
    reactions.py          reaction settings, engine and manual test
    stats.py              aggregated dashboard data
    backup.py             JSON backup/restore
  bot/
    fsm.py                MongoDB / Redis FSM storage
    keyboards.py          inline keyboards
    texts.py              HTML-safe user-facing text
    handlers/             start, accounts, phone auth, groups, reactions,
                          stats, database, fallback
    middlewares/owner.py  owner-only + private-chat guard
    filters/owner.py      defence-in-depth router filter
tests/                    92 offline tests
scripts/                  key generation and index initialisation
```

### Account flow

```text
Phone login:
  /start -> ACCOUNTS -> ADD ACCOUNT
    -> LOGIN WITH PHONE NUMBER
    -> phone (+country code)
    -> Telegram OTP (single text message, leading zeros preserved)
    -> optional 2FA password
    -> encrypted session saved in MongoDB
    -> Account Manager connects the client

Session file:
  ADD ACCOUNT -> UPLOAD SESSION FILE
    -> .session / .txt / .json
    -> verify with Telegram
    -> encrypt and save through the same Account Manager

ZIP:
  ADD ACCOUNT -> UPLOAD SESSION ZIP
    -> safe ZIP import
    -> verify each session
    -> skip duplicates, report failures
    -> save through the same Account Manager
```

---

## Security guarantees

| Requirement | Implementation |
|---|---|
| OTP never stored or logged | OTP exists only in the handler coroutine; the user message is deleted immediately; login history contains only masked phone and status. |
| 2FA password never stored or logged | Password message is deleted before the Telegram call; no password field exists in any collection; only success/failure status is recorded. |
| Session encrypted at rest | `SessionCipher` uses AES-256-GCM with a random 12-byte nonce and `owner_id:account_id` as AAD. Only ciphertext is stored in MongoDB. |
| Encryption key not in backups | Backups export ciphertext only; the key comes from `SESSION_ENCRYPTION_KEY` and is never written to MongoDB or backup JSON. |
| Owner-only access | `OwnerOnlyMiddleware` rejects every other user; the router also has an `IsOwner` filter. |
| Private chat only | Messages and callbacks in groups/channels are rejected, so phone numbers, OTPs and passwords cannot be exposed in a group. |
| Temporary auth data cleanup | Uploaded files are deleted after processing; expired FSM state is removed by TTL; stale temp files are cleaned every 30 seconds. |
| No local database fallback | Startup fails loudly if Atlas is unreachable; the bot never silently starts with an empty local store. |
| Login timeout / attempts | Pending logins expire (`AUTH_TIMEOUT_SECONDS`), with code/password/resend limits and no aggressive retry loops. |
| FloodWait respected | The bot never sleeps-and-retries Telegram auth automatically; it reports the wait time and requires the owner to act. |

### Key rules

- `SESSION_ENCRYPTION_KEY` is optional. If you leave it empty, the bot
  generates a key on first start and stores it in MongoDB
  (`bot_settings.session_encryption_key`). That is convenient, but the key then
  lives in the same database as the sessions, so set an explicit key for
  production.
- **Back up an explicit `SESSION_ENCRYPTION_KEY` separately** from database
  backups. Auto-generated keys are intentionally excluded from JSON backups.
- **Never change the key** after adding accounts unless you will remove and
  re-add every account.
- **Never commit `.env`** or `.session` files. They are in `.gitignore`.
- Use a dedicated Atlas database user with access only to this database.
- Keep the bot token and API hash private; rotate them if leaked.
- Only one bot instance should poll a bot token at a time.

---

## Prerequisites

- Python **3.11+**
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- Telegram API credentials from [my.telegram.org](https://my.telegram.org)
- A MongoDB Atlas cluster (free tier works)
- Your numeric Telegram user id (e.g. from [@userinfobot](https://t.me/userinfobot))

---

## MongoDB Atlas setup

1. Create a free cluster at [MongoDB Atlas](https://www.mongodb.com/atlas).
2. **Database Access** → add a user with a strong password.
3. **Network Access** → add an IP address.
   - Local development: your current public IP.
   - Railway: Railway egress IPs are not fixed unless you add a static IP. The
     simplest secure-enough setup is `0.0.0.0/0` plus a strong password, or use
     Railway's static IP feature and allow only that IP.
4. **Connect** → **Drivers** → **Python** → copy the connection string:
   ```text
   mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority
   ```
5. Put it in `MONGO_URL`. Set `DATABASE_NAME=telegram_reaction_manager`.
6. Run the bot once (or `python scripts/init_indexes.py`) to create indexes.

The bot creates these collections/indexes automatically:

- `users`
- `accounts` — unique `(owner_id, tg_user_id)`
- `sessions` — encrypted ciphertext, one document per account
- `groups` — unique `(owner_id, chat_id)`
- `account_assignments` — unique `(account_id, group_id)`
- `reaction_settings` — unique `(owner_id, group_id)`
- `reaction_history`
- `login_history`
- `bot_settings`
- `activity_logs`
- `fsm_states` — TTL index for persistent FSM data

---

## Environment variables

Copy `.env.example` to `.env` and fill in real values.

| Variable | Required | Description |
|---|---|---|
| `BOT_TOKEN` | yes | BotFather token |
| `OWNER_ID` | yes | Numeric Telegram user id allowed to use the bot |
| `API_ID` | yes | Telegram API id from my.telegram.org |
| `API_HASH` | yes | Telegram API hash |
| `MONGO_URL` | yes | MongoDB Atlas connection string |
| `DATABASE_NAME` | no | Default `telegram_reaction_manager` |
| `SESSION_ENCRYPTION_KEY` | no | Optional 32-byte base64 key (or 64-char hex / strong passphrase). If omitted, the bot generates one on first start and stores it in MongoDB. |
| `REDIS_URL` | no | Enables Redis FSM; otherwise MongoDB FSM is used |
| `AUTH_TIMEOUT_SECONDS` | no | Pending login TTL, default `600` |
| `MAX_CODE_ATTEMPTS` | no | Default `3` |
| `MAX_PASSWORD_ATTEMPTS` | no | Default `3` |
| `MAX_RESENDS` | no | Default `3` |
| `FSM_TTL_SECONDS` | no | Default `86400` |
| `MAX_SESSION_FILE_BYTES` | no | Default `5 MiB` |
| `MAX_ZIP_BYTES` | no | Default `20 MiB` (Bot API download limit) |
| `MAX_ZIP_ENTRIES` | no | Default `100` |
| `DATA_DIR` | no | Default `data` (temporary uploads only) |
| `LOG_LEVEL` | no | Default `INFO` |
| `AUTO_CONNECT_ON_START` | no | Default `true` |

Generate the key:

```bash
python scripts/generate_key.py
```

Output looks like:

```text
SESSION_ENCRYPTION_KEY=...
# fingerprint: 0123456789ab
```

Store it in a password manager. The fingerprint is shown in the bot's database
panel so you can detect an accidental key change.

---

## Local setup

```bash
git clone https://github.com/fifjrkrkrjrokrj-dotcom/Reaction-Tagger-USerbots-Hoster-Bot.git
cd Reaction-Tagger-USerbots-Hoster-Bot

python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -r requirements.txt
copy .env.example .env      # Windows
# cp .env.example .env      # Linux/macOS
# edit .env with real values

python scripts/init_indexes.py
python -m app.main
```

Open the bot in a **private chat**, send `/start`, then:

```text
[📱 LOGIN WITH PHONE NUMBER]
[📁 UPLOAD SESSION FILE]
[📦 UPLOAD SESSION ZIP]
[❌ CANCEL]
```

### Run tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

The suite is fully offline: fake Telegram gateways, fake clients, in-memory
repositories and a fake Mongo-compatible FSM collection.

---

## Railway deployment

1. Push this repository to GitHub.
2. In [Railway](https://railway.app), **New Project → Deploy from GitHub repo**.
3. Add a **Worker** service (recommended) or a **Web** service.
   - Worker: no `PORT` is needed; the bot polls Telegram.
   - Web: Railway sets `PORT`; the optional health server starts automatically.
     Set the health check path to `/healthz` (liveness) or `/readyz` (includes
     MongoDB connectivity).
4. Add environment variables from `.env.example`:
   `BOT_TOKEN`, `OWNER_ID`, `API_ID`, `API_HASH`, `MONGO_URL`,
   `DATABASE_NAME`, `SESSION_ENCRYPTION_KEY`, and optionally the tuning values.
5. Do **not** commit `.env`; use Railway's variables panel.
6. Deploy. `railway.json` starts `python -m app.main` and restarts on failure.
7. Keep the service at **one replica**. Multiple replicas polling the same bot
   token will conflict.

No Railway volume is required: sessions and all state are in Atlas. The only
local data is temporary uploads under `DATA_DIR`.

### Railway health endpoints

When `PORT` or `HEALTH_PORT` is set:

| Path | Purpose |
|---|---|
| `/` | Service info |
| `/healthz` | Liveness (always 200 when the process is up) |
| `/readyz` | Readiness (200 only if MongoDB ping succeeds) |
| `/metrics` | Small Prometheus-style metric set |

---

## Docker

```bash
docker build -t reaction-manager .
docker run --env-file .env --restart unless-stopped reaction-manager
```

Or:

```bash
docker compose up -d --build
```

`docker-compose.yml` intentionally does **not** start a local MongoDB. The bot
uses the Atlas URI from `.env` and refuses to fall back to local storage.

---

## Using the bot

### Accounts

- **ADD ACCOUNT** shows the four required options.
- Account list shows status, label and username.
- Account detail: **RECONNECT**, **REMOVE ACCOUNT**, session fingerprint, last
  connected time and last error.
- Removing an account deletes its encrypted session, assignments and record.

### Phone login details

- Phone must be in international format (`+919876543210`).
- The phone message is deleted immediately.
- OTP is a **single text message**; leading zeros are preserved and the expected
  length is validated.
- If Telegram requires 2FA, the bot asks for the password in a new message.
- The password message is deleted immediately; the password is never stored,
  logged or echoed.
- **RESEND CODE** is rate-limited; **CANCEL LOGIN** wipes the pending login.
- Pending logins expire automatically and the client is disconnected.

### Session uploads

- `.session` — Telethon SQLite session; verified before saving.
- `.txt` — Telethon `StringSession`.
- `.json` — `{"session": "..."}` / `{"session_string": "..."}`.
- `.zip` — archive of the above; each entry is verified, duplicates are skipped.
- Pyrogram sessions are intentionally rejected.
- Uploaded files are deleted after processing.

### Groups and reactions

- Accounts react automatically to every group/channel they are already in. No
  manual group registration is required for reactions to work.
- The optional **GROUPS** section can still be used to inspect or test a group,
  assign accounts explicitly, or tune reaction settings.
- Reaction settings:
  - 1–5 emojis
  - probability 0–100%
  - delay 0–60 seconds
  - enable/disable
  - manual **TEST REACTION** (requires an added group)
- Every account reacts in every group/channel it has joined. Only one-to-one
  private chats are skipped.
- Only messages sent by a **real user** are considered. Bot messages, channel
  posts and anonymous-admin posts are ignored.
- Per account, the same sender is reacted to at most once per cycle, so reactions
  spread across as many different users as possible.
- Each account uses its own token bucket: a short burst of 3 reactions is
  immediate, then it settles at one reaction per 2 seconds (30/minute) with a
  small jitter. This is fast enough to react to new posts promptly while staying
  at the commonly observed Telegram reaction ceiling.
- If Telegram returns FloodWait, that account drains its bucket and pauses
  reactions for the requested time instead of retrying aggressively.
- Failed or disconnected sessions are retried automatically on startup and
  every 5 minutes. The **ACCOUNTS** screen also has a **RECONNECT ALL** button.
- Each successful reaction is logged to that same account's **Saved Messages**
  with the message link, group name and emoji used.
- The optional **GROUPS** section can still be used to inspect or test a group,
  assign accounts explicitly, or tune reaction settings.

### Database panel

- **CHECK CONNECTION** — live ping and latency.
- **DATABASE INFO** — Atlas provider, host, server version, collection counts,
  data/storage size, key fingerprint.
- **BACKUP DATABASE** — downloads a JSON backup. It contains encrypted session
  ciphertext, **not** the encryption key.
- **RESTORE DATABASE** — uploads a backup JSON. Existing documents with the same
  IDs are replaced; other records are kept. Only documents belonging to the
  current owner are restored.

---

## Backup, restore and rehosting

### What survives what

| Event | Accounts / groups / history | Encrypted sessions |
|---|---|---|
| Bot restart | survive (Atlas) | survive |
| Railway redeploy | survive (Atlas) | survive |
| New VPS / reinstall | survive (Atlas) | survive |
| Move to another Atlas cluster | restore backup JSON | survive if the same key is used, or if the Atlas data (including `bot_settings`) is migrated |
| Lost `SESSION_ENCRYPTION_KEY` | records remain | **cannot decrypt** |
| Changed `SESSION_ENCRYPTION_KEY` | records remain | **cannot decrypt** |

### Recommended backup procedure

1. In the bot: **DATABASE → BACKUP DATABASE**.
2. Save the JSON somewhere safe.
3. If you set an explicit `SESSION_ENCRYPTION_KEY`, save it in a **separate**
   password manager entry.  Auto-generated keys are stored in MongoDB and are
   intentionally excluded from JSON backups.
4. Optionally take an Atlas snapshot as a second layer.

### Restore on a new host

1. Create the new Railway/VPS service.
2. Set the same `SESSION_ENCRYPTION_KEY`.
3. Set the same or a new `MONGO_URL`.
4. Start the bot.
5. If the database is empty: **DATABASE → RESTORE DATABASE** and upload the JSON.
6. The bot reconnects accounts automatically on startup
   (`AUTO_CONNECT_ON_START=true`).

If you intentionally changed the key, remove each account and add it again.

---

## Telegram errors handled

| Error | Bot behaviour |
|---|---|
| `PhoneNumberInvalidError` | Friendly invalid-number message; login not created. |
| `PhoneNumberBannedError` | Terminal banned-number message. |
| `PhoneNumberUnoccupiedError` | No Telegram account for that number. |
| `PhoneCodeInvalidError` | Counts an attempt; asks again until the limit. |
| `PhoneCodeEmptyError` | Counts an attempt; asks again. |
| `PhoneCodeExpiredError` | Terminal; asks to start again. |
| `SessionPasswordNeededError` | Switches to the 2FA password step. |
| `PasswordHashInvalidError` | Counts an attempt; asks again. |
| `PasswordEmptyError` | Counts an attempt; asks again. |
| `FloodWaitError` | Shows the wait time; no automatic retry loop. |
| `PhoneNumberFloodError` | Terminal for that number; explains the long wait. |
| `AuthKeyUnregisteredError` / session revoked/expired | Session marked invalid; account needs re-adding. |
| `ApiIdInvalidError` / `ApiIdPublishedFloodError` | Configuration error; asks the operator to fix API credentials. |
| Network / server / timeout errors | Pending login is kept; the owner can retry. |
| Duplicate account | Rejected with the existing account label. |

---

## Troubleshooting

**`MongoDB is unavailable`**
- Check `MONGO_URL` and the database user password.
- Atlas → Network Access: allow your current IP or Railway.
- Make sure the cluster is not paused.

**`Configuration error: OWNER_ID is required`**
- Set your numeric Telegram id. Usernames are not accepted.

**`API_ID_INVALID` / `API_HASH_INVALID`**
- Create real API credentials at my.telegram.org; do not use public/shared ones.

**Session upload says “not a valid Telethon session”**
- Pyrogram sessions are not supported.
- Export a fresh Telethon `.session` or `StringSession`.
- Make sure the session is still authorized.

**ZIP upload fails**
- Telegram Bot API downloads are limited to 20 MB by default.
- Keep the archive under `MAX_ZIP_BYTES`; split larger collections.

**Accounts show `SESSION ERROR`**
- The key changed, the session was revoked, or the session belongs to a
  different Telegram account. Remove and re-add the account.

**Login times out**
- Increase `AUTH_TIMEOUT_SECONDS` or complete the OTP/2FA step sooner. The bot
  intentionally clears abandoned logins.

---

## Tests

```bash
pytest -q
```

Covered areas:

- phone normalization, masking, OTP leading zeros and length validation
- phone → OTP → 2FA success, wrong OTP, wrong password, expiry, cancellation,
  network recovery, FloodWait, banned number, duplicate account, busy guard,
  resend limit, timeout cleanup
- owner isolation and superseded logins
- AES-256-GCM roundtrip, AAD binding, tampering, wrong key, fingerprints
- StringSession / SQLite / JSON / ZIP import, ZIP traversal and limits
- Account Manager create/connect/restart/corruption/mismatch/delete
- backup export/restore, owner scoping, no encryption key in backup
- FSM state/data/expiry/isolation
- strict configuration validation
- phone/token redaction
- secret-bearing dataclasses never expose sessions/hashes through `repr()`

---

## License

MIT. Telegram automation is your responsibility; follow Telegram's Terms of
Service and do not use the bot for spam or abuse.
