# somtum-ai-bot

Community AI Discord assistant for **somtum.fun** supporting **Gemini**, **OpenAI**, **DeepSeek**, **Azure AI**, and **OpenRouter** through a single OpenAI-compatible router.

## Security boundary (by design)
- Runs as a **separate Discord bot application** with **no database credentials**, **no shell/bash tools**, **no TomYum admin secret**, **no moderation permissions**, and **no anti-cheat / private staff access**.
- All tools only read **public endpoints**:
  - `https://api.somtum.fun/v1/*` — online counts, public player profiles (explicit public-field allowlist), top/recent scores, leaderboards, player search
  - `https://osu.somtum.fun` — lazer & custom ruleset scores, server-wide Top Plays (Vanilla, Relax, Autopilot, EZ, FL, TD, DR, and custom rulesets like `touhosu`, `sentakki`, `rush`, `tau`, `bosu`, `hishigata`, `swing`), optional public-scope OAuth2 beatmap search
  - `https://dl.somtum.fun/manifest.json` — latest TumThai / TumThai!Next / Somtum Launcher / Wine versions
  - `somtum-wiki` public markdown pages (50 pages) & public GitHub Releases
  - Discord polls and recent channel context in the current channel
- Optional internal-only **`gateway/` (`somtum-link-gateway`)** sidecar:
  - Uses a dedicated least-privilege read-only MySQL user granted column-level `SELECT` **only** on `(user_id, discord_id)` in `tomyum.discord_links` and `(user_id, username)` in `osu.phpbb_users`
  - Exposes only `/discord-link/<discord_id>` (`{linked, user_id, username}`), `/online` (public lazer presence usernames stripped of version hashes), and `/health` on an internal container network
- **Anti-raid & anti-spam protection:**
  - Coordinated raid burst shield (silently pauses non-staff replies for 60s if `>= 6` distinct non-staff users ping within `10s`)
  - Per-user cooldown, per-user/per-channel per-minute caps, hourly budget cap, concurrency semaphore, and prompt length cap
  - `AllowedMentions.none()` + outgoing sanitizer neutralizing `@everyone`, `@here`, `<@&role>` pings, and Discord invite links

## Commands
- `@Somtum.AI <message>` or reply to the bot in chat
- `/ai <prompt>` — start a shared public AI thread
- `/ai-link <username>` — manually link your Discord to your somtum.fun username (if not already linked via the main server)
- `!somtum on` / `!somtum off` or `/ai-toggle` — toggle bot replies (authorized role only)
- `/ai-model <provider> [model]` — live-switch between `gemini`, `openai`, `deepseek`, `azure`, or `openrouter` (authorized role only)
- `/ai-info` — show bot state, active model, hourly budget, and daily/all-time token usage (authorized role only)

## Quick start
```bash
cp .env.example .env
# Fill in DISCORD_TOKEN and at least one LLM provider key
podman build -t somtum-ai-bot:latest .
podman run -d --name somtum-ai-bot --restart unless-stopped \
  --env-file .env -v ./data:/data:Z somtum-ai-bot:latest
```
