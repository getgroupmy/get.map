# get.map on the Mac mini

The Mac mini holds the whole map database (Postgres 17) and runs get.map on port 8600. The route servers
stay on the NAS and send their captures to the Mac mini over the office network. While the Mac mini is
away, they keep the captures in a folder on the NAS and send them when it's back. You, and GET.ride's
Supabase functions, reach get.map at **https://mapping.getcdn.link** through the Mac mini's own Cloudflare
tunnel ("GET.route Mac", the one that already carries waze / gmap / applemap.getcdn.link).

```
 NAS: get.route pool, traffic-scraper, get-route-apple ──LAN──► Mac mini :8600 (get.map) ──► Postgres 17
      (each keeps a capture spool on the NAS while the Mac is away)      ▲                       │
 Mac: gmap / applemap servers ──localhost──────────────────────────────┤                       │
 You, Supabase ──https──► mapping.getcdn.link ──(GET.route Mac tunnel)──┘                       │
                                                         nightly backup, checked ──► NAS share ◄┘
```

## 1. Prepare macOS (once)

- **A fixed address:** in the router, reserve an IP for the Mac mini (e.g. `192.168.1.50`).
- **Never sleep, and start again after a power cut:**

  ```bash
  sudo pmset -a sleep 0 disksleep 0 displaysleep 10 autorestart 1 womp 1
  ```

  (System Settings › Energy: "Prevent automatic sleeping" and "Start up automatically after a power failure".)
- **Log in by itself after a restart:** get.map and Postgres run as your user's launchd agents, so they start
  when that user logs in. Make a dedicated user (e.g. `getmap`) and turn on automatic login for it (System
  Settings › Users & Groups). macOS only allows automatic login with **FileVault off**. If you keep FileVault
  on, someone must type the password after every power cut, and until then nothing is captured. The route
  servers drop captures while the Mac is down; fares themselves are never affected.
- **A small UPS** for the Mac mini (and the NAS) avoids most of these restarts.
- **Updates:** turn off automatic macOS restarts for updates (System Settings › General › Software Update ›
  ⓘ). Install updates by hand on a quiet night.

## 2. Install

```bash
git clone https://github.com/getgroupmy/get.map.git ~/getmap/app
bash ~/getmap/app/deploy/macmini/setup.sh
```

This installs Postgres 17 and Python, tunes Postgres (`postgresql-getmap.conf`, sized for 16 GB of memory;
the file says what to change for 24 or 32 GB), creates the `getmap` database and applies the migrations.
It writes `~/getmap/getmap.env` with a new `CAPTURE_API_KEY` and starts get.map (port 8600) plus a nightly
backup at 03:30. Check it:

```bash
curl -s -H "X-Capture-Key: $(grep ^CAPTURE_API_KEY ~/getmap/getmap.env | cut -d= -f2)" localhost:8600/health
```

macOS asks once whether Python may accept incoming connections: allow it.

## View the data

Open **https://mapping.getcdn.link** from anywhere (it goes straight to the viewer), or
http://192.168.1.50:8600/ui on the office network. Sign in as `admin` with the `UI_PASSWORD` from
`~/getmap/getmap.env`. `setup.sh` makes one and prints it. On the Mac mini itself, http://localhost:8600/ui
works too.

| Tab | Shows |
|---|---|
| Overview | Searches, routes and failures over time, by app; totals; database and disk; the capture service's state |
| Map | Speed cameras (arrow = direction checked), traffic lights, jams (coloured by level), incidents and places, for the area on screen |
| Searches | Every search with filters (app, request, text, failed only). Click one for its places, routes, weather and the raw answer if one was kept. |
| Routes | Every route: time, distance, traffic, lights, cameras, weather. Click one for its map, every camera on the way (and whether it applies to that direction) and every traffic light. |
| Places | Every place with latitude and longitude, most searched first |
| Cameras & lights | All speed cameras (limit, direction, how often they're on quoted routes) and traffic lights |
| Traffic | When it jams (day × hour), the worst streets, every jam reading, Waze incidents |
| Weather | Readings with time and a summary by condition |
| Storage | Database size against the limits, size per week, retention |

Every table has **Download CSV** (up to 50,000 rows) to open in Excel or Google Sheets. The viewer only
reads: it opens the database read-only, so it can't change or delete anything.

`mapping.getcdn.link` is already set up: a public hostname on the "GET.route Mac" tunnel →
`http://localhost:8600`, plus its DNS record. The viewer always asks for the password there, even though
the tunnel connects from the Mac itself.

**Cloudflare Access is on**, as a second lock in front of that password. The Access application
"get.map viewer" (Zero Trust › Access › Applications) covers `mapping.getcdn.link/ui` and
`mapping.getcdn.link/api/ui`. It uses the reusable "GET.route admins" policy, which also protects
`applemap.getcdn.link/admin` and `sms.getcdn.link/admin`. So opening the viewer from outside takes two steps:

1. Cloudflare's sign-in: a one-time code by email, then 24 hours signed in.
2. The viewer's own `admin` password.

- **Adding someone:** put their email in that policy (Zero Trust › Access › Policies). That also lets them
  into the Apple Maps and SMS consoles. For the viewer alone, give the application its own policy instead.
- **Left open on purpose:** `/capture` and `/health`. GET.ride's Supabase functions send captures to
  `/capture` with the capture key, and `/capture` refuses anything without it.
- **On the office network:** `http://<mac-mini-ip>:8600/ui` doesn't go through Cloudflare, so only the
  password applies there.

## 3. Connect the route servers

get.route, get.route.backup and get.route.apple already include the capture
([docs/INTEGRATION.md](../../docs/INTEGRATION.md)). Each only needs two settings.

**On the NAS**, in each project's `deploy/nas/.env` (get.route: `GET.route/deploy/nas/.env`):

```
GETMAP_URL=http://192.168.1.50:8600
GETMAP_KEY=<CAPTURE_API_KEY from ~/getmap/getmap.env>
```

Then pull and restart each project: `sudo docker compose up -d --build`. Each compose file mounts a
`getmap-spool` folder next to it. Captures wait there while the Mac mini is off, asleep or being updated,
up to 1 GB per server (`GETMAP_SPOOL_MB`), and are sent within a minute of it coming back. Every capture
has its own id, so nothing is stored twice.

**On the Mac mini** (gmap and applemap servers, `deploy/mac/.env` in get.route.backup and
get.route.apple): `GETMAP_URL=http://localhost:8600` and the same `GETMAP_KEY`, then restart them.

Check: each server's `/health` (with its key) shows `getmap`: `enabled`, `sent` and `spooled`. get.map's
Searches tab shows new rows by app.

## 4. Let GET.ride's Supabase functions reach it

They use the same address: set the Supabase secrets `GETMAP_URL=https://mapping.getcdn.link`, `GETMAP_KEY`
and `GETMAP_CLIENT_SALT` as in the integration guide. Every capture must carry `X-Capture-Key`.

## 5. Backups to the NAS

1. On the NAS, make a shared folder (e.g. `backup`) and a user that can write to it.
2. On the Mac mini, use Finder › Go › Connect to Server › `smb://NAS_IP/backup`. Tick "Remember this password
   in my keychain", then drag the mounted share into System Settings › General › Login Items so it mounts
   at every login.
3. In `getmap.env`: `BACKUP_DIR=/Volumes/backup/getmap` and `BACKUP_SMB_URL=smb://NAS_IP/backup`.

Every night at 03:30, `backup.sh`:

- mounts the share again if it dropped (`BACKUP_SMB_URL`, with the password from the keychain);
- refuses to write to the Mac's own disk when the share is missing;
- dumps the database without the raw answers, compressed;
- reads the dump back with `pg_restore --list` before counting it;
- copies `getmap.env` next to it as `getmap.env.backup` (the keys, so a restore can use them);
- keeps the newest 7.

It writes `~/getmap/backup-status.json`. The viewer's **Storage** tab shows **NAS backup: OK**, or **Late**
when the last good one is more than 36 hours old, or **Failed** with the reason. `/health` (with the key)
shows the same under `backup`. The log is `~/getmap/logs/backup.log`. To run it now:
`launchctl kickstart gui/$(id -u)/com.getride.getmap-backup`.

**Keep a second copy away from the NAS.** A NAS share protects against the Mac mini failing, not against
the office losing both. In Synology Hyper Backup (or Snapshot Replication), add a nightly task for the
`backup` share to a USB disk or a cloud target. Include the route servers' own data while you are there:

| On the NAS | What it is |
|---|---|
| `backup/getmap/` | get.map's dumps and settings (above) |
| `get.route.apple/deploy/nas/data/` | the Apple Maps server's apps, keys, users and logs |
| `get.route.apple/deploy/nas/secrets/`, every `deploy/nas/.env` | keys and settings needed to start the servers again |
| `*/deploy/nas/getmap-spool/` | captures waiting for the Mac mini; usually empty |

To restore:

```bash
createdb getmap_restore && pg_restore -d getmap_restore /Volumes/backup/getmap/getmap-YYYYMMDD-HHMM.dump
```

Once the database is over ~100 GB, a nightly full dump takes a long time. Then switch to pgBackRest
(incremental backups and WAL archiving to the NAS).

## Day to day

| | |
|---|---|
| Logs | `~/getmap/logs/getmap.log`, `~/getmap/logs/backup.log` |
| Restart get.map | `launchctl kickstart -k gui/$(id -u)/com.getride.getmap` |
| Update | `cd ~/getmap/app && git pull && ~/getmap/venv/bin/pip install -r requirements.txt`, then restart |
| Storage | `~/getmap/venv/bin/python -m getmap.retention` (what would be dropped; `--apply` to do it now) |
| Database size | `psql -d getmap -c "select table_name, pg_size_pretty(sum(bytes)) from map.partitions group by 1"` |

## Out of space?

You can't run out: the disk guard (in get.map, hourly) drops the oldest weeks when the database passes
`MAX_DB_GB` (300) or free space falls under `MIN_FREE_DISK_GB` (80). It drops raw answers first, then old
traffic, then old searches, and it never drops the current week. To keep more history, add an external
USB4 / Thunderbolt NVMe SSD (2-4 TB) and move Postgres onto it:

1. Stop Postgres: `brew services stop postgresql@17`.
2. Copy the data directory to the SSD with `rsync -a`.
3. Point Homebrew's `postgresql@17` plist at the new data directory, then start Postgres again.
4. In `getmap.env`, set `DISK_PATH=/Volumes/<ssd>` and raise `MAX_DB_GB`.

See [docs/STORAGE.md](../../docs/STORAGE.md) for how much a day takes.
