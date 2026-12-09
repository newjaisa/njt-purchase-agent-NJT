# The data capture: the agent's record and its S3 bucket

For whoever runs the agent's server or sets up AWS for it. Updated 9 Dec 2026 (`pipeline_version` 0.110.0).

The data capture is the agent's add-only record of everything it sees and does. This page covers what it holds, how it reaches an S3 bucket, and how to set up a bucket of your own for it. Running the server itself is in `DEPLOYMENT.md`.

## 1. What it is

- **One JSON line per event**, appended as it happens. The agent never rewrites or deletes a record.
- **What it holds:**
  - every message in and out, with its text and phone numbers;
  - every AI call in full: what was sent, what came back, tokens and time;
  - the prices worked out, and the decision taken on each offer;
  - drafts and their statuses;
  - buyers' edits on the sheet, and takeovers;
  - each call to Meta and Google Sheets, with its timing;
  - errors, and each pass's timings.
- **What each record carries:** `event_id`, `type`, `at` (UTC), `agent`, `host`, `pid`, `seq`, `pipeline_version`, `config_hash`, the IDs it concerns (chat, message, offer and so on), then `payload` and `metrics`.
- **No secrets:** keys, tokens and passwords are removed before anything is written (`core/capture.py`).
- **It is confidential:** it holds NJT's chats, traders' numbers and prices. Treat the bucket like the database.
- **It is not the server's log.** `data/logs/serve.log` holds no message text or phone numbers.

The code is in `core/capture.py` (writing), `core/capture_ship.py` (uploading), `njt/shaping.py` (the daily tables) and `capture_backfill.py` (a one-off copy of history from before the capture existed).

## 2. How it works

### On the server

| Path | Holds |
|---|---|
| `data/capture/YYYY/MM/DD/HH-<host>-<pid>.jsonl` | the records: one file per hour (UTC) and process |
| `data/capture/shaped/v1/<table>/date=YYYY-MM-DD/` | the daily tables (section 5) |
| `data/capture/files/` | each version of NJT's source files the agent used (the pricing template, the master sheet, To Purchase) |
| `data/capture/manifest.jsonl` | one line per upload: the file, the bucket, its key, SHA-256, size, and whether it was read back |
| `data/media/` | traders' photos, files and voice notes (`media.local_dir`) |
| `data/backups/` | the database's daily copy (`serve.backup_dir`, the last 14 kept) |

Nothing here is deleted automatically.

### Uploading

- `serve` uploads every `capture.ship_every_seconds` (300), to every destination in `capture.destinations` that is enabled.
- It uploads only where `.env` has `CAPTURE_SHIP_ENABLED=true`. Set that on the server and nowhere else: a laptop's or a test run's records then stay on that machine.
- An hour's file counts as closed 2 minutes after the hour ends. It is then gzipped and uploaded, so a record reaches the bucket a little over an hour after it was written, at the latest.

What goes where in the bucket:

| Key | What | Locked |
|---|---|---|
| `raw/v1/date=YYYY-MM-DD/hour=HH/<host>-<pid>-<sha>.jsonl.gz` | the records, one object per closed hour and process | yes |
| `raw/v1/backfill/<run>/<type>-<sha>.jsonl.gz` | the one-off copy of earlier history | yes |
| `media/<path>` and `media/files/<path>` | traders' attachments, and NJT's source file versions | yes |
| `shaped/v1/<table>/date=YYYY-MM-DD/` | the daily tables, rewritten as they are rebuilt | no |
| `backups/<file>.gz` | the database's copy from the last `capture.backup_days` (2) days | no: a lifecycle rule deletes it |

- **Each locked object** is uploaded under S3 Object Lock in governance mode, retained for `capture.retention_years` (10) from the upload.
- **Every object** goes with a SHA-256 checksum. The agent reads it back to check its size, and adds a line to the manifest.
- **A record's key is never reused:** it carries the content's hash. An attachment keeps its own path.
- **Each destination is tracked on its own.** A new destination gets everything still on the disk, oldest first.
- **A failed upload** is retried after 1, 2, 4 … minutes, at most 60.
- **A destination that refuses the key** (its owner closed it, or the key lost a permission) is noted once in `serve.log`. It is tried again every 6 hours, and the files stay on the disk meanwhile.
- **The daily tables** are rebuilt each night at `capture.shape_at` (02:00 India time), for the last `capture.reshape_days` (7) days, because statuses and buyers' edits arrive late.

## 3. Setting up a bucket

You need an AWS account and a user allowed to create S3 buckets and IAM policies. Do it in the AWS console.

### Step 1: the bucket

S3 > Create bucket, in the same region as the server:

1. **Name:** your choice. It goes in the config (step 4).
2. **Object Ownership:** Bucket owner enforced (the default). ACLs are off, and the bucket's owner owns every object, including those another AWS account uploads.
3. **Block all public access:** on (the default).
4. **Bucket Versioning:** Enabled. Object Lock works only on versioned buckets.
5. **Advanced settings > Object Lock:** Enable, and acknowledge the warning. Object Lock can't be turned off later, and versioning can't then be suspended.
6. **Default retention:** leave it off. The agent sets retention itself on each record and attachment. A default would also lock every object uploaded without its own retention, the database backups and the daily tables included. The backups must stay deletable and the tables rewritable.

An existing bucket can take Object Lock too, with versioning on: see AWS's guide "Configuring S3 Object Lock" (https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock-configure.html).

### Step 2: lifecycle rules

Bucket > Management > Create lifecycle rule:

- **`backups/`** (prefix filter `backups/`), required:
  - expire current versions after `capture.backup_days` days (2);
  - permanently delete noncurrent versions 1 day after they become noncurrent.

  Both are needed. In a versioned bucket, expiring a current version only adds a delete marker and keeps the file as a noncurrent version; the second action removes it. S3 then clears the delete marker left on its own.
- **`shaped/`** (prefix filter `shaped/`), optional: permanently delete noncurrent versions after, say, 30 days. Each rebuild of a table keeps the previous copy as a noncurrent version.
- **Nothing on `raw/` or `media/`.** Those are the record, and their locked versions can't be deleted by a lifecycle rule anyway.

### Step 3: the uploader's permissions

The agent needs to add objects, set their retention, and read back what it uploaded. It needs nothing more: no delete, no listing, no bypassing the lock.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DataCaptureUpload",
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:PutObjectRetention", "s3:GetObject"],
      "Resource": "arn:aws:s3:::YOUR-BUCKET/*"
    }
  ]
}
```

- With a prefix (step 4), use `arn:aws:s3:::YOUR-BUCKET/YOUR-PREFIX/*`.
- Without `s3:ListBucket`, S3 answers 403 instead of 404 for a key that doesn't exist. The agent reads back only what it has just uploaded, so it never needs the list.
- AWS's PutObject page doesn't say which permission setting retention at upload needs. `s3:PutObjectRetention` is the permission AWS documents for setting a retention period, and the agent's own error message names these three, so keep all three.

Give the permissions to the agent in one of two ways:

- **The server's IAM role** (the EC2 instance profile), when the bucket is in the server's own AWS account. Attach the policy to the role, and leave the key lines in `.env` empty: the agent then uses the machine's role.
- **An IAM user with an access key.** Attach the policy to the user, create an access key, and put it in `.env` (step 4).

**A bucket in another AWS account:** attach the policy above to the role or user in the server's account. Then add a bucket policy on the bucket that allows that role or user the same three actions:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DataCaptureUploadFromAgent",
      "Effect": "Allow",
      "Principal": {"AWS": "arn:aws:iam::UPLOADER-ACCOUNT-ID:role/UPLOADER-ROLE"},
      "Action": ["s3:PutObject", "s3:PutObjectRetention", "s3:GetObject"],
      "Resource": "arn:aws:s3:::YOUR-BUCKET/*"
    }
  ]
}
```

With Bucket owner enforced (step 1), every object the agent uploads belongs to the bucket's owner.

### Step 4: point the agent at it

1. **`.env` on the server:**
   - `CAPTURE_SHIP_ENABLED=true`
   - only when using an access key: `CAPTURE_AWS_ACCESS_KEY_ID=…` and `CAPTURE_AWS_SECRET_ACCESS_KEY=…`
2. **`config/njt.yaml`, `capture.destinations`:** add your bucket. The file ships with one destination already listed; set `enabled: false` on any you don't want to upload to.

   ```yaml
   destinations:
     - {name: njt, bucket: YOUR-BUCKET, region: YOUR-REGION, prefix: "", enabled: true}
   ```

   - `name` is a label used in the manifest and the log.
   - `prefix` (for example `"agent/"`) goes in front of every key; leave it empty to use the bucket's top level.

   Change the config in the code and pull it on the server, as for any change (`DEPLOYMENT.md` §7).
3. **Restart:** `sudo systemctl restart njt-purchase-agent`. `serve.log` says `data capture: … shipping to njt every 300 s`.
4. **Check it:**
   - Within a few minutes, `serve.log` says `capture: shipped N, waiting M`.
   - `data/capture/manifest.jsonl` has lines with `"destination": "njt"` and `"verified": true`.
   - The bucket shows `raw/`; then `media/`, `shaped/` and `backups/` as attachments, the night's tables and the database's copies come.
   - The first runs to a new bucket carry everything on the disk, so they take a while.
5. **To upload once by hand:** `uv run python -m purchase_agent.core.capture_ship`, which uploads and prints its report. Run it on the server only: it uploads whatever this machine holds, whatever `CAPTURE_SHIP_ENABLED` says.

## 4. Changing or stopping it

| To | Do |
|---|---|
| Stop uploading to one bucket | `enabled: false` on that destination, then restart. The records stay on the disk. |
| Move to a new bucket | Add the new destination, wait until it has caught up (no backlog warning, section 6), then set the old one's `enabled: false`. |
| Close a bucket from the bucket's side | Remove the uploader's permission or deactivate its key. The agent says so once in `serve.log`, keeps the files, and tries again every 6 hours. |
| Stop the data capture | `capture.enabled: false`, then restart. Nothing more is recorded. |
| Keep records for a different time | `capture.retention_years`. It applies to uploads from then on; objects already locked keep their date. |
| Delete a locked object before its date (a genuine mistake) | Only a user with `s3:BypassGovernanceRetention`, sending the header `x-amz-bypass-governance-retention: true`. Give that permission to no one day to day. |

## 5. The daily tables and querying

Each night the records are turned into tables, as gzipped JSON lines partitioned by date:

`messages`, `offers`, `price_observations`, `negotiations`, `requirements`, `requirement_fill`, `pushes`, `traders_daily`, `conversations`, `human_actions`, `llm_usage`, `agent_timings`, `reply_timings`, `daily_metrics`

- **Rebuild past days:** `uv run python -m purchase_agent.njt.shaping --date YYYY-MM-DD --days N`.
- **Headline numbers** (reply times, AI cost per message and per deal, time to settle, how often a person stepped in): `uv run python -m purchase_agent.njt.metrics --from YYYY-MM-DD --to YYYY-MM-DD`.

**On a laptop:** copy `shaped/` from the bucket. `uv run python -m purchase_agent.njt.shaping --sql duckdb` prints a view per table for DuckDB, which is installed separately (it is not one of the agent's dependencies).

**In Athena:**

1. Use an AWS user allowed to read the bucket and use Athena. The uploader's key can't read the tables.
2. Set a query result location: an S3 folder of your own, or a workgroup that sets one. Athena needs it before the first query in a region.
3. `uv run python -m purchase_agent.njt.shaping --sql athena` prints a `CREATE EXTERNAL TABLE` for each table. Replace `BUCKET` with your bucket's name, put the prefix in front of `shaped/` if you set one, and run them in Athena's query editor.
4. The tables use partition projection, so each new day is queryable without adding partitions.

## 6. Warnings and what to do

The capture's warnings show on the Control tab (`sources_warning`), beside the agent's other warnings.

| Warning | Means | Do |
|---|---|---|
| `data capture: N files not shipped, the oldest H h` | uploads are behind by more than `capture.backlog_warn_hours` (3) | Look in `serve.log` for `capture: shipping to … failed` or `refuses the key`. Fix the key, the permission or the network; the backlog then goes on its own. |
| `data capture: no shipping run for H h` | the upload thread has stalled | Restart the agent. |
| `data capture: X GB of disk free` | the disk is below `capture.disk_warn_gb` (2) | Grow the disk. Delete nothing under `data/capture/` that the manifest doesn't show as uploaded. |
| `data capture: N records couldn't be written` | the disk is full, or a folder isn't writable | Free space, or fix the folder's owner (the agent runs as `ubuntu`). |

Lines in `serve.log`:

- `capture: <name> refuses the key (<code>)`: the bucket's owner closed it, or the key lost `s3:PutObject`, `s3:PutObjectRetention` or `s3:GetObject`.
- `capture: shipping to <name> failed (<code>); next try in N min`: a passing failure (the network, AWS), retried on its own.
- `capture: the database's backup couldn't be uploaded`: retried on the next run. It never holds up the records.

## 7. Settings

In `config/njt.yaml`, under `capture`:

| Setting | Default | What |
|---|---|---|
| `enabled` | true | record at all |
| `dir` | `data/capture` | where the records are written |
| `retention_years` | 10 | how long each record and attachment is locked in the bucket |
| `destinations` | — | the buckets: `name`, `bucket`, `region`, `prefix`, `enabled` |
| `ship_every_seconds` | 300 | how often uploads run |
| `backup_days` | 2 | how many days of database copies go to `backups/` (match the lifecycle rule) |
| `backlog_warn_hours` | 3 | the backlog warning |
| `disk_warn_gb` | 2 | the disk warning |
| `shape_at` | `"02:00"` | when the daily tables are built, India time |
| `reshape_days` | 7 | how many days back they are rebuilt each night |

In `.env`: `CAPTURE_SHIP_ENABLED`, and when using a key, `CAPTURE_AWS_ACCESS_KEY_ID` and `CAPTURE_AWS_SECRET_ACCESS_KEY`.
