# Audio worker hosting

## Current AWS deployment

As of December 6, 2026, the worker runs on an AWS Lightsail Ubuntu 24.04 instance in `us-east-1`: 2 GB RAM, two shared vCPUs, 60 GB disk, and IPv4 at $12/month. Render continues to serve the portal. YouTube extraction uses yt-dlp 2026.12.06, a dedicated signed-in session, and Cloudflare WARP in local proxy mode. This combination passed full-file download and decoding of the failed recording, Spotify metadata matching, and ten-track radio probes. These checks do not establish listener audio quality in Discord.

Direct IPv4 and IPv6 initially worked at different times, so the worker has a dual-stack bridge and supports bounded, cached route checks. Both direct routes subsequently failed. The WARP overlay now selects the authenticated proxy path and disables those direct checks. Only yt-dlp uses the proxy; the host's default routes and Discord, Spotify, SSH, and portal traffic stay direct. No public inbound port is opened.

Lightsail launch scripts are shell scripts, not raw cloud-config YAML. Do not pass `deploy/worker-cloud-init.yaml` directly as Lightsail user data. Configure Docker, Compose, private storage, and swap with equivalent shell commands, then use the deployment checks below.

The restored backup preserves server volumes and radio settings but contains no queued tracks. Expired website sessions were not restored, so users must authorize again. The worker does not automatically join voice after startup.

### Signed-in YouTube extraction

Export only YouTube cookies from a dedicated account into Netscape format, transfer them over SSH, and keep the master at `/etc/bap-bot/youtube-cookies.txt` as root mode `0600`. Never commit cookies or include them in an image, user data, or logs. Keep the dedicated browser session closed after export. Sessions can expire and require renewal; review the upstream [YouTube cookie guidance](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies), including account restrictions.

Publish a separate copy at `/var/lib/bap-bot/youtube-auth/youtube-cookies.txt`: directory owner/group `root:1000`, mode `0750`; file owner/group `1000:1000`, mode `0400`. Install `deploy/yt-dlp-cookie-wrapper.py` with executable mode `0755`. The current AWS deployment uses all four Compose files:

```sh
sudo docker compose -f deploy/worker.compose.yaml -f deploy/worker.cookies.compose.yaml -f deploy/worker.ipv6.compose.yaml -f deploy/worker.warp.compose.yaml up -d --no-build
```

The overlay mounts the wrapper and cookie directory read-only. Each extractor gets its own anonymous in-memory cookie copy; cancellation releases it even on SIGKILL. Cookie updates are never written back by concurrent extractors. SSH, Discord, Spotify, and portal connections retain their normal routes. To renew cookies, replace the validated master and atomically replace the published file within the mounted directory, preserving ownership/mode. Subsequent extractor calls read the new session without a worker restart.

`worker.ipv6.compose.yaml` creates `bap-bot_dualstack`, with Docker-managed IPv4 and private IPv6 subnets and outbound masquerading. The host must already have working IPv6. `YOUTUBE_IP_FAMILY=auto` enables the wrapper's route checks; `4` or `6` pins one family, and an unset/empty value leaves address selection to yt-dlp. Invalid values are rejected. Hosts without IPv6 should omit this optional overlay and validate their available route before activation. Include the overlay in future Compose operations so recreation retains the configured network.

When no proxy is configured, automatic checks use a small cookie-free request to the YouTube player API, with a three-second limit per family and six seconds shared across lock waiting and probes. Results are cached for 60 seconds in a private directory under `/tmp`; concurrent extractors share that result. A failed extractor can expire its matching route result after a short cooldown. If neither route responds successfully, the wrapper retains its previous choice and lets yt-dlp report the actual failure. It never retries or concatenates a partially downloaded audio stream. These transport checks cannot establish that a recording or login session is valid; repeat authenticated full-file checks after an access failure.

### YouTube-only WARP proxy

The WARP client must use **proxy** mode on `127.0.0.1:40000`, with its existing registration connected. Enable `warp-svc.service` at boot. Do not switch the host to full-tunnel mode. `deploy/bap-youtube-proxy.socket` and `.service` use systemd's socket proxy to forward connections from the bot bridge at `172.20.0.1:40001` to that loopback listener. The socket accepts the Docker subnet only, publishes no public listener, and limits concurrent connections to 64. Install both units in `/etc/systemd/system`, run `systemctl daemon-reload`, and enable `bap-youtube-proxy.socket`.

These units and the Compose overlay are configured for the existing `bap-bot_dualstack` gateway `172.20.0.1` and subnet `172.20.0.0/16`. Before recreating the network or deploying elsewhere, inspect its IPAM settings and update both the socket address/subnet allowlist and `YOUTUBE_PROXY_URL` together. `FreeBind=yes` permits boot before Docker restores the bridge; it does not select a new gateway automatically.

`YOUTUBE_PROXY_URL=socks5://172.20.0.1:40001` makes the wrapper skip direct route probes and family flags. URLs must be credential-free supported proxy endpoints with an explicit port. yt-dlp's `socks5` URL handling uses remote DNS. If WARP is unavailable, extraction fails through that proxy rather than silently using a blocked direct route. Check `warp-cli --accept-tos status`, the socket service, and a complete authenticated audio download after updates. WARP's saved connection was also verified across a daemon restart. No proxy route guarantees indefinite acceptance by YouTube.

Run the isolated Linux tests inside the candidate image's yt-dlp Python environment:

```sh
/opt/yt-dlp/bin/python test/yt_dlp_cookie_wrapper_test.py deploy/yt-dlp-cookie-wrapper.py
```

The tests use synthetic cookies and no network. Their temporary fixture executable requires an executable temporary filesystem; the production worker's `/tmp` remains non-executable. Before activation, also repeat the authenticated full-download probe using the exact published wrapper, image, and read-only mount.

## Initial hosting shortlist

The original sub-$5 shortlist was checked September 9, 2026 after Render returned `YOUTUBE_REQUEST_BLOCKED`. The first VM deployment used RamNode Premium; the historical details below are retained for reference. Spotify supplies metadata and still depends on YouTube audio, so changing Spotify credentials does not resolve a YouTube host restriction.

| Candidate | Monthly price before tax/extras | Memory | Why consider it |
| --- | --- | --- | --- |
| [RamNode Lite 1GB with IPv4](https://ramnode.com/products/cloud-vps) | $2 VM + $2 IPv4 = **$4** | 1GB | Preferred test: more memory, OpenStack API and cloud-init |
| [Vultr regular cloud](https://api.vultr.com/v2/plans?type=vc2&per_page=500) | $3.50 | 512MB | API automation; current small plan lists EWR availability |
| [DigitalOcean Basic](https://www.digitalocean.com/pricing/droplets) | $4 | 512MiB | Straightforward API and hourly testing, but less memory |

RamNode includes 15GB NVMe and 500GB transfer with that Lite plan. Its [billing FAQ](https://ramnode.com/support/documentation/cloud-vps/billing-faq) describes card auto-pay and prepaid credit; prepaid has a $10 initial minimum. Checkout must confirm any initial charge, applicable tax, plan availability, and the IPv4 total. Do not enable backups, extra volumes, or other paid add-ons without accounting for the strict monthly budget. Monitor transfer usage.

Public YouTube audio and Spotify matching have passed probes on the assigned RamNode LAX IP. Datacenter addresses can still be blocked by YouTube later. Validate playback from the actual host before any future migration; a short probe does not establish uninterrupted access or listener audio quality.

## Account access

Create the account at [RamNode signup](https://cloudorder.ramnode.com/), then obtain access to its Cloud Control Panel. Billing/client-area credentials and Cloud Control Panel credentials are different. The [documented API setup](https://ramnode.com/support/documentation/cloud-vps/api-access) uses an Identity API v3 OpenStack RC file downloaded from the username menu. Prefer project-scoped application credentials if available; otherwise use the documented password authentication. Read the real endpoint, project, and region from the downloaded file rather than copying examples.

Keep cloud credentials in an ignored local file, never chat, Git, container images, or cloud-init user-data. Provisioning can then be automated through OpenStack and SSH. One VM is sufficient; the bot's worker makes an outbound connection to the portal, so it does not require a public web server or additional domain.

## Prepare and test the VM

Use Ubuntu 24.04 with at least 1GB RAM, an injected SSH public key, and [deploy/worker-cloud-init.yaml](../deploy/worker-cloud-init.yaml). It installs Docker/Compose, allocates 2GB swap, and prepares private directories. It does not start the bot. Apply a cloud firewall permitting SSH from the deployment machine, outbound HTTP/HTTPS, DNS and Discord UDP, and stateful return traffic. No inbound audio-worker port is needed.

After cloud-init finishes, copy or check out the reviewed repository commit on the VM. Build and probe **before transferring bot credentials or changing Render**:

```sh
sudo docker build -t bap-bot-worker:local .
sudo docker run --rm bap-bot-worker:local node scripts/probe-audio.mjs 'https://www.youtube.com/watch?v=VIDEO_ID'
```

Supply a real, ordinary public video. This access probe uses the media implementation's streaming adapter, reads a small audio sample, and discards it; it does not test the production worker's complete-file download path. Image building checks FFmpeg, Opus, and Discord encryption dependencies. Neither substitutes for listening in Discord. Test complete downloads and playback with several representative tracks and the reported failing song, then check memory/CPU under search, playlist import, and playback together. If YouTube refuses access, do not activate the worker.

## Activate after audio access passes

1. Preserve any existing queue and Spotify refresh-token rotation state **before replacing** the combined Render instance. `DATA_DIR/queues.json` and `.spotify-auth.json` hold that state. Free Render has no durable disk or SSH, so do not assume files can be recovered after redeploying. Reauthorize Spotify if necessary; do not silently discard requested songs.
2. Generate one random ASCII `WORKER_SECRET` of 32–256 characters, without spaces. Set Render `BOT_ROLE=portal` and that secret. Keep its Discord application ID, OAuth client secret, `SESSION_SECRET`, and existing HTTPS `PUBLIC_URL`. The portal does not need the Discord bot token or Spotify credentials in this role.
3. Deploy Render and wait until the old combined process has terminated. Do not run two copies of this Discord bot during migration.
4. Transfer a root-readable `/etc/bap-bot/worker.env` over SSH (mode 0600). Include `DISCORD_TOKEN`, `DISCORD_CLIENT_ID`, `WORKER_SECRET`, `WORKER_URL=https://discord-bap-bot.onrender.com`, and `PUBLIC_URL=https://discord-bap-bot.onrender.com`. Copy Spotify credentials/refresh token and any server/DJ restrictions. Never copy the local `PUBLIC_URL=http://localhost:3000` into production. The worker needs neither the OAuth client secret nor the portal session secret.
5. Restore preserved state into `/var/lib/bap-bot/data` with UID/GID 1000 and private permissions. Prepare the separate audio-cache directory if cloud-init has not already created it, then start the prepared service:

```sh
sudo install -d -m 0700 -o 1000 -g 1000 /var/lib/bap-bot/audio-cache
sudo docker compose -f deploy/worker.compose.yaml up -d --no-build
```

The Compose service sets the worker role, restarts after failure/reboot, limits memory and logs, and preserves data outside the container. Its filesystem is otherwise read-only and it publishes no ports. The configuration targets a 1GB VM; do not apply its memory limits unchanged to a 512MB host.

The worker downloads complete audio before playback, with up to three HTTP retries and three fragment retries and a failure on unavailable fragments. `AUDIO_DOWNLOAD_TIMEOUT_MS` defaults to 90,000 milliseconds and accepts 10,000–120,000. The first song can need a few seconds to download; the next two are prepared during the current song's final 120 seconds. Completed local preloads do not expire while retained in that window, including when the preceding song lasts an hour. Provider/network failures after a successful download cannot cut off the local recording, though local playback and Discord delivery still need observation.

Compose sets `AUDIO_CACHE_DIR=/var/cache/bap-bot` and mounts `/var/lib/bap-bot/audio-cache` there. It uses host disk, not the container's 128 MiB `/tmp` tmpfs or an in-memory whole-song buffer. Downloads are bounded to 128 MiB per file, 512 MiB total, and 16 files. Files are removed when playback ends or their source is discarded. Keep queue, sign-in, Spotify state, and performance-history backups in the separate `/var/lib/bap-bot/data` mount. Audio-cache files are disposable and do not need migration or backup. Outside Compose, `AUDIO_CACHE_DIR` defaults to `DATA_DIR/.audio-cache`; exclude that subdirectory from state backups.

Verify portal health reports `botReady: true`. Sign in, join voice, and test YouTube audio, Spotify matching, search selection, playlist import, shuffle, and reconnect after a portal restart. Discord playback must continue while the portal is disconnected. Unconfirmed actions are not retried automatically: refresh the queue before retrying. A successful migration requires that actual voice test; it has not happened yet.

For updates, build a reviewed commit, recreate the worker with Compose, and check logs/health. Keep one previous image for rollback and back up the small data directory. The portal reconnects automatically; a worker restart preserves the queue but requires `/join` to resume voice.

### Staying in voice while idle

New builds default to `IDLE_DISCONNECT_MS=0`, which keeps the bot connected when the queue is empty, playback is stopped, or there are no listeners. Explicit `/leave` and website Disconnect controls still work. Being removed from voice by Discord, a connection failure that cannot recover, and a worker shutdown are separate from idle departure.

For existing deployments, apply `IDLE_DISCONNECT_MS=0` in the private worker environment together with the updated image at a planned restart. Older images reject zero during configuration validation; do not stage zero in their active environment file before updating the image. Changing the environment file alone does not update the running process. A positive value from 10,000 to 3,600,000 milliseconds remains available to opt into idle departure.

For an existing VM upgrading to complete audio downloads, run the `sudo install -d` command above before the next planned worker recreation so Docker does not create a root-owned cache directory. Creating the directory alone does not interrupt playback. The new mount and code take effect when that planned recreation runs; leave the current worker running until then.

## Persistent website sign-in

Authenticated sign-ins last up to 30 days in the same browser. The worker stores encrypted records and logout revocations in `/var/lib/bap-bot/data/.portal-sessions.json`. Keep this file with the other data backups and keep Render's `SESSION_SECRET` unchanged. The worker does not receive that secret or plaintext login records.

Deploy workers with session-storage support before updating the portal. A portal restart, sleep, or worker restart preserves sign-ins; temporary worker disconnections return a retryable storage error. Static pages and health checks remain available. Users need to sign in once after upgrading from the former in-memory store, or after clearing cookies or rotating `SESSION_SECRET`.


## Performance history

Open the portal's **PLAYBACK HOST** panel as a server manager or DJ to inspect the audio VM. The panel is served through the authenticated worker connection; it requires no additional inbound VM port. Keep `.host-metrics.json` with data backups to retain the last 24 hours of performance history across worker recreation. It contains aggregate counters and fixed error codes, with no song titles or user IDs.

The former LAX host was **2 GB Premium: two shared vCPUs and an 80 GB disk**, upgraded at a quoted **$14/month including IPv4**. The AWS worker retains the Compose limit of 768 MiB RAM and 1,536 MiB including swap. Observe actual listening, searches, and preloading through the playback-host panel. Host CPU steal measures time denied by the hypervisor; container throttling measures quota pressure. The panel separates source/packet preparation, background preload failures, and natural-end-to-player-ready transitions. These timings do not measure audible gaps at listeners.

Set `MAX_QUEUE_SIZE=2000`, `MAX_PLAYLIST_TRACKS=2000`, and `MAX_TRACK_DURATION_SEC=3600` in the private worker environment. The current track counts toward queue capacity. Playlist imports inspect up to 2,000 entries and add eligible songs until the available queue slots are filled; replace an existing `MAX_PLAYLIST_TRACKS=50` override when upgrading. A worker restart preserves songs and sign-ins but requires `/join` to resume voice.
