# DJ4EVA app: spec

Status: draft, 2026-12-12. Nothing here is built yet.

## 1. What it is

A local app that does everything the DJ4EVA MCP server does, with its own chat, for DJs who don't use
Claude Desktop, ChatGPT developer mode or Codex. You open it, connect an AI account, plug in your stick
and type "make me a Christmas set and put it on the stick".

It reuses the existing Python core unchanged: `pdb.py` (read export.pdb), `themes.py`, `library.py`
(search, theme match, mix order, save) and `stick.py` / `pdbwrite.py` (check, back up, add a playlist,
restore). The app adds three things: **sign-in or API keys**, **an agent loop that works with several
providers**, and **a UI**.

The MCP server stays. People with a Claude or ChatGPT subscription keep using it inside those apps,
because that is the only allowed way to use a Claude subscription (see 3).

## 2. Users and jobs

- A DJ with a rekordbox stick and no interest in config files. Jobs: themed playlist, "what's on my
  stick", "what mixes after this", back up before a gig, put the playlist on the stick, fix a broken stick.
- Must work with the stick unplugged too (library from a backup copy of export.pdb), just without the
  stick tools.

## 3. Connecting an AI: what each provider allows

Checked against each provider's documentation and policy pages on 2026-12-12. This decides the design.

| Option | How you connect | Allowed for a third-party app? | Wire format |
|---|---|---|---|
| **ChatGPT** (Plus, Pro) | **Sign in with ChatGPT**: OAuth with PKCE, loopback redirect, registers its own client | **Yes**, for open-source, locally run apps. Paid or hosted apps need OpenAI's approval | OpenAI Responses API, with limits (5.2) |
| **Claude** | **Anthropic API key** (console.anthropic.com) | API keys yes. **Signing in with a Claude.ai account is not allowed**: Anthropic's terms reserve Free, Pro and Max sign-ins for Claude Code and Claude.ai | Anthropic Messages API |
| **Gemini** | **Google AI Studio API key** | API keys yes. No approved way for a third-party app to use someone's Gemini subscription. Google OAuth for the API exists but bills the app's own Cloud project, so it doesn't help users | OpenAI-compatible endpoint `generativelanguage.googleapis.com/v1beta/openai` |
| **AISA** (aisa.one) | **Sign in with AISA**: OAuth with PKCE, loopback redirect, dynamic client registration. An API key (`sk-…`) also works | **Yes.** AISA's own CLI does exactly this and sends the OAuth access token as the Bearer token for `chat/completions` | OpenAI-compatible `https://api.aisa.one/v1` (also Responses at `/v1`; Claude models via Messages at `https://api.aisa.one`) |
| **Custom** | Base URL + key (optional) | Yes | OpenAI chat completions. Presets: OpenAI, Nebius, OpenRouter, Ollama, LM Studio, plus the models.dev catalog TokenRelay uses |

**What this means:** ChatGPT and AISA get real "Sign in" buttons. Claude and Gemini get a
"Connect" screen: one click opens the right key page, you paste the key, and the app tests it straight
away. Claude subscribers see a note pointing them to the MCP server in Claude Desktop, which runs on
their subscription.

To revisit when it changes: an Anthropic third-party sign-in program, and Google per-user Gemini quota
(`generative-language.peruserquota` has been requested but isn't available). Until then AISA sign-in is
the way to reach Claude and Gemini models without pasting a key, since AISA serves both.

Sources: [Anthropic legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) (and
[The Register](https://www.theregister.com/software/2026/02/20/anthropic-clarifies-ban-on-third-party-tool-access-to-claude/5014546)),
[Sign in with ChatGPT docs](https://developers.openai.com/siwc/token-sharing-open-source),
[Gemini OAuth quickstart](https://ai.google.dev/gemini-api/docs/oauth),
[AISA authentication](https://aisa.one/docs/guides/authentication), AISA's OAuth metadata
(`https://mcp.aisa.one/.well-known/oauth-protected-resource/mcp`, `https://clerk.aisa.one/.well-known/oauth-authorization-server`)
and the `@aisa-one/cli` 0.6.11 source (`dist/commands/oauth-login.js`, `dist/commands/chat.js`).

## 4. Shape of the app

**Recommendation: one Python package that serves a local web UI.** `uvx dj4eva-app` (or a double-click
app later) starts a server on `127.0.0.1`, opens the browser, and does everything in-process.

Why: it needs the USB stick, the loopback OAuth callback and the OS keychain, so it has to run locally.
The core is already Python. One install, one runtime, and the ChatGPT open-source plan usage requires a
locally run, open-source app anyway.

Considered: a Bun/TypeScript app built on TokenRelay that runs the Python MCP server as a subprocess. It
reuses more TokenRelay code directly but means shipping two runtimes. Port the patterns instead (section 6).

Later: wrap it in Tauri for a menu-bar Mac/Windows app with the Python part as a sidecar.

```
Browser UI (127.0.0.1)  ── chat, track tables, stick panel, confirm dialogs
        │  HTTP + SSE, local session token
Python app server
  ├── auth/       ChatGPT OAuth, key storage (OS keychain), key tests
  ├── providers/  OpenAI chat, Responses, Anthropic Messages adapters + catalog
  ├── agent.py    tool loop, streaming, confirmation gates
  ├── tools.py    the MCP tools as plain functions (one definition shared with server.py)
  └── dj4eva core pdb, themes, library, stick, pdbwrite  (unchanged)
```

## 5. Sign-in and keys

### 5.1 ChatGPT (OAuth)

As in OpenAI's open-source flow:
1. Choose and keep a host id (`ext_agent_host_id`), one per install.
2. Start a listener on `127.0.0.1:<port>/auth/callback`; make a fresh state, nonce and PKCE verifier.
3. Open the system browser at `https://auth.openai.com/api/accounts/authorize`:
   - `client_id=dynamic_agent_client` the first time (saved issued id after), `agent_name_hint=DJ4EVA`
   - scopes `openid profile email offline_access resource.invoke chatgpt.tokens.use.direct`
   - `resource=https://api.openai.com/v1`, `code_challenge_method=S256`
4. On the callback, check state, keep the issued `client_id` (`oaiapp_…`), and exchange the code at
   `https://auth.openai.com/api/accounts/oauth/token` (no client secret).
5. Validate the ID token against OpenAI's JWKS (issuer, audience = issued client id, expiry, nonce).
   Check that `chatgpt.tokens.use.direct` was granted; if not, show "ChatGPT plan use is off" with how to
   turn it on.
6. Store the record (identity, tokens, scopes, expiry, issued client id) in the keychain.
7. Access tokens last 1 hour and refresh tokens 30 days, rolling. Refresh near expiry with
   `grant_type=refresh_token`, the issued client id and the same resource. Replace stored tokens atomically.
8. Follow OpenAI's UI rules: a "Continue with ChatGPT" button, show when the plan is in use, a link to
   usage, and an offer to switch to an API key when the user reaches a limit.

### 5.2 AISA (OAuth)

As AISA's CLI does it (`@aisa-one/cli`, `dist/commands/oauth-login.js`):
1. Start a listener on `http://127.0.0.1:<port>/callback`.
2. Register a public client at `https://clerk.aisa.one/oauth/register` with that redirect URI and
   scope `openid profile email offline_access` (dynamic registration, no secret; token auth `none`).
   Keep the client id so refresh works later.
3. Open the browser at `https://clerk.aisa.one/oauth/authorize` with PKCE (S256) and state.
4. Exchange the code at `https://clerk.aisa.one/oauth/token`; store access token, refresh token, expiry
   and client id in the keychain. Refresh with `grant_type=refresh_token` before expiry.
5. Call models with `Authorization: Bearer <access token>` on `https://api.aisa.one/v1/chat/completions`.
6. Fallback when the browser is on another device: paste the redirect URL back, as the CLI allows.

AISA's docs say clients must not read or reuse another client's token, so the app registers and keeps its
own; it never reads `~/.aisa/tokens.json`. Sign-in also unlocks account views an API key can't see,
such as account-wide usage, which the app can show as balance and spend.

**Tested live on 2026-12-12** with a client registered as "DJ4EVA (sign-in test)":
- Registration returned 201. The sign-in returned to the loopback address with the state intact, and the
  code exchange gave an access token (lasts 24 hours, `expires_in: 86400`) and a refresh token.
- The OAuth token was accepted everywhere it was tried; a fake token got 401 `invalid_api_key` on each:
  - `/v1/credits/balance`: 200, with the account's balance.
  - `/v1/models`: 200, 110 models.
  - `/v1/chat/completions`, `/v1/responses` and `/v1/messages`, each sent a deliberately invalid body:
    400 validation errors, so the token got past authentication.
- Refresh returned 200 with a new access token; revoking the refresh token returned 200.
- **Send a User-Agent.** Cloudflare in front of `clerk.aisa.one` rejects Python's default user agent
  (403, error 1010). The app must send its own, such as `DJ4EVA/<version>`.

Still to confirm with AISA: that third-party apps may register their own clients this way (the
technical path works).

### 5.3 API keys

- One "Connect" card per provider: a link to the key page, a paste field, and a test call (`GET /models`
  or a 1-token request) with a clear error for a bad key, no credit or the wrong region.
- Keys live in the OS keychain (`keyring`: macOS Keychain, Windows Credential Manager, Secret Service).
  Fallback, as in TokenRelay: a 0600 file in a 0700 folder, with a warning.
- Environment variables are honoured (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `AISA_API_KEY`,
  `OPENAI_API_KEY`), matching TokenRelay's names.
- Keys never go to the browser UI after saving; the UI only sees "connected as …, last 4 characters".

## 6. Providers and the agent loop

One internal message and tool format, three adapters:

| Adapter | Used by | Notes |
|---|---|---|
| OpenAI chat completions | Gemini, AISA, custom, OpenAI key | Retries on 429/503 and repairs streamed tool-call fragments (port TokenRelay `nebius-client.ts`, `nebius-stream.ts`) |
| OpenAI Responses | ChatGPT plan | Must send `store:false`, `stream:true`, full history in `input` every turn, system text in `instructions`; no `temperature`, `max_output_tokens` or `previous_response_id`; function tools only (no hosted tools) |
| Anthropic Messages | Claude key, AISA Claude models | Tool-format translation: port TokenRelay `claude/translate-request.ts` and `translate-response.ts` |

From TokenRelay (`tokenrelay-providers`, MIT): the `ProviderDefinition` shape (id, label, baseUrl, keyEnv,
baseUrlEnv, keyUrl, defaultModelId) and the generated models.dev catalog for the custom-provider
picker, shipped as JSON.

**Agent loop:** system prompt = the server's `INSTRUCTIONS`; tools = the same functions the MCP server
exposes, declared once in `tools.py` and used by both. Stream text to the UI, run tool calls, cap at
about 25 steps per turn, and show every tool call in the UI (name, short arguments, result summary).

**Model choice:** a default per provider that handles tool calling well, chosen from `/models`; the user
can change it. Theme judging needs a capable model, so warn when a small local model is picked.

## 7. Safety

- **Stick writes need the user, not the model.** `put_playlist_on_stick` and `restore_stick_backup`
  open a confirm dialog in the UI showing the stick, playlist name and track count (or backup and
  files). The model cannot pass `confirm=true` itself in the app. Backups, verification and automatic
  restore stay as in `stick.py`.
- Local server: binds to `127.0.0.1` only, has a random session token in the URL it opens, checks
  `Origin` and `Host` on every request (protects against DNS rebinding and other sites), and takes no
  cross-origin requests.
- Privacy: track titles, artists and file paths go to the provider the user picked, and the app says
  so on the connect screen. Audio never leaves the machine. No analytics by default.
- Tool results are data. Track names and comments could contain text aimed at the model, so they are
  passed as tool output, never pasted into the system prompt.

## 8. UI

- **First run:** pick a provider, then find the library (scan for sticks, or choose an export.pdb).
- **Main window:** chat on the left; on the right, the current playlist as a table (title, artist, BPM,
  key, tier, reason) with drag to reorder and remove buttons, and a stick panel (health, free space,
  last backup, "Put on stick").
- **Settings:** connected accounts, default model, playlist and backup folders.
- Reuse the site's look (Archivo + JetBrains Mono, red poster in light mode, the dark night version).

## 9. Phases

1. **Core app:** local server, chat UI, key-based providers (Claude, Gemini, AISA, custom), shared
   `tools.py`, confirm dialogs. Done when a fresh Mac can install it, connect an AISA key and save a
   Christmas playlist.
2. **Sign-in:** AISA OAuth first (simplest, and the same chat-completions adapter), then ChatGPT
   OAuth with the Responses adapter, refresh and OpenAI's UI rules.
3. **Packaging:** Tauri wrapper with code signing and notarisation, auto-update, Windows build.
4. **Later:** new sign-in programs as they appear (section 3), copying new music onto a stick
   (needs analysis files; out of scope now), and sticks that only have a OneLibrary database.

## 10. Testing

- Unit: each adapter against recorded SSE fixtures, including split tool-call arguments and 429 retry.
- OAuth (AISA and ChatGPT): a fake authorization server for state, nonce and PKCE checks, client-id mismatch,
  `access_denied`, missing plan scope and refresh rotation.
- End to end: a synthetic stick image (as in `tests/`) with a scripted model that calls
  `find_theme_tracks`, then `put_playlist_on_stick`; check that the confirm dialog blocks the write
  until clicked.
- Security: requests with the wrong Origin or Host, or without the session token, are refused.

## 11. Web version: tested on a real stick

A hosted web app (Chrome or Edge on desktop, File System Access API) was tested on 2026-12-12 with
Chrome 158 on macOS: first on a FAT32 disk image, then on the real 15,617-track SANDISK stick
(FAT32, MBR). The test page only read files and asked for write permission; it wrote nothing.

| Question | Result |
|---|---|
| Can the picker open the drive's top folder? | **Yes**, both the disk image and the real stick. No block |
| Read export.pdb (8.2 MB) | 16–27 ms to read, 22 ms to parse in JavaScript; all 15,617 tracks and 31 playlists |
| Check every track's audio and analysis file (31,234 lookups, 25,870 folders) | **16.4 s** first run, 9.3 s second run |
| Remembered access after reload | Granted without asking again |
| Write permission | Granted when asked (one prompt) |

**One limitation found:** Chrome would not open 8 of the 15,617 audio files. Every one has an invisible
control or formatting character in its folder or file name (C1 controls U+0080–U+009F, soft hyphen
U+00AD, left-to-right mark U+200E). Most came from names whose UTF-8 bytes were read as Latin-1 at some
point (`RÜFÜS` stored as `RÃ\x9cFÃ\x9cS`). The files are there: macOS and Python open them all, and the
other 444 non-ASCII paths opened fine in Chrome. So it looks like Chrome refuses such names on purpose.
The web app must report these as "can't check from the browser", not "missing", and suggest the
desktop app or a rename.

Side finding: those 8 names are mojibake on the stick itself, so the player probably shows them that way
too. A future `check_stick` could flag double-encoded names and offer to fix them.

Not tested yet: an actual write (createWritable's temporary-file swap on FAT32), Windows (where the
drive root picker may behave differently), Safari and Firefox (no write support expected), and what
happens when the stick is pulled out mid-write.

## 12. Open questions

1. App name and whether it ships under the same site.
2. License: Sign in with ChatGPT plan usage needs the app to be open source. The repo has no license
   yet; MIT would match TokenRelay.
3. Should AISA sign-in be the default for people with no AI account (one sign-in, many models,
   including Claude and Gemini)?
4. Confirm with AISA that third-party apps may register OAuth clients dynamically. It works
   technically (tested, 5.2); this is about permission.
