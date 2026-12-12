# Deploying and running the NJT Purchase Agent

For whoever at NJT runs the agent. Updated 2 Dec 2026 for the code live on the server that day (`pipeline_version` 0.108.1). Since 12 Nov the agent runs on NJT's AWS server (EC2, Ubuntu, Mumbai region); since 16 Nov the purchase number is on Meta's WhatsApp Cloud API directly (NJT no longer uses Infobip); since 25 Nov the server is reached through AWS Session Manager in the browser (section 7). Section 9 covers a laptop, for testing.

## 1. What runs where

- **One process on one server.** `python -m purchase_agent.serve` runs two things together:
  - the webhook, which receives WhatsApp messages and delivery reports from Meta;
  - the jobs, which read each message, price it, reply, and write the Google Sheet.
- **On NJT's server:**
  - the code in `~/njt-purchase-agent-NJT`, a clone of NJT's repository (branch `main`), with its own Python environment in `.venv`;
  - the systemd service `njt-purchase-agent`, which runs the agent as the `ubuntu` user, starts it with the server and restarts it if it stops;
  - nginx on port 443, which serves `https://13-203-52-185.sslip.io/purchase-agent/` and passes everything under `/purchase-agent/` to the agent on `127.0.0.1:8000` (every other path is refused). `13-203-52-185.sslip.io` is a name that always points at the server's IP; its HTTPS certificate (Let's Encrypt, renewed by certbot) is for that name only. The name `purchase-agent.newjaisa.com` is listed in nginx but has no DNS record: to use it, add a DNS record for it pointing at the server and a certificate for it (`sudo certbot --nginx -d purchase-agent.newjaisa.com`). Nothing else reaches the agent's port.
- **Outside services:**
  - OpenAI reads each message;
  - Google Sheets and Drive hold the agent sheet, NJT's pricing files, the To Purchase sheet, and the shared drive "NJT Quotations" (photos, files and lot quotations);
  - Meta's WhatsApp Cloud API sends and receives WhatsApp on the purchase number, which buyers also keep in the WhatsApp Business app on a phone (coexistence);
  - Vero's S3 bucket receives the data capture (section 6);
  - RBI's website gives Karnataka's bank holidays, read at most every 14 days.
- **If the agent is down,** nothing is lost, but nothing is answered either: Meta resends what it couldn't deliver, for up to 7 days.

## 2. Accounts and keys

| What | Where it comes from | Where it goes |
|---|---|---|
| OpenAI API key, on an account NJT pays for | platform.openai.com | `.env`: `OPENAI_API_KEY` |
| Meta's WhatsApp Cloud API: the system user's permanent token (with `whatsapp_business_messaging` and `whatsapp_business_management` on NJT's WhatsApp account), the app's secret (App settings > Basic), and a verify token you make up | NJT's Meta business and its app "Newjaisa Technologies API" | `.env`: `META_ACCESS_TOKEN`, `META_APP_SECRET`, `META_VERIFY_TOKEN`. Without the app secret, `/webhooks/meta` refuses everything; without the token nothing is sent |
| A Google service account and its JSON key | Google Cloud console: create a project, a service account, then a key (JSON). Enable the Google Sheets API and the Google Drive API | the JSON file stays outside the code folder (on the server: `~/njt-secrets/`); its path goes in `.env`: `GOOGLE_SA_JSON` |
| The data capture's upload key: a user that may only add files to Vero's bucket (no delete) | the developers (Vero) | `.env`: `CAPTURE_AWS_ACCESS_KEY_ID`, `CAPTURE_AWS_SECRET_ACCESS_KEY`, and `CAPTURE_SHIP_ENABLED=true` on the server only (anywhere else the records stay on that machine, so a laptop's or test run never reaches the bucket). Without the key the records still go to the server's disk and wait there; the bucket refuses the server's own role, so nothing is uploaded |
| A GitHub login that may read NJT's repository (a personal access token, or a deploy key on the server) | GitHub | asked for by `git pull` when updating (section 7) |
| NJT's internal MCP key, for the ERP's pricing API (only when `erp_pricing.source` is `erp`) | the ERP's MCP Settings | `.env`: `ERP_MCP_API_KEY` |

`.env` sits in the code folder. The sending switch is there too: `AGENT_SENDING_ENABLED=true` only when the agent should send. So are the test numbers that still get messages while `channel.live_sending` is off: `ALLOWED_TEST_RECIPIENTS`, with the country code, separated by commas (kept out of the code).

Share these with the service account's email (it ends in `iam.gserviceaccount.com`):

| What | Access |
|---|---|
| The agent sheet ("NJT Purchase Agent", or a copy NJT owns) | Editor |
| The master quotation sheet, the ROCE quotation template, and the To Purchase sheet | Viewer |
| The shared drive "NJT Quotations" (its Media and Quotations folders) | Content manager (a shared drive: a service account can't own files in a person's My Drive) |

## 3. Installing on a new server

On Ubuntu, as the user the agent will run as:

1. **uv**, which installs Python and the right packages: `curl -LsSf https://astral.sh/uv/install.sh | sh` (it goes to `~/.local/bin`).
2. **The code:** `git clone <NJT's repository> ~/njt-purchase-agent-NJT`, then `cd ~/njt-purchase-agent-NJT`.
3. `uv sync`. This installs exactly the package versions in `uv.lock`, in `.venv`.
4. **The secrets:** copy `.env.example` to `.env` and fill in the values from section 2; put the Google key in `~/njt-secrets/`.
5. **Check the install:** `uv run pytest`. Every test should pass. The pricing tests read NJT's pricing files from `data/raw/pricing/` and are skipped if those files are absent.
6. **The service:** a systemd unit with `User=` that user, `WorkingDirectory=` the code folder, `ExecStart=<code folder>/.venv/bin/python -m purchase_agent.serve --log data/logs/serve.log` and `Restart=always`; then `sudo systemctl enable --now njt-purchase-agent`.
7. **nginx:** a site for the server's hostname that serves HTTPS (certbot) and passes `/purchase-agent/` to `http://127.0.0.1:8000/` (on NJT's server: `/etc/nginx/sites-available/njt-purchase-agent` with `snippets/njt-purchase-agent.conf`).

`data/` (messages, records, cached files) and `.env` never leave the server and are never copied into the code.

## 4. Settings (`config/njt.yaml`)

The settings file holds every rule and switch; each setting's comment says what it does. These are the ones that depend on where and how the agent runs:

| Setting | What it is | Now |
|---|---|---|
| `channel.provider` | `meta`: Meta's Cloud API on NJT's number; `fake`: the local stand-in, for development | `meta` |
| `channel.number` | the purchase number, country code first, no `+` | `917619278001` |
| `channel.meta.phone_number_id`, `channel.meta.waba_id` | the number's id and NJT's WhatsApp account's id on Meta (not secret) | as set |
| `channel.live_sending` | on: the agent may message traders ticked `agent_enabled`; off: only the test numbers (`allowed_test_recipients`, and `ALLOWED_TEST_RECIPIENTS` in `.env`). Off, nothing is sent to traders and every offer goes to a person; messages are still read and recorded | on (every trader, 18 Nov) |
| `channel.pilot_traders_only` | reply only to traders ticked `pilot` on the Traders tab (everyone is still recorded) | off (every trader, 18 Nov) |
| `channel.njt_staff_numbers` | NJT staff who forward offers from groups: their messages are tagged, never answered | none yet |
| `outputs.google_sheet_id`, `outputs.real_data_sheet_id` | the agent sheet's id (from its link), the same in both | the agent sheet |
| `pricing.master_sheet_id`, `pricing.template_sheet_id`, `demand.to_purchase_sheet_id` | NJT's files on Drive, read only | as set |
| `media.store`, `media.gdrive_folder_id`, `media.real_data_folder_id`, `lots.quotation_folder_id` | where photos, files and lot quotations are filed and linked from the sheet | `gdrive`; the Media and Quotations folders in "NJT Quotations" |
| `llm.model` | the OpenAI model | `gpt-6.1-sol` |
| `documents.image_enabled` | a trader's picture is read for a stock list | on |
| `pricing.rules_confirmed` | on: counters within the agreed limits may go without a buyer's tick | on since 10 Dec (DEC-246) |
| `pushes.enabled` | requirement messages: each trader at most once in 3 days, at the hour they usually write, not while a deal with them is under way, never on Sundays or bank holidays (`HANDOVER.md` section 2b) | on |
| `memory.enabled` | the agent remembers what each trader told us and follows up on their promises (`HANDOVER.md` section 2a) | on |
| `holidays`, `holiday_check` | Karnataka's bank holidays: the agent fetches each year's list from RBI; the list in config is the fallback | RBI's 2026 list |
| `alerts.enabled`, `alerts.recipients` | WhatsApp alerts to buyers | off until the alert templates are approved and the handler is confirmed |

## 5. First start

1. **The sheet.** For a new, empty sheet, run `uv run python -m purchase_agent.jobs --setup-sheet <sheet id>`. This creates every tab, its note and its headers. The existing "NJT Purchase Agent" sheet is already set up. Run it with the agent stopped: on a sheet whose logs still run oldest first, it turns their rows round, newest on top (DEC-245).
2. **Start the agent:** `sudo systemctl start njt-purchase-agent`. `data/logs/serve.log` shows `logging to <full path>`, `serving: provider meta …`, then a line every few seconds. Follow it with `tail -f data/logs/serve.log`. Run only one copy: a second one can't take the port and stops at once.
3. **Meta's webhook:** in the app's dashboard (WhatsApp > Configuration), set the callback URL `https://13-203-52-185.sslip.io/purchase-agent/webhooks/meta` and the verify token (the value of `META_VERIFY_TOKEN`). Meta checks it at once: the log shows `webhook meta verification: answered`. Then subscribe the fields `messages`, `smb_message_echoes` (a buyer's reply from the Business app) and `account_update`. Check it with `uv run python -m purchase_agent.webhook.subscriptions show`: the app's URL, its fields (it names any that are missing) and where Meta sends the number's webhooks.
4. **A test.** Tick a test phone as `agent_enabled` and `pilot` on the Traders tab. Send an offer from it to the purchase number. Within about 10 seconds:
   - the log shows `webhook inbound: kept in … ms`;
   - the Offers Log has a row;
   - the phone gets the agent's reply.

## 6. Day to day

| To | Do |
|---|---|
| Stop all sending at once | untick `sending_enabled` on the Control tab (the agent keeps recording); or set `AGENT_SENDING_ENABLED=false` in `.env` and restart the service |
| Take over a chat | reply to the trader from the WhatsApp Business app on the purchase number: when the trader wrote in the last 24 hours, or has an offer or question open, the agent steps back from that chat for 30 minutes (`conversation.echo_takeover_hours`, `guardrails.takeover_pause_hours`; DEC-159, DEC-248). Replies from WhatsApp for Windows or WearOS don't reach the agent (Meta doesn't pass them on), so use the phone, WhatsApp Web or another linked app. To keep the agent out of a chat for good, untick `agent_enabled` for that trader |
| Handle a trader yourself for longer (a call, a deal by phone) | tick `buyer_has_it` on the Traders tab: the agent sends them nothing until you untick it. Write what was agreed in `memory_notes`; when you untick, the agent carries on only if the note says the offers you handled are done, else it asks you on Trader Questions (`HANDOVER.md` section 2c) |
| Answer traders' common questions | the FAQ tab: a question, NJT's answer (and a Hinglish one), tick `active`. The agent drafts that answer, word for word, for a buyer's tick in Approve Replies (`HANDOVER.md` section 2d) |
| Approve a counter or a lot's offer | tick `approve` on Approve Replies; to change the wording first, type it in `edited_text` (a lot's offer can't go above the drafted amount). It goes within a few seconds |
| Make a lot's offer | type it in `our_offer` on the lot's row of the Lots tab (lakhs, in the trader's terms); it is drafted in Approve Replies for a tick |
| See that it is running | the Control tab's `last_job_run` is updated at least every 5 minutes and shows the `pipeline_version`; `systemctl status njt-purchase-agent`; `curl http://127.0.0.1:8000/health` on the server, or `https://13-203-52-185.sslip.io/purchase-agent/health` from anywhere |
| Restart it | `sudo systemctl restart njt-purchase-agent` (a pass in progress finishes first) |
| See OpenAI spend | `uv run python -m purchase_agent.core.llm` |
| Find a backup | `data/backups/`: a copy of the database every day, the last 14 kept on the server; the last 2 days' copies also in the data capture's bucket under `backups/` (gzipped; `capture.backup_days`), deleted there after 2 days by the bucket's lifecycle rule |
| See the data capture | the records under `data/capture/YYYY/MM/DD/` (one file per hour and process, never deleted or changed); what was uploaded, in `data/capture/manifest.jsonl`; the night's tables under `data/capture/shaped/`. A warning on the Control tab when files wait too long to upload, the disk runs low, or records can't be written |
| Stop uploading to a bucket | `enabled: false` on that destination under `capture.destinations` in `config/njt.yaml`, then restart: the records stay on the disk. The bucket's owner can also close it from their side: the agent says so once in its log, keeps the files and tries again every 6 hours |
| Stop the data capture | `capture.enabled: false`, then restart |
| See or add to what the agent remembers about a trader | the Traders tab: `memory` is the agent's own summary (rewritten as it changes); type a note in `memory_notes` and the agent reads it with that trader's messages. To stop memory, `memory.enabled: false`, then restart |

The log never contains message text or phone numbers. The data capture is a separate record, kept with NJT's permission for the developers' analysis: it holds message text, phone numbers and the agent's AI calls; keys and tokens are removed before anything is written.

## 7. Updating

The server runs NJT's repository exactly as it is: changes are made in the code and pulled, never edited by hand on the server (a local edit would block the next pull, or be lost).

To open a shell on the server: AWS console (Mumbai region) > EC2 > the instance > Connect > Session Manager > Connect (your AWS user needs Session Manager access to the instance). The session starts as `ssm-user`, so first run `sudo -iu ubuntu`, then `cd ~/njt-purchase-agent-NJT`. SSH with the server's key still works from an address listed in the security group (section 8).

On the server, in `~/njt-purchase-agent-NJT`:

1. `sudo systemctl stop njt-purchase-agent`
2. Back up: `tar czf ~/backup-$(date +%Y%m%d-%H%M).tgz --exclude=data/capture .env data config src tests` (the data capture is left out: it only grows, and it is already in the bucket)
3. `git pull --ff-only` (GitHub asks for the login from section 2)
4. `uv sync`, then `uv run pytest`: every test should pass
5. `sudo systemctl start njt-purchase-agent`, then check the log's start lines (section 5) and the Control tab's `pipeline_version`

If the tests fail, go back to the version that ran: `git reset --hard <its commit>` (`git log` lists them), then start the service. The database keeps every message, offer and draft across updates.

## 8. When something goes wrong

| What you see | Look at |
|---|---|
| No reply to a trader | Is the agent running (section 6)? Is nginx up (`systemctl status nginx`)? Does Meta send the number's webhooks to the server (`webhook.subscriptions show`)? Is `sending_enabled` ticked on Control? Is the trader ticked `agent_enabled` (and `pilot`, only with `pilot_traders_only` on)? Is `live_sending` on? |
| `ssh: … Connection timed out` | The server's AWS security group lets SSH in only from listed addresses: use Session Manager instead (section 7), or add your current address (https://checkip.amazonaws.com shows it) to the inbound SSH rule (port 22). The agent itself keeps running |
| Control tab: `no bank holiday list for <year> yet (RBI)` | RBI hasn't published the year's list yet (it does around the year's end); the agent tries again every 14 days. Until then reminders and requirement messages skip only Sundays; to add the dates by hand, put them under `holidays` in `config/njt.yaml` |
| `memory failed: …` or `promise reminders failed: …` in a `run:` line | that step failed in this pass; it runs again on the next, and replies, records and the sheet never wait on it. If it repeats, send the log lines to the agent's maintainers |
| `webhook meta: refused, missing or wrong signature` | `META_APP_SECRET` in `.env` isn't the app's secret (App settings > Basic) |
| `webhook meta verification: refused` | the verify token typed in the app isn't `META_VERIFY_TOKEN` |
| `webhook …: … s after meta had it` | Meta delivered late or retried; nothing is lost. A minute or more means Meta's first try failed and it retried: the agent or nginx was unreachable. Repeated, check both |
| `sheet: couldn't read it (APIError 429)` or `couldn't write it (… 429)` | Google's limit of 60 sheet reads a minute; it recovers by itself within a minute |
| `jobs failed: …` | The next pass runs as usual. If it repeats, send the log lines to the agent's maintainers |
| A trader's offer went to Escalations | The Escalations row's reason, what the agent collected and the suggested next step say why |
| Control tab: `Webhooks: no message or status from Meta for the purchase number since …` or `… no delivery status back` | Meta may have stopped sending: `uv run python -m purchase_agent.webhook.subscriptions show`, and check the app is on the WhatsApp account's subscribed apps |
| Control tab: `Meta account changes: WEBHOOK_CONFIG_UPDATED …` | someone changed where Meta sends the purchase number's webhooks (the agent never does): run `subscriptions show`, which must name the agent's address; Meta sends a number's messages to one address only (DEC-250) |
| Control tab: `Webhooks: the agent's app isn't on the WhatsApp account's subscribed apps` | Meta sends the agent nothing: subscribe the app to the account again (`POST /<waba_id>/subscribed_apps` with the system user's token) |
| Control tab: `Webhooks: Meta account changes: …` | Someone changed the WhatsApp account (a number added, the phone link changed): check the purchase number still sends to the agent |
| Control tab: `ERP: … our engine prices meanwhile` | The ERP's pricing API didn't answer, or answered something else; the engine prices every offer until it does. Check erp.newjaisa.com and `ERP_MCP_API_KEY` |
| Escalations: `ERP value missing` | A model, processor, RAM or storage the ERP has no price for; its offers are priced by the engine. NJT adds the value in the ERP; the row then says so |

## 8b. After deploying 0.104 (once)

Done on NJT's server on 2 Dec 2026, with 0.108.1.

1. **The sheet's column notes:** `uv run python -m purchase_agent.jobs --setup-sheet <sheet id>` writes the new notes (the Traders tab's `memory_notes` and `memory`) and adds any missing column. It changes nothing else.
2. **The memory column's lock:** on the Traders tab, `memory` shows as a protected range (Data, Protect sheets and ranges), and the agent still writes it: the Control tab shows no sheet error.
3. **The capture's history before 25 Nov:** `uv run python -m purchase_agent.capture_backfill --db data/processed/live.db` (once: a second run adds nothing). Then the daily tables for those days: `uv run python -m purchase_agent.njt.shaping --date 2026-11-24 --days 7`.
4. **The metrics:** `uv run python -m purchase_agent.njt.metrics --from <date> --to <date>` prints reply times, the AI's cost per message and per deal, time to settle and how often a person stepped in, from the daily tables. From the day after the deploy it also reads each send's own record (the `reply_timings` table): how long the trader waited for each answer, and why the slower ones waited.
5. **The old log's token:** `TELEMETRY_TOKEN` in `.env` is no longer read (the agent's only log is now the data capture, section 6, and `data/logs/serve.log`); delete the line.
6. **Athena (optional):** the capture's keys may only write to the bucket. To query the tables there, create them in the AWS console with the definitions `uv run python -m purchase_agent.njt.shaping --sql athena` prints, and give Athena a results folder.

## 8a. Switching on the ERP's prices

1. NJT deploys the pricing API in its ERP (NJ-P1-Features, `api/agent_pricing.py` and `doctype/item_wizards/shopify_price_core.py`). Nothing to configure there: it takes the internal MCP's key.
2. `ERP_MCP_API_KEY` in the server's `.env` (the internal MCP's key). To check for it and add it without the key ever showing on screen or in the shell's history, in the agent's folder:
   ```
   cut -d= -f1 .env | grep -n ERP_MCP_API_KEY       # the name and its line, never the value
   grep -E '^ERP_MCP_API_KEY=' .env | cut -d= -f2- | awk '{print "key length: " length($0)}'
   read -rsp 'Paste the key, then Enter: ' K; echo   # only if it is missing
   [ -n "$(tail -c1 .env)" ] && echo >> .env
   printf 'ERP_MCP_API_KEY=%s\n' "$K" >> .env; unset K
   ```
   A line that is there but empty, or there twice: `sed -i '/^ERP_MCP_API_KEY=/d' .env`, then add it. The agent reads `.env` when it starts: restart it after.
3. `erp_pricing.source: erp` in `config/njt.yaml` (on since 0.106.2); restart the agent. It may go on before steps 1 and 2: until the API answers with the key, the engine prices every offer, the Control tab says why, and the ERP is tried again every `erp_pricing.refresh_minutes` (60), so its prices start within the hour after NJT's deploy, with no restart.
4. Check: the Offers Log's `price_source` says `ERP` on priced offers; no `ERP:` warning on the Control tab; new values the ERP lacks appear on Escalations as `ERP value missing`.
5. Back to the engine at any time: `erp_pricing.source: engine` and a restart.

## 9. On a laptop, for testing

With Python 3.11+ and uv (`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"` on Windows): clone the code, `uv sync`, fill in `.env`, `uv run pytest`.

- `uv run python -m purchase_agent.simulate` (with `channel.provider: fake`): an invented conversation on a fake Meta; nothing is sent.
- `uv run python -m purchase_agent.serve --log data/logs/serve.log --quick-tunnel`: against the real number, through a temporary Cloudflare address (`cloudflared` must be installed); `uv run python -m purchase_agent.webhook.subscriptions set --url <the address it prints>` sends the number's webhooks there. Only while the server is stopped: Meta sends the number's messages to one address. When done, `subscriptions clear` sends them back to the app's URL (the server).

## 10. More

- `handover/HANDOVER.md`: how the agent works, the sheet, the settings and the code;
- `handover/reply_templates.md`: every message it may send;
- `handover/pricing_logic.md`: how target prices are worked out;
- `handover/WHATSAPP_TEMPLATES.md`: the templates Meta must approve.
