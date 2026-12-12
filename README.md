# autoshorts

An unattended pipeline that makes one short vertical video a day and publishes it to YouTube (and optionally Instagram Reels).
It runs on **GitHub Actions** (free for public repositories), uses **free** LLM tiers, a **free local voice** (Kokoro) and renders with **Pillow + ffmpeg** (no GPU, no browser).

```
 trends (Wikipedia most-read, Google Trends, Hacker News, optional NewsData)
        |
        v
 LLM picks a curiosity question tied to ONE Wikipedia article (blocked-topic filter, no repeats)
        |
        v
 LLM writes a script using ONLY that article's text  --> fact-check gate (evidence quotes, numbers, claim audit)
        |                                                     |  fails -> rewrite with feedback (3 tries) -> else skip + alert
        v
 Kokoro voice -> karaoke captions -> animated scenes -> ffmpeg final.mp4 (1080x1920, loudness-normalised)
        |
        v
 QA gate: duration, resolution, audio level, silence, blank frames, similarity to past videos, LLM policy judge
        |                                                     |  fails -> nothing is published, alert sent
        v
 YouTube upload (private or public, AI-disclosure flag)  +  Instagram Reel (public mode only, AI label)
        |
        v
 state/state.json committed back to the repo; Discord/Telegram message
```

## What is verified, and what is not

| Part | Status |
|---|---|
| Script grounding / fact checks, caption timing, pause logic, blocked topics | Unit-tested (`python -m pytest -q`, 14 tests) |
| Offline end-to-end run: voice -> captions -> render -> QA gate | **Run for real** (41 s video, passes the gate) |
| Instagram container/poll/publish call order, token-refresh encryption | Tested against **mocks** built from Meta's and GitHub's docs |
| Live LLM calls, Wikipedia/Trends fetching | **Not run** (the build sandbox had no access) - the `doctor` and first `private` runs will show problems fast |
| YouTube upload, Instagram publish, GitHub-release hosting | **Not run against the real services** |
| Rendering on a GitHub runner | **Not run** - do the `selftest` workflow first (Step 2) |
| Whether Meta accepts a GitHub release URL (it redirects) | **Unknown** - if Instagram reports a fetch error, switch `hosting.provider` to `s3` (Cloudflare R2 free tier) |

## Step 1 - Put it on GitHub
1. Create a **public** repository (public = free Actions minutes, and required for the `github_release` hosting).
2. Upload everything in this folder. Edit `config.yaml` (`channel.name`, `channel.niche`, `channel.region`).
3. Keep `publish.mode: dry` for now.

## Step 2 - Prove the renderer works on GitHub's runners
Actions tab -> **selftest** -> Run workflow. In about 5-10 minutes you get a `selftest-video` artifact. Watch it.
If this fails, nothing else matters yet; open the log and fix it first.

## Step 3 - Free API keys (add under Settings -> Secrets and variables -> Actions)
| Secret | Where from | Needed |
|---|---|---|
| `GEMINI_API_KEY` | Google AI Studio | at least one LLM key |
| `GROQ_API_KEY` | console.groq.com | recommended fallback |
| `OPENROUTER_API_KEY` | openrouter.ai (free models) | optional fallback |
| `DISCORD_WEBHOOK_URL` or `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` | your own channel/bot | **strongly recommended** - this is how you hear about failures |
| `NEWSDATA_API_KEY`, `PEXELS_API_KEY` | newsdata.io, pexels.com | optional |

Free-tier limits and model names change often. Models are in `config.yaml` (`llm.models`); the chain tries providers in order.

## Step 4 - YouTube (one-time, manual)
1. Google Cloud Console -> new project -> enable **YouTube Data API v3**.
2. OAuth consent screen -> External -> add your Google account as a test user.
3. Credentials -> OAuth client ID -> **Desktop app** -> download as `client_secret.json`.
4. `pip install -r requirements.txt && python scripts/get_youtube_token.py` -> log in with the YouTube channel's account.
5. Save `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` as secrets.
6. **Important for "no intervention":** while the consent screen is in *Testing*, Google expires refresh tokens after about 7 days. Set the app to **In production** (it will show an "unverified app" warning for your own account; that is fine). Verify in Google's current docs.
7. Set `publish.mode: private`, run the **daily-video** workflow by hand, open YouTube Studio and check the private upload. Whether unverified projects can publish public videos has conflicting reports; this step tells you the truth for your project.

## Step 5 - Instagram (optional, after YouTube works)
1. Convert the Instagram account to a **Professional** account.
2. developers.facebook.com -> create an app -> add **Instagram API with Instagram login**; add your own account and generate a long-lived access token and the Instagram user ID (follow the dashboard; menu names change).
3. For an app that only serves an account you own, Meta documents **Standard Access with no App Review**.
4. Save `IG_ACCESS_TOKEN` and `IG_USER_ID`. Set `publish.instagram: true`.
5. Token renewal: create a fine-grained GitHub PAT for this repo only with **Secrets: read and write**, save it as `GH_PAT`. The **refresh-instagram-token** workflow then renews the token twice a month by itself.
6. Instagram only posts in `public` mode (it has no private option).

## Step 6 - Roll-out (do not skip)
1. Week 1: `mode: private`. Check each upload in YouTube Studio: voice, captions, facts, title.
2. Week 2+: `mode: public`. Keep watching the alerts.
3. Add royalty-free music you own the rights to into `assets/music/` (optional).

The daily schedule is in `.github/workflows/daily.yml` (03:30 UTC = 09:00 IST).

## What protects you when nobody is watching
- **Grounding**: scripts may only use text from a Wikipedia article; every number must appear in it; evidence quotes are verified.
- **Blocked topics**: medical, political, tragedy, finance, adult keywords are rejected (extend with `channel.blocked_keywords`).
- **QA gate + LLM policy judge** before any upload; failure = no upload + alert.
- **Auto-pause** after 3 failures in a row. Resume: run the workflow with `reset = true`.
- **Kill switch**: create a file named `KILL` in the repo, or set `paused: true`, or set `AUTOSHORTS_PAUSED=1`.
- **Limits**: one video per 18 h, max 2 per 24 h (YouTube allows 100 uploads/day).
- **AI disclosure**: YouTube `containsSyntheticMedia` and Instagram `is_ai_generated` are set; description carries a disclosure line and the Wikipedia source (CC BY-SA).

## Keep it healthy (about 30 minutes a week)
- Read the alerts; look at YouTube analytics. If every video looks alike, change `channel.niche`, add voices, add music.
- Monthly: check the Actions tab is still running (GitHub can disable scheduled workflows in repos with no activity; the daily state commit should keep it active, but confirm), and re-check free-tier limits and model names.
- If Instagram or YouTube changes an API, the failure alert will show the error text.

## YouTube policy reality check
YouTube demonetizes channels of generic/repetitive template content and AI personas on sensitive topics, and its systems tend to flag faceless channels more. This pipeline varies voice, palette, format and tone and avoids sensitive niches, but **no software can guarantee monetization**. Add your own angle (a recurring series, real commentary, your own voice) as soon as you can.

## Local commands
```
python -m autoshorts doctor          # tools + which secrets are set
python -m autoshorts selftest        # offline demo render (no keys needed)
python -m autoshorts run --mode dry  # real topic + script, video only
python -m autoshorts run --topic "Octopus" --mode dry
python -m autoshorts reset           # clear the failure counter
```

## Not included (on purpose)
The visual style is the built-in renderer in `autoshorts/render.py`. The animation skills from your GitHub list (three.js / HyperFrames / Remotion) need a headless Chrome toolchain I could not run here, so I did not wire them in untested. `render.py` is one function; a second renderer can be added behind the same interface later.

## Troubleshooting: "script rejected" / skipped days
A skipped day (`⏭ autoshorts skipped today`) means no script met the quality bar; it is not a malfunction.
Read the log lines `editorial score=... | hook=... | storytelling=...` and the `rejected:` / `judged` warnings.
- Many skips in a row: widen `channel.niche`, or set `quality.fallback_min_score: 6` (default) / `min_judge_score: 6`.
- Topics keep being biographies or summaries: the logs say `topic rejected: ... biography` / `encyclopedia-style`; add
  keywords to `channel.blocked_keywords`, or pin a topic: run the workflow with `topic = Mantis shrimp`.
- See `PATCH_NOTES.md` for all tuning keys.
