# Slack Self-DM Exporter

A small Python tool to archive your personal Slack self-DM (the conversation with
yourself) before a workspace migration or shutdown. It saves every message, link
preview, thread reply, and uploaded file as readable Markdown plus a lossless JSON
backup — so none of the links and notes you've stashed for yourself get lost.

## Setup

Requires Python 3.8+ and [uv](https://docs.astral.sh/uv/) (or plain `pip`):

```bash
git clone <this-repo>
cd slack-dm-exporter
uv venv
uv pip install -r requirements.txt
```

## Getting your credentials from the browser

The tool authenticates with your existing Slack browser session. You need two values: an
**xoxc token** and the **`d` cookie**. Takes about two minutes.

> Use a real browser (Chrome/Firefox/Safari) — this doesn't work from the Slack desktop app.

1. **Open Slack in your browser** and log in (e.g. `https://app.slack.com/client/`)
2. **Open Developer Tools**: `Cmd+Option+I` on Mac (or right-click → Inspect), then click the **Network** tab
3. **Find the token:**
   - Type `api` in the Network tab's filter box
   - Click any channel in Slack so new requests appear
   - Click one of the requests (e.g. `conversations.history` or `client.counts`)
   - Open its **Payload** tab (Chrome) or **Request** tab (Firefox)
   - Copy the `token` value — it starts with `xoxc-`
4. **Find the cookie (same request):**
   - Switch to the **Headers** tab → **Request Headers** → find the `Cookie:` line
   - You only need the chunk that starts with `d=xoxd-` — copy from `d=` up to (not including) the next semicolon
   - Alternative (Chrome): **Application** tab → **Cookies** → `https://app.slack.com` → copy the value of the cookie named `d`, then prefix it with `d=`

**Security notes:**
- These credentials are your full Slack session — treat them like a password. Don't commit them or paste them in channels.
- When you're done exporting, sign out of that browser session to invalidate both values.

## Usage

```bash
.venv/bin/python slack_dm_exporter.py --token "xoxc-..." --cookie 'd=xoxd-...'
```

Keep the single quotes around the cookie — it contains `%` characters your shell shouldn't touch.

The tool finds your self-DM automatically and writes everything to `dm_export/`:

| Output | What it is |
|---|---|
| `self_dm.md` | Readable Markdown — messages grouped by month, clickable links, link previews, thread replies |
| `messages.json` | Raw lossless API data, for importing into another tool later |
| `files/` | Every file you uploaded to yourself, linked from the Markdown |

Use `--output-dir` to change the destination. Run with `--help` for all options.

It pages through the full history, handles rate limits with backoff, and won't die if a
single file download fails (it falls back to the Slack URL in the Markdown).

## Limitations

- The browser-session auth method is unofficial and could break if Slack changes their web client.
- On Slack's free plan, the API only returns messages from the last ~90 days — that's a plan limit, not a tool limit.
- Exports your self-DM only. Everything the tool retrieves is in `messages.json` if you want to adapt it for other conversations.

## License

MIT
