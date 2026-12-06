# Turntable

A Discord music bot and web song request portal. Run them together, or keep the portal on Render and run an audio worker on a VM. Requests from the website and `/play` share a persistent queue for each Discord server.

[Open the portal](https://discord-bap-bot.onrender.com) · [Render service](https://dashboard.render.com/web/srv-dagu1tpt0dsc73fqe4ug). This service was created directly through the CLI; its settings are managed in Render's Dashboard. Its Discord OAuth redirect is `https://discord-bap-bot.onrender.com/auth/discord/callback`.

The current service uses a public-repository connection. Push changes to GitHub, then deploy the latest commit from Render's Dashboard or CLI. For automatic deployments, connect the repository through Render's GitHub integration or configure a service-specific deploy hook. See [Render deployment options](https://render.com/docs/deploys).

**Playback hosting:** The portal runs on Render and the audio worker runs on AWS Lightsail. YouTube playback uses a dedicated signed-in session and a dual-stack Docker bridge. The wrapper checks and caches a responsive IPv4 or IPv6 route because either address can encounter access failures. Complete downloads, audio decoding, Spotify matching, and radio passed host probes. Listening in Discord remains the final delivery check. See [worker deployment and cookie renewal](docs/vm-hosting.md).

## What works

- Discord sign-in lasts up to 30 days with persistent storage; only members of a server can see or change its queue.
- Switch between **Cassette** (orange hardware, with light and dark modes) and **Winamp** (silver player and green display). The browser remembers both your theme and Cassette mode; switching never changes playback or signs you out.
- Request a **YouTube video or playlist**, **Spotify track or accessible playlist**, or **song title** from the website or `/play`.
- Website song searches show up to five results in YouTube and Spotify tabs. Choose **Add** on a result to queue that recording; searching alone never queues a song. Single requests are checked for a playback match before acceptance. Playlist links import a batch whose playback matches are checked in the background. Spotify selections use YouTube for audio.
- Discord voice playback, now playing, live queue updates, pause/resume, skip, shuffle, move a waiting song to the top, stop, and remove your own requests.
- Server managers and the optional DJ role can control playback remotely. Other members control playback from the bot's voice channel.
- Pending songs and the interrupted song survive restarts with a persistent disk. `/join` reconnects and resumes the saved queue, restarting the interrupted song from the beginning.
- The bot disconnects after five minutes with nothing playing or queued.

**Spotify provides track information; the bot searches YouTube for playback.** Search favors studio recordings and filters identifiable live performances. Spotify matching checks title, artist, duration, and recording labels; if no suitable studio recording is found, it asks for a specific YouTube link. Explicit links and explicitly selected live versions are honored. Unlabeled performances can still slip through. Use the exact YouTube link when the recording matters. Albums, livestreams, private YouTube videos, and shortened Spotify redirect links are unsupported.

## Playlists and shuffle

Paste a YouTube playlist URL such as `https://www.youtube.com/playlist?list=PLAYLIST_ID`, or use it with `/play query:`. A video URL containing both `v=` and `list=` still requests that **one video**; use the playlist URL to import the list.

Playlist imports now inspect up to **2,000 entries** and add eligible songs in order until the available queue slots are filled. Spotify playlists are fetched across multiple pages; YouTube playlists use flat metadata extraction. Invalid, unavailable, live, and overlong entries found during import are skipped and reported. Accepted entries are checked in the background, including entries whose duration YouTube omits. Notices explain skipped entries and any songs left out because the queue filled or an import limit was reached. `MAX_PLAYLIST_TRACKS` sets the inspection ceiling from 1 to 2,000; it defaults to 2,000. If another request fills some slots while a playlist loads, only the portion that still fits is added. A full queue or a provider failure before admission adds nothing. Spotify playlist access is described below.

Queue entries show **Checking**, **Matched**, or **Retry pending** as their playback metadata is verified. The worker checks one entry at a time, with a pause between checks, prioritizing songs near the front and yielding to playback preparation and requests. Confirmed unavailable entries are removed immediately, freeing their queue slots without interrupting the current song. Temporary network errors, provider restrictions on the host, and rate limits back off and retry; those songs stay queued. Existing saved queues are checked after restart, and entries already marked unavailable are removed from the saved queue.

These checks verify metadata, recording matches, and advertised audio availability. **Matched** does not mean audio has been buffered or guarantee that a provider will still serve it later. Successful public YouTube matches are saved with the queue and reused for ten minutes; stale matches are rechecked before a new search. Signed audio URLs are never persisted.

Use **Shuffle** in either theme or `/shuffle` in Discord to randomize waiting songs. The current song keeps playing; shuffle requires at least two waiting songs and the same permissions as skip/pause. The up-arrow next to a waiting song moves it to the top with those same permissions.

## Try the portal locally

Install Node.js **22.12 or newer in the 22.x series**, then:

```sh
npm ci
npm run demo
```

Open **http://localhost:3000**. Demo mode includes clearly labeled sample tracks and working queue controls. It does not access Discord or play audio. It binds to localhost and is prohibited on Render and in production.

## Connect your Discord bot

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications).
2. In **Bot**, create/reset its token. Put it in `DISCORD_TOKEN`. Do not paste secrets into chat or commit them.
3. In **OAuth2**, copy the application ID and client secret to `DISCORD_CLIENT_ID` and `DISCORD_CLIENT_SECRET`.
4. Add this exact OAuth redirect URL for local use: `http://localhost:3000/auth/discord/callback`. For Render, add `https://YOUR-SERVICE.onrender.com/auth/discord/callback`.
5. Install the bot into your Discord server with the scopes **bot** and **applications.commands**, and permissions **View Channels**, **Send Messages**, **Embed Links**, **Connect**, and **Speak**. The portal's invite link supplies these permissions. Administrator permission and privileged gateway intents are not needed.
6. Copy `.env.example` to `.env` and fill in the credentials. Optionally set `DISCORD_GUILD_ID` to restrict the bot to one server and register commands immediately there. Otherwise it registers global commands, which can take time to appear.
7. Install **FFmpeg** and **yt-dlp with its default dependencies** on your PATH. For Python: `python -m pip install "yt-dlp[default]"`. Node 22 runs yt-dlp's JavaScript support. Set `YT_DLP_PATH` if the executable is elsewhere.
8. Run `npm run doctor` to verify executables and voice dependencies without printing secrets. Then run `npm start`.

Join a regular voice channel, use `/play query: song name`, or open the portal, sign in, select your server/channel, and submit a request. Once connected, server members can request from the portal without being in voice. Moving a bot with an active queue requires a manager or DJ. Stage channels are not supported.

## Enable Spotify tracks and playlists

Create an app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and add `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET`. This uses client credentials for catalog metadata; listeners sign into Discord only.

Spotify currently requires a Premium subscription for the owner of a Development Mode app. API access and quotas vary by app/account; the portal reports provider failures. See [Spotify's development mode changes](https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide) and [July 2026 quota update](https://developer.spotify.com/blog/2026-07-23-web-api-quota-updates). YouTube requests work without Spotify credentials or a YouTube API key.

Spotify's current [playlist-items endpoint](https://developer.spotify.com/documentation/web-api/reference/get-playlists-items) restricts contents to playlists owned by or shared for collaboration with the authorizing account. Public visibility alone does not guarantee API access. The bot attempts permitted public access with app credentials, and supports account authorization when needed:

1. In the Spotify app, register `http://127.0.0.1:8888/spotify/callback` as a redirect URI.
2. With both Spotify app credentials in local `.env`, run `npm run spotify:authorize`.
3. Open the printed authorization URL and approve playlist access. The helper uses one-time state and PKCE, then saves `SPOTIFY_REFRESH_TOKEN` into `.env` without printing it.
4. Add that refresh token to the Render service's environment alongside the same Spotify app credentials, then redeploy.

The authorization is shared by this bot: server members with a playlist link can request playlists accessible to that account, including private playlists it owns or collaborates on. Users still sign into the portal with Discord. Spotify API refusals are reported; the bot does not scrape around access restrictions. Rotated refresh tokens are saved in `DATA_DIR/.spotify-auth.json` and need persistent storage across deployments. Re-run authorization if Spotify revokes or expires access.

## Deploy on Render

1. Push this project to [CampbellTrevor/discord-bap-bot](https://github.com/CampbellTrevor/discord-bap-bot).
2. In Render, select **New → Blueprint** and connect that repository. Render reads `render.yaml`.
3. Review the **paid Starter web service and 1 GB disk** before creating it. This repository does not create or charge for a service itself.
4. Enter `DISCORD_TOKEN`, `DISCORD_CLIENT_ID`, and `DISCORD_CLIENT_SECRET` when prompted. Render generates `SESSION_SECRET` automatically.
5. Add optional Spotify credentials, `SPOTIFY_REFRESH_TOKEN`, and `DISCORD_GUILD_ID` / `DJ_ROLE_ID` under the service's Environment settings.
6. Add the actual Render URL plus `/auth/discord/callback` to your Discord application's OAuth2 redirects. `PUBLIC_URL` defaults to Render's own external URL; set it explicitly when using a custom domain.
7. Deploy. Check `/healthz` for `botReady: true`, sign in, and test `/play` in a real voice channel.

The Docker image includes Node, FFmpeg, yt-dlp/EJS, Opus, and Discord voice encryption support. Redeploy with a cleared build cache when you need a fresh yt-dlp release. The npm dependencies are pinned by `package-lock.json`.

Use **one instance**: queues persist in `/var/data/queues.json`, and encrypted web sessions persist in `/var/data/.portal-sessions.json`. Keep `SESSION_SECRET` stable so existing sign-ins remain readable. A worker restart disconnects voice while preserving requests for the next `/join`. A disk also means deployments briefly interrupt service. Scaling horizontally would require shared storage and an assigned voice worker per guild.

For a free Render portal with playback and storage on a separate VM, follow [Audio worker hosting](docs/vm-hosting.md). The portal stores encrypted session records on the worker's persistent disk through its authenticated connection. The session encryption key stays on Render; restarting either process preserves sign-ins, and logging out revokes the session. If the worker is temporarily unavailable, sign-in requests return a retryable error without clearing the browser cookie.

[Render free services sleep after 15 minutes without inbound traffic and do not offer persistent disks](https://render.com/docs/free), so the blueprint uses a paid service. Discord voice needs outbound UDP. Hosting networks and YouTube can reject media requests; live playback must be checked from the actual Render host. This app reports failures and advances the queue, and does not bypass provider sign-in requirements or restrictions.

If billing or Discord credentials are not ready, `render.preview.yaml` defines a free **locked setup page** with `SETUP_MODE=true`. Choose that file in Render's **Blueprint Path** field when creating a preview through a Blueprint. Both themes are available, while Discord sign-in and song requests stay disabled. This is not the local demo and contains no fake live queue.

To activate an existing preview, add all three Discord credentials, explicitly set `SETUP_MODE=false`, configure the exact Discord OAuth redirect, and redeploy. For durable playback, upgrade to Starter, attach the 1 GB disk at `/var/data`, and set `DATA_DIR=/var/data`. If a Blueprint manages the service, update its active YAML file with those settings or disconnect it before editing them in the Dashboard; a later Blueprint sync otherwise restores the preview configuration. Keep one Blueprint responsible for the service. A service created directly through the CLI or Dashboard has no Blueprint to update. A free service can run temporarily after setup, but it can sleep and loses queues/rotated tokens on restart.

## Commands

| Command | Action |
| --- | --- |
| `/play query:` | Queue a YouTube/Spotify track or playlist link, or search by name |
| `/queue` | Show current song and next ten requests |
| `/join` | Join your voice channel and continue saved requests |
| `/pause`, `/resume` | Pause or resume the current song |
| `/volume percent:50` | Set shared volume from 0–100%; omit `percent` to see the current level |
| `/skip` | Skip the current song |
| `/shuffle` | Randomize the waiting queue while the current song continues |
| `/stop` | Stop and clear the queue, staying in voice briefly |
| `/leave` | Disconnect and preserve requests for later |
| `/portal` | Link to this server's web request portal |

## Configuration and verification

`.env.example` lists all options. Defaults: 2,000 total songs per server (including the current track), up to 2,000 playlist entries inspected per import, 60 minutes per track, and staying connected while idle. `IDLE_DISCONNECT_MS=0` disables idle departure; a positive value from 10,000 to 3,600,000 enables an optional timeout. The last listener leaving does not disconnect the bot. `/leave` or the website's Disconnect button still disconnects explicitly. Spotify imports use pages of at most 50 entries with a bounded page count and a 90-second overall deadline. Request endpoints have rate limits; media extraction has bounded concurrency/timeouts. OAuth uses one-time state, server sessions, CSRF protection, and live Discord membership/permission checks.

`AUDIO_CACHE_DIR` selects the private directory for temporary audio downloads and defaults to `DATA_DIR/.audio-cache`. Use disk storage: the VM Compose service mounts `/var/lib/bap-bot/audio-cache` at `/var/cache/bap-bot`, separate from queue/session storage and the 128 MiB `/tmp` tmpfs. `AUDIO_DOWNLOAD_TIMEOUT_MS` defaults to `90000`; accepted values are `10000` through `120000` milliseconds.

Shared volume starts at **50%** in each server and is saved with its queue, including when the queue is empty. Use the **Volume** slider in either theme or `/volume percent:` to change it during playback. Zero mutes; 100% is the original level. Changes require the same voice-channel, manager, or DJ permission as skip/pause. A restart restores the setting and requests; `/join` resumes the interrupted song from the beginning.

```sh
npm run check
npm test
npm run doctor
```

The automated suite tests actual HTTP authentication/CSRF flows, provider parsing and errors with offline doubles, queue ordering, pause/skip cancellation, authorization, and disk restoration. It does not substitute for a real Discord voice and Render playback test. No account credentials are included.

Layout: `src/app.mjs` (HTTP/OAuth), `src/discord.mjs` (Discord/policies), `src/music.mjs` (queues), `src/media.mjs` (providers), `public/` (portal), `render.yaml` and `Dockerfile` (hosting).


## Song radio

Use `/radio` or **Start radio** on the current song to keep discovering similar music. `/radio query:<song name or YouTube/Spotify track link>` chooses a different seed; it does not enqueue the seed itself. Radio adds **10 songs per batch** and requests the next batch when two radio songs remain. It reserves space for the entire batch within the 2,000-song queue limit. Normal song and playlist requests play before waiting radio picks; moving a radio pick to the top promotes it to a manual request.

**Stop radio** or `/radio-stop` turns off discovery and removes waiting radio picks, preserving the current song and manual requests. `/stop` turns radio off and clears the queue. Pausing or leaving voice suspends discovery. The seed and recent history survive restarts; `/join` reconnects and continues the saved station. Only users with the existing playback-control permission can start or stop radio.

Radio retains the seed's validated YouTube recording ID for recommendation discovery, including when started from the current song. Expiring the ten-minute playback-match cache does not force the station to search for its seed again. Normal audio preparation still rechecks expired playback metadata. If a Spotify search with extra terms such as “official audio” returns no acceptable candidates, matching tries one title-and-artist-only search with the same artist, duration, and recording checks and the existing validation limit.

Recommendations come from YouTube song Mixes, including when the seed is a Spotify song matched to YouTube. This is a similar experience, not Spotify's exact radio algorithm: Spotify does not expose Recommendations or Related Artists to new development apps ([Spotify's API changes](https://developer.spotify.com/blog/2024-11-27-changes-to-the-web-api)). Radio favors artist variety and studio recordings, excludes queued/current songs and a bounded recent history, and checks candidates through the existing playback-validation pipeline. Unavailable songs are removed. If the provider cannot supply ten new songs, the station displays a retry message and waits before trying again; it does not flood the queue or interrupt current playback. Only one station discovery runs at a time across the host, with foreground playback retaining extraction capacity.

## Preloading and playback host performance

The worker downloads each recording completely to disk before playback preparation, requiring the download to finish and yt-dlp to exit successfully. Downloads allow up to three HTTP retries and three fragment retries within the overall deadline; an unavailable fragment fails the download instead of producing a recording with a missing section. A cold first song can take a few seconds to download. Once ready, playback reads the completed local file, so a later YouTube connection failure cannot interrupt that recording. This does not change provider access requirements or prevent local audio/Discord failures.

Temporary audio is limited to 128 MiB per file, 512 MiB total, and at most 16 files across active playback and preparation. The worker reserves capacity before downloading and removes files when their source ends or is discarded. These files are disposable; they do not belong in queue/session backups.

The worker prepares the next two waiting songs during the final two minutes of the current track. Each completed download gets its playable resource and a buffer of up to 150 Opus packets (about three seconds at Discord's packet cadence); at least 25 packets are prepared before it is marked ready. Compatible Opus sources avoid FFmpeg conversion, and other formats are converted ahead of the transition. Playback reuses that resource without adding end padding. Silence in the recording and Discord transport timing can still produce an audible gap.

Volume is applied to each consumed packet by decoding, scaling PCM samples, and encoding back to Opus. Buffered songs use the latest setting when they play, without waiting for the three-second reservoir to drain. This processing adds CPU work during playback; speculative buffers remain unprocessed until consumed.

At most two speculative sources are held across all servers. Completed local preloads remain reusable while the queue owns them, even through an hour-long preceding song or a long pause. Other streaming adapters retain a five-minute expiry and can prepare again after resume. Playback has priority; queue changes discard stale sources. The preloader looks past confirmed unavailable entries and failed preparation attempts to prepare the next playable songs, retaining already buffered sources. Temporary preparation failures impose a cooldown to avoid sweeping through the queue during a provider outage; a missing preload can still require a download at playback time. Validated Spotify-to-YouTube matches are cached for ten minutes, up to 200 entries, so canceled preparation does not repeat the same search. Audio URLs are extracted afresh for each download. Matching recognizes translated titles and release credits while retaining artist, duration, and studio-version checks.

Server managers and DJs can expand **PLAYBACK HOST** below the queue in either theme. The worker samples every five seconds and retains 24 hours of minute aggregates in `DATA_DIR/.host-metrics.json`, saving at most once a minute. The panel refreshes every 15 seconds while open and shows five-minute history with peaks, CPU busy/steal/I/O wait, host RAM/swap, worker memory limits, CPU throttling, OOM counters, and disk space. It separately records foreground preparation, background preload successes/failures/cancellations/expiry, and natural-end-to-player-ready transition times. Timing includes failed queued songs before the next song starts; explicit skips are excluded. These measurements describe the bot's pipeline, not the audible gap at listeners. Existing history is preserved, with older source-only measurements identified. Recent samples from the final unsaved minute may be lost on restart.

Compare slow starts against CPU peaks, low available RAM, swap, throttling, or OOM events. Slow sources without corresponding resource pressure point toward provider/network delays, but these readings alone do not prove a cause. Container measurements include the bot, extractor, and FFmpeg children. No performance data contains request titles or user identities.

History aggregation, disk encoding, and performance-response encoding yield between small batches so a full day of statistics does not block the audio sender in one long operation. Saves reuse encoded minute buckets until those readings change. Snapshots and atomic saves retain a consistent point in time even as new playback measurements arrive.

For mid-song dropouts, the panel also records empty audio-buffer reads, minimum buffered packets, read-cadence peaks, Opus packet duration/size checks, voice connection changes, and voice WebSocket ping. Event-loop delay is sampled at 20 ms resolution and summarized every five seconds. Intentional pauses and song changes are excluded from read-cadence gaps; an empty read at normal EOF is distinguished from starvation. These diagnostics retain numeric summaries only.

The worker also emits structured `Voice diagnostics.` logs: connection/network state changes, WebSocket close codes, socket errors, and a summary every 30 seconds. Event bursts are capped. Summaries include audio-buffer health, outgoing UDP audio packet timing, the local socket send queue, voice WebSocket heartbeat age, and round-trip times for matching replies to the library's existing UDP keepalives. The observer sends no additional probes and does not retain audio, handshake payloads, tokens, user names, or song titles. Server/channel IDs identify the affected connection. Docker keeps up to three 10 MiB log files; container recreation replaces these logs, so capture them before redeploying during an incident.

UDP keepalive measurements are also saved in the 24-hour numeric performance history and returned by the manager-only performance endpoint under `network`. The installed voice library does not maintain UDP ping itself, so the observer correlates existing keepalive counters with replies. Unknown or stale RTT remains `null`; `udpKeepaliveConfirmed` distinguishes a socket that has returned a matching reply from one that has not. `udpKeepaliveTimeouts` counts unanswered keepalives after 15 seconds, **not lost audio packets**. Send counters measure local handoff, not delivery. These diagnostics can distinguish local starvation, scheduling delays, connection resets, and keepalive anomalies; they cannot establish packet loss between Discord and individual listeners.

During a dropout, note the time and read the worker logs, for example `sudo docker logs --since 30m --timestamps bap-bot-worker-1`. Correlate the diagnostic summaries with CPU/steal, memory, event-loop, and buffer readings for the same window before restarting. Avoid enabling raw library debug logging, which may include connection credentials.

### Developer activity

Set `DEVELOPER_DISCORD_USER_ID` on the audio worker (or combined host) to the numeric Discord user ID of the single account allowed to view all-server command activity. Access is disabled when unset. The portal obtains this permission from the worker using the signed-in Discord identity; server management permissions and usernames do not grant developer access.

That account sees **Developer** in the portal, with server, user, source, and result filters. Records include Discord slash commands and intentional web actions such as searching, requesting songs, playback controls, volume changes, and radio. Each completed action records its time, user/server identity, bounded parameters, result, and duration. Routine queue polling, authentication traffic, and developer reads are excluded. Commands rejected before reaching the bot, and commands still running when the process is forcibly killed, are not a complete audit trail. History starts when this feature is deployed; earlier commands cannot be recovered.

The worker retains up to 50,000 records for 30 days in `DATA_DIR/.command-activity.jsonl`, surviving container recreation through the existing persistent volume. Writes are batched asynchronously to avoid delaying playback; a crash can lose recent unflushed entries. URL tracking parameters, arbitrary URLs, credentials, headers, and raw error messages are not copied into the journal. Storage failures do not stop music, and the view reports dropped records when its write buffer cannot accept them.

The configured developer can also view **PLAYBACK HOST** statistics regardless of the selected server's role permissions. Other accounts still need the existing server manager or DJ permission.
