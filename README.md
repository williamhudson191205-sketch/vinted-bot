# Vinted deal finder

Checks your Vinted searches every ~10 minutes, learns what each search usually
sells for, and sends listings that are well below that price to Telegram.
It only reads public listings. It never logs in, buys or messages anyone.

## Setup (about 10 minutes, all free)

### 1. Make a Telegram bot
1. In Telegram, message **@BotFather** → `/newbot` → pick a name. Copy the **token**.
2. Send your new bot any message (e.g. "hi").
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy
   the number after `"chat":{"id":`. That's your **chat ID**.

### 2. Put the code on GitHub
1. Create a GitHub account if needed, then a **new public repository**
   (public = unlimited free Actions minutes; private only gets 2,000 min/month,
   so change the cron to `*/30 * * * *` if you go private).
2. Upload every file in this folder, keeping `.github/workflows/vinted.yml` in that path.
   (On GitHub's web uploader, drag the whole folder in.)

### 3. Add your secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**:
- `TELEGRAM_BOT_TOKEN` = your token
- `TELEGRAM_CHAT_ID` = your chat ID

### 4. Start it
Repo → **Actions** tab → enable workflows → **Vinted deal finder → Run workflow**.
Open the run to see the log. The first run only learns prices (no alerts).
After that it runs by itself.

## Tuning
Edit `config.yaml`:
- `discount: 0.4` → alert at 40% below typical. Lower = more alerts.
- `always_alert_under` → instant alert under a fixed price, per search.
- `price_to` → Vinted only returns items at or below this price.
- `exclude_words` → skip titles containing these.
- `conditions` → only certain conditions (exact Vinted wording, e.g. "Very good").

"Typical" price is the median of recent **asking** prices for that search, not
sold prices, so check the listing before buying. Narrow searches
(e.g. "orlebar brown setter swim shorts") give much better deal detection than broad ones.

## If you get "403" / "blocked" in the log
Vinted sometimes blocks GitHub's cloud servers. If that keeps happening, run
it from your laptop instead (same code):

```
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=...   TELEGRAM_CHAT_ID=...    # Windows: set ...
python vinted_bot.py --loop 600
```

Other commands: `--dry-run` (print deals, don't send), `--test-telegram`.

## Notes
- Vinted's terms don't allow automated access. This bot only reads listings
  at a low rate, but the risk is still yours. It doesn't use your account.
- GitHub turns off scheduled runs after 60 days with no repo activity. The bot
  commits `state.json` regularly, so this shouldn't happen while it's working.
