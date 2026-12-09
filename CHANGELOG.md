# Changelog

Notable changes to this repository, newest first.
Format loosely follows [Keep a Changelog](https://keepachangelog.com/).
History before November 2026 is in `git log`.

## [Unreleased]
### Added
- `notes/xmaslights/govee_proof.py --step palette`: shows mixed colours
  (turquoise, cyan, purple, magenta, pink, ...) on the Govee string two
  ways, whole string with the documented `colorwc` and one per bulb with
  `ptReal`, to find out why some colours that render on the tree don't
  on the Govee string. `--step compare` alternates the two for each
  colour (A `colorwc`, B `ptReal`, 3 s each, twice), or for chosen
  colours with `--colour R,G,B`.
- Synced lights: devices playing the same pattern share a time origin, so
  the tree and the Govee string show the same point of it at the same
  moment, each at its own frame rate. Playing a pattern that the other
  device is already running joins its clock; a new **Play on both**
  button (`POST /xmaslights/api/activate` with `device=all`) starts it on
  both together; restarts resume all devices in step, and changing a
  layout keeps the clock. New starter pattern `colour-cycle` (rainbow with
  `spread` 0: one colour at a time, one Govee message a frame).
- Govee status check: `govee.query_status()` asks the string for
  `devStatus` (reply on UDP 4002), and the light manager does so every
  60 s. The `/xmaslights` page says whether the string is answering and
  warns to check LAN Control in the Govee app when it isn't (the string
  has been seen to switch LAN Control off by itself); the status JSON has
  `answering` and `check_error`. While the app runs, port 4002 is briefly
  bound once a minute, so `govee_proof.py --step status` may find it busy.
- Tree geometry (issue #4, stage 5): `quart_app/xmaslights/layout.py`
  places each pixel at a height (0-1) and angle round the tree from a
  layout of vertical zig-zag runs (pixels, angle, up, optional low/high),
  stored per device under `xmaslights/layout/<device>` in
  `data.mqtt_messages` and edited on the `/xmaslights` page
  (`POST /xmaslights/api/layout`; `{"runs": []}` clears it). New pattern
  types `rise` (band moving up), `sweep` (band going round) and `ruler`
  (measuring aid: count markers, or each run's bottom/top pixel), and
  `rainbow` gains `axis` (`chain`, `height`, `angle`). With no layout the
  chain is one run going up, so nothing breaks before measuring. New
  starter patterns: `ruler`, `ruler-runs`, `rising-gold`, `sweep-red`,
  `rainbow-up`. Changing a layout restarts a playing pattern with it.
  Tests in `tests/quart_app/test_xmaslights_layout.py`.
- Christmas lights page `/xmaslights` (issue #4, stage 4), open to the LAN
  without login and linked from the landing page: per device (tree,
  Govee) play a pattern, stop (WLED returns to its own effect) or black
  out (a built-in `blackout` pattern that keeps streaming black at 2 fps,
  since WLED reverts to its own effect a few seconds after DDP stops; it
  is saved as the active pattern, so it survives a restart); create, edit
  and delete patterns as JSON. Actions are POSTed forms
  under `/xmaslights/api/...`; `GET /xmaslights/api/status` returns JSON.
  `xmaslights/manager.py` runs one player task per configured device,
  started from `before_serving`. Startup seeds the starter patterns
  whether or not any light is set up; the manager resumes
  each device's active pattern after a restart, switches patterns without
  a blackout, caps a pattern's fps at the device's, and records a failing
  device's error without affecting the other. Shutdown stops the players
  without a blackout. The app starts normally with no hosts set or no
  database. The status JSON includes each device's `frames` count, which
  climbs while a pattern plays (a quick check that the app is sending).
  The `warm-white` starter is `[255, 180, 110]`; the first value,
  `[255, 140, 40]`, looked like WLED's default orange. Takes effect after
  `docker compose up -d quart_app` with `WLED_HOST`/`GOVEE_HOST` in
  `compose/.env`. Tests in `tests/quart_app/test_xmaslights_app.py`.
- Pattern storage `quart_app/xmaslights/store.py` (issue #4, stage 3):
  patterns and each device's active pattern are rows in the existing
  `data.mqtt_messages` table (no new tables), on topics
  `xmaslights/pattern/<name>` and `xmaslights/active/<device>` (`tree`,
  `govee`). Rows are append-only, the newest per topic wins, and
  `{"deleted": true}` removes a pattern. Shared validation (name
  `a-z0-9-`, known type, params as JSON up to 4 KB, optional fps 1-60);
  rows read back that don't validate are ignored. Starter patterns are
  seeded by name: each one whose name has never been used is added at
  startup, so deleted or edited ones are left alone. Not wired into the app yet
  (stage 4). Tests in `tests/quart_app/test_xmaslights_store.py`.
- Light library `quart_app/xmaslights/` (issue #4, stage 2), standard
  library only: DDP packets and sender for the WLED tree (`ddp.py`), Govee
  ptReal packets and a sender that sends only changed bulbs grouped by
  colour and holds off the next frame to stay under a message limit
  (`govee.py`; 20 messages/s, so a chase keeps 10 fps and a rainbow
  slows to 1-2 fps), pure pattern functions `solid`, `chase`, `rainbow`,
  `twinkle` (`patterns.py`), device settings from environment variables
  (`config.py`) and a monotonic-clock frame loop (`player.py`). Not wired
  into the app yet (stage 4). New optional variables on the `quart_app`
  service, documented in `compose/env_example`: `WLED_HOST`,
  `WLED_DDP_PORT`, `WLED_PIXEL_COUNT`, `WLED_FPS`, `GOVEE_HOST`,
  `GOVEE_PORT`, `GOVEE_BULB_COUNT`, `GOVEE_FPS`,
  `GOVEE_MAX_MSGS_PER_SEC`. Tests in
  `tests/quart_app/test_xmaslights.py`.
- `notes/xmaslights/ddp_proof.py` (issue #4, stage 0): standalone,
  standard-library script that streams DDP frames to the WLED tree
  controller to check colour order, pixel count and string joins, then
  runs a chase. `--dry-run` prints packet headers without sending. No app
  or container changes.
- `notes/xmaslights/govee_proof.py` (issue #4, stage 0b): standalone,
  standard-library script for the Govee H702A string over LAN UDP: whole-
  string colours (documented `colorwc`), per-bulb colour order and
  direction check and a bulb bounce at decreasing delays (undocumented
  `ptReal`), plus an optional `devStatus` query. `--dry-run` prints the
  messages and packets without sending.
- Read-only JSON temperature API in `quart_app/blueprints/api.py` for the
  M5Stack Tab5 display (issue #2), open to the LAN like the charts:
  `GET /api/sensors` (latest reading per sensor, same rows as the landing
  page) and `GET /api/temperature/zigbee/<name>` /
  `GET /api/temperature/shelly/<device>` (`?hours=` 1-720, default 24;
  `?points=` 10-1000, default 300). Points are `[epoch seconds UTC, °C to
  2 dp]`, oldest first, thinned to at most `points` + 1 with the newest
  reading always kept. Responses send `Cache-Control: max-age=30`. No
  writes and no light control; the `/api/light/...` routes stay Pi-only.
  Tests in `tests/quart_app/test_api.py`. Takes effect after
  `docker restart quart_app`.
- Backup cleanup in `postgres/quart/app.py`: after each successful dump,
  `data_dump_*` / `data_data_only_*` `.sql` and `.zip` files older than
  `BACKUP_KEEP_DAYS` (default 30) are deleted from `/backups`, based on the
  timestamp in the filename. The newest backup of each type is always kept
  and no other files are touched. Deleted names are returned in the
  response's `deleted` field (and so logged by `pg-dump-trigger.sh`).
  Takes effect when the Postgres container restarts.
- Test suite for `quart_app` under `tests/quart_app/` (routes, MQTT
  listener, DB writes, Home Assistant calls, temperature and presence
  plots). All external services are faked. Run with `python3 -m pytest`
  after `pip install -r quart_app/requirements-dev.txt`.
- `pytest.ini` and `quart_app/requirements-dev.txt`.
- Docker test runner: `tests/Dockerfile` and `tests/run-tests-docker.sh`
  run the tests in an isolated container (no network, read-only mounts) and
  write timestamped reports to `test-results/`. Setup in `tests/README.md`.
- Tests for the health container under `tests/health/`: behaviour of
  `ha-health-monitor.sh`, `pg-dump-trigger.sh`, `net-connectivity-check.sh`,
  `net-speedtest-daily.sh` and `mqtt-publish.py` with all external commands
  stubbed, plus checks that the Dockerfile, crontab and scripts fit together.
- Tests for the Postgres backup app (`postgres/quart/`) under
  `tests/postgres/`: both dump endpoints, failure handling, the
  last-backup timestamp helpers, and DB pool setup. `pg_dump`, `zip` and
  the pool are faked.
- Home Assistant automation "Andrew Bedroom Radiator night quiet"
  (`id: '1796256000001'`) in `/opt/data/home_assistant/config/automations.yaml`
  (outside this repository): sets `climate.andrew_bedroom_radiator`
  (SONOFF TRVZB) to `off` at 23:00 and back to `heat` at 07:00, so the
  valve motor doesn't buzz overnight. Backup of the previous file is
  `automations.yaml.bak` in the same directory.
- Home Assistant automation "Fermenting House heater"
  (`id: '1796256000002'`) in `/opt/data/home_assistant/config/automations.yaml`
  (outside this repository): holds the fermenting house at 22 °C by
  switching the 5 W heater pad plug (`switch.fermenting_house_heater_plug`) on
  below 21.7 °C and off above 22.3 °C, using the SONOFF probe
  (`sensor.fermenting_house_thermometer_temperature`). The heater is switched off
  if the probe is unavailable or silent for 2 hours. Re-checks every 5
  minutes and on HA start / automation reload.
- Temperature chart for Zigbee2MQTT devices in `quart_app`:
  `/temperature/zigbee/<friendly name>` charts the `temperature` readings
  stored for topic `zigbee2mqtt/<friendly name>`, using the same page as the
  Shelly chart. Optional `?target=22` draws a dashed setpoint line, e.g.
  `/temperature/zigbee/Fermenting%20House%20Thermometer?target=22`. The
  Shelly route `/temperature/<device>` is unchanged. Tests in
  `tests/quart_app/test_plots.py`.
- Claude Code skill `.claude/skills/quart-chart/SKILL.md`: how charts in
  `quart_app` get their data, the existing routes and template to reuse,
  and the testing and changelog steps for adding a new chart.
- `quart_app` landing page at `/`: lists every Zigbee2MQTT or Shelly
  device that reported a temperature in the last 24 hours, with its latest
  value and a link to its chart, plus a link to `/presence`. Setpoint lines
  for linked charts come from `TARGETS` in `quart_app/blueprints/home.py`
  (Fermenting House Thermometer: 22 °C). Tests in `tests/quart_app/test_home.py`.
  The temperature and presence chart pages link back to it ("← All charts").
- Off-site backup: `backup/offsite-backup.sh` packs the data needed to
  rebuild the Pi (HA config, Zigbee2MQTT, OTBR, Matter, ESPHome,
  `compose/.env`, Blockly programs, Jupyter, latest Postgres dump),
  encrypts it with gpg and uploads it to Google Drive with rclone, keeping
  the newest 14. Setup, cron line and restore steps in `backup/README.md`.
  Not active until set up on the host. Tests in `tests/backup/`; the
  Docker test runner now mounts `backup/` (re-run its `install` line).

### Changed
- `chase` gains optional `lap_seconds` (time for the head to travel the
  whole chain) and `length_share` (tail as a share of the chain), which
  override `speed`/`length` so one pattern looks alike on the 50-pixel
  tree and the 15-bulb Govee string, and `fade` (`false`: crisp, two
  colours, so each step changes just 2 Govee bulbs). The old pixel-based
  `red-green-chase` was too fast on the tree and, with a fading 10-bulb
  tail moving 20 bulbs/s, more than the Govee string could keep up with.
  The `red-green-chase` starter is now `length_share` 0.2, `lap_seconds`
  12, `fade` false (affects new databases; edit the stored pattern on the
  page to update an existing one).
- Govee: when every bulb is the same (non-black) colour, the sender sends
  one documented `colorwc` message instead of `ptReal`. Turquoise and
  purple render correctly with `colorwc` on this string; with `ptReal`
  they didn't seem to. This covers `colour-cycle`, `solid` and a shared
  colour in **Play on both**; patterns with a different colour per bulb
  still use `ptReal`, and black still uses `ptReal`. The palette test
  gains a whole-string `ptReal` pass for a direct comparison.
- Issue #4 (Christmas lights) scope, as decided: the Docker stack is
  unchanged (everything runs in `quart_app`; only environment variables
  added); patterns, active selections and layouts live in the existing
  `data.mqtt_messages` table, with no new tables; no MQTT control; all
  `quart_app` pages are open to the home Wi-Fi without login. Hardware
  results from stages 0/0b: DDP to the WLED tree at 30 fps works; Govee
  per-bulb `ptReal` works, smooth at 10 fps (20 messages/s) and not at
  15 fps, hence `GOVEE_FPS=10` and `GOVEE_MAX_MSGS_PER_SEC=20`. Stage 6
  (WLED built-in effects via its JSON API) was dropped.
- `AGENTS.md`: new Environment section (Mac with VS Code connected to the
  Pi, login as `pi5ha`, containers run as root via `sudo su`, agent runs
  as `claude`; the agent's `gh` has a read-only fine-grained token for
  reading issues/PRs and `git fetch`; GitHub writes and root-only output
  are handed to the operator via the scratchpad), and a note that all
  `quart_app` pages are LAN-open without login by choice. The quart-chart
  skill's access rule now says the same instead of "state-changing routes
  must be Pi-only".
- `quart_app` chart code shared with the new JSON API, no change to the
  pages: the history query is now `HISTORY_SQL` and point thinning is
  `thin()` in `blueprints/temperature_plot.py`; the landing-page query is
  `LATEST_SQL` and its sensor list comes from `latest_sensors()` in
  `blueprints/home.py`.
- `quart_app` is now reachable from the LAN on port 5000: `main.py` binds to
  `QUART_HOST` (default `127.0.0.1`), set to `0.0.0.0` for the `quart_app`
  service in `compose/ha_compose.yml`. Light control (`/api/light/...`,
  `/ui/light/...`) has no login, so it now returns 403 unless the request
  comes from the Pi itself (`127.0.0.1` / `::1`). Needs a container
  recreate (`docker compose up -d quart_app`) to pick up the new variable.
- `quart_app`: the JSON status response moved from `/` to `/status`.
- Health scripts: log, state and venv paths can be overridden by
  environment variables (`LOGFILE`, `STATE_DIR`, `MAX_LOG_SIZE`, `VENV_DIR`,
  `STATE_FILE`) for testing. Defaults are unchanged.
- Test runner mounts `health/` and allows executables in its `/tmp`.
- `postgres/quart/app.py`: backup directory can be overridden with
  `BACKUP_DIR` for testing; default is still `/backups`.
- Test runner also mounts `postgres/quart/` (read-only). Reinstall
  `/usr/local/bin/run-app-tests` to pick this up.

### Fixed
- Govee rainbow showed only blues and greens: a frame with many colours
  was sent as one burst of up to 15 messages, the string dropped most of
  them, and the colours were sorted so that the red-free ones always went
  first. `GoveeSender` now sends at most 2 messages per frame (as in the
  bounce test that worked) and keeps the rest pending for the next
  frames, longest-waiting bulbs first, so every bulb gets its turn (a
  15-colour frame takes about 0.75 s to reach every bulb). With
  `combine=True` up to 12 colours share one message (other Govee lights
  took 18 and dropped 24), but on this H702A the combined bounce test
  left stray bulbs lit, so `combine` stays off.
- Govee string sometimes ignored Blackout (and could miss any change):
  the sender only sends changed bulbs and the device never acknowledges,
  so one lost message was never repeated, and a new pattern's first frame
  went out straight after the previous frame's burst, over the ~20
  messages/s the string copes with. `GoveeSender` now resends the whole
  frame every 2 s (one message for a blackout) and exposes `ready_at`;
  `play()` waits for it before a new pattern's first frame. Takes effect
  after `docker restart quart_app`.
- `postgres/quart/app.py` ran `pg_dump -U pi5ha` with a hard-coded user
  (and a `PGUSER=pythonuser` that `-U` overrode). It now uses
  `POSTGRES_USER`, which compose passes in from `compose/.env`; if it is
  missing, the endpoint returns 500 without running `pg_dump`. Takes
  effect when the Postgres container restarts.
- `postgres/quart/app.py` never closed the DB pool on shutdown: it imported
  `db_pool` by value (always `None`). It now reads `db.db_pool`, closes it,
  and clears it. Takes effect when the Postgres container restarts.
- `POST /api/light/<entity>/set` returned an unhandled 500 when `state` was
  not a string (e.g. `1`, `null`) or the body was a JSON list; it now
  returns 400.
- `/ui/light/<entity>` inserted the entity ID from the URL into the page
  unescaped, so a crafted link could run script on the page. It is now
  HTML-escaped in the page text and safely encoded in the script.
- `net-speedtest-daily.sh` inserted the speedtest error text and server
  names into MQTT JSON payloads unescaped, so a quote or backslash produced
  invalid JSON. They are now escaped (control characters become spaces).
- The daily internet speed test was commented out in `health/health-crontab`
  and never ran. It is now scheduled daily at 03:17, logging to
  `/var/log/net-speedtest-daily.log`. Takes effect when the health
  container is rebuilt.
- The health image loaded `health-crontab` both into `/etc/cron.d/` and as
  root's user crontab. The user-crontab copy treated the `root` column as
  the command, so a failing duplicate of every job ran on schedule. The
  file is now installed only in `/etc/cron.d/`. Takes effect on rebuild.

### Removed
- Home Assistant light API in `quart_app` (issue #4, stage 1):
  `blueprints/hass.py` (`/api/light/<entity_id>/set`, `/toggle`,
  `/get_state` and `/ui/light/<entity_id>`) and its tests deleted, and
  `HASS_URL`/`HASS_TOKEN` removed from the `quart_app` service in
  `compose/ha_compose.yml`. The routes now return 404. Lights will be
  controlled from the new `/xmaslights` page instead. All quart_app pages
  are open to the LAN without login, by choice. Takes effect after
  `docker compose up -d quart_app` (recreate, to drop the variables).
- Unused database connection pool in the Postgres backup app:
  `postgres/quart/db.py` deleted, and the startup/shutdown hooks that
  opened 5–20 idle connections removed from `app.py`. Backups only ever
  used `pg_dump`. The app no longer needs `POSTGRES_PASSWORD` at startup.
  Takes effect when the Postgres container restarts.
- Debug `print` calls in `quart_app/blueprints/hass.py`.

## 2026-11-24
### Added
- `AGENTS.md` with working rules for coding agents; `CLAUDE.md` symlinks to it.
- `.claude/settings.json` permission rules for Claude Code.

### Changed
- `.gitignore` extended for Home Assistant secrets and runtime data
  (`secrets.yaml`, `.storage/`, keys, databases, backups, `data/**`).
- `AGENTS.md` rewritten: scoped to the repository's real location, added a
  repository layout, marked `data/` and tracked files that may hold
  credentials (`postgres/init.sql`, `postgres/pg_hba.conf`,
  `mosquitto/mosquitto.conf`) as sensitive, separated untrusted input from
  secrets, and listed the allowed local checks.
- `.claude/settings.json` rewritten: rule paths fixed (`./` for repo
  paths, `//` for absolute paths), reads and edits of secrets and `data/`
  denied, Docker/sudo/systemctl/network commands and `git commit`/`git push`
  blocked.

## 2026-11-14
### Changed
- `compose/ha_compose.yml` updated.

## 2026-11-07
### Added
- Presence page: `quart_app/blueprints/presence_plot.py` and
  `quart_app/templates/presence.html`.
- `health/rebuild.sh` helper for rebuilding the health container.

### Changed
- `quart_app/main.py` registers the presence page.
- `health/Dockerfile` updated.
