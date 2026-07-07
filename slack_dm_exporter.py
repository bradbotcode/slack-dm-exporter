#!/usr/bin/env python3
"""
Slack Self-DM Exporter - Archive your personal Slack conversation locally

Exports the full history of your self-DM (the conversation with yourself):
- messages.json: raw API data (lossless)
- self_dm.md: readable Markdown with clickable links, link previews, and threads
- files/: downloaded file attachments

Authentication uses browser session credentials (xoxc token + d cookie),
grabbed from your browser's developer tools while logged into Slack.
"""

import argparse
import html
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

API_BASE = "https://slack.com/api"
DEFAULT_OUTPUT_DIR = "dm_export"
MAX_RETRIES = 5


def setup_argparse():
    parser = argparse.ArgumentParser(description="Export your Slack self-DM history to a local archive")
    parser.add_argument("--token", required=True,
                        help="Slack token from the web interface (starts with xoxc-)")
    parser.add_argument("--cookie", required=True,
                        help="Session cookie from the Slack web interface (d=xoxd-...)")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR,
                        help=f"Directory to save the archive (default: {DEFAULT_OUTPUT_DIR})")
    return parser


class SlackClient:
    def __init__(self, token, cookie):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Cookie": cookie,
        })

    def api_call(self, method, **params):
        """Call a Slack API method, retrying on rate limits and transient errors."""
        url = f"{API_BASE}/{method}"
        backoff = 2
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                response = self.session.get(url, params=params)
            except requests.RequestException as e:
                if attempt == MAX_RETRIES:
                    raise
                print(f"  Network error calling {method} ({e}), retrying in {backoff}s...")
                time.sleep(backoff)
                backoff *= 2
                continue

            if response.status_code == 429:
                wait = int(response.headers.get("Retry-After", backoff))
                print(f"  Rate limited on {method}, waiting {wait}s...")
                time.sleep(wait)
                continue

            data = response.json()
            if data.get("ok"):
                return data
            if data.get("error") == "ratelimited":
                print(f"  Rate limited on {method}, waiting {backoff}s...")
                time.sleep(backoff)
                backoff *= 2
                continue
            print(f"Slack API error on {method}: {data.get('error', 'unknown')}")
            sys.exit(1)

        print(f"Giving up on {method} after {MAX_RETRIES} attempts")
        sys.exit(1)

    def download_file(self, url, dest_path):
        """Download a file attachment. Returns True on success."""
        backoff = 2
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                response = self.session.get(url, stream=True)
                if response.status_code == 429:
                    wait = int(response.headers.get("Retry-After", backoff))
                    time.sleep(wait)
                    continue
                if not response.ok:
                    return False
                with open(dest_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        f.write(chunk)
                return True
            except requests.RequestException:
                if attempt == MAX_RETRIES:
                    return False
                time.sleep(backoff)
                backoff *= 2
        return False


def find_self_dm(client):
    """Find the IM channel where the counterpart is the authed user."""
    user_id = client.api_call("auth.test")["user_id"]
    print(f"Authenticated as user {user_id}")

    cursor = None
    while True:
        params = {"types": "im", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = client.api_call("users.conversations", **params)
        for channel in data["channels"]:
            if channel.get("user") == user_id:
                return channel["id"]
        cursor = data.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break

    print("Could not find your self-DM. Have you ever sent yourself a message?")
    sys.exit(1)


def fetch_history(client, channel_id):
    """Fetch all messages in the channel, oldest first, with thread replies inlined."""
    messages = []
    cursor = None
    page = 0
    while True:
        params = {"channel": channel_id, "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = client.api_call("conversations.history", **params)
        messages.extend(data["messages"])
        page += 1
        print(f"  Fetched page {page} ({len(messages)} messages so far)")
        cursor = data.get("response_metadata", {}).get("next_cursor")
        if not data.get("has_more") or not cursor:
            break

    messages.sort(key=lambda m: float(m["ts"]))

    # Attach thread replies to their parent messages
    reply_count = 0
    for msg in messages:
        if msg.get("thread_ts") == msg.get("ts") and msg.get("reply_count", 0) > 0:
            replies = fetch_thread(client, channel_id, msg["ts"])
            msg["_replies"] = replies
            reply_count += len(replies)

    return messages, reply_count


def fetch_thread(client, channel_id, thread_ts):
    """Fetch all replies in a thread (excluding the parent message)."""
    replies = []
    cursor = None
    while True:
        params = {"channel": channel_id, "ts": thread_ts, "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = client.api_call("conversations.replies", **params)
        replies.extend(m for m in data["messages"] if m["ts"] != thread_ts)
        cursor = data.get("response_metadata", {}).get("next_cursor")
        if not data.get("has_more") or not cursor:
            break
    replies.sort(key=lambda m: float(m["ts"]))
    return replies


def download_attachments(client, messages, files_dir):
    """Download all file attachments. Records the local path on each file dict."""
    os.makedirs(files_dir, exist_ok=True)
    downloaded = 0
    failed = 0

    def iter_messages(msgs):
        for m in msgs:
            yield m
            yield from m.get("_replies", [])

    for msg in iter_messages(messages):
        for file_info in msg.get("files", []):
            url = file_info.get("url_private_download") or file_info.get("url_private")
            if not url or file_info.get("mode") == "tombstone":
                continue
            safe_name = re.sub(r"[^\w.\-]", "_", file_info.get("name") or "unnamed")
            dest = Path(files_dir) / f"{file_info['id']}_{safe_name}"
            if client.download_file(url, dest):
                file_info["_local_path"] = f"files/{dest.name}"
                downloaded += 1
            else:
                failed += 1
                print(f"  Warning: failed to download {file_info.get('name', file_info['id'])}")

    return downloaded, failed


def mrkdwn_to_markdown(text):
    """Convert Slack mrkdwn to standard Markdown."""
    # <url|label> -> [label](url); <url> -> url
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"[\2](\1)", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    # Drop channel/user reference wrappers: <#C123|general> -> #general, <@U123> -> @U123
    text = re.sub(r"<#[^|>]+\|([^>]+)>", r"#\1", text)
    text = re.sub(r"<@([^>]+)>", r"@\1", text)
    text = html.unescape(text)
    # Slack bold is *text*; Markdown bold is **text**
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"**\1**", text)
    return text


def render_message(msg, indent=""):
    """Render one message (and any link previews / files) as Markdown lines."""
    lines = []
    ts = datetime.fromtimestamp(float(msg["ts"]))
    stamp = ts.strftime("%Y-%m-%d %H:%M")
    text = mrkdwn_to_markdown(msg.get("text", "")).strip()

    lines.append(f"{indent}**{stamp}**")
    if text:
        for line in text.split("\n"):
            lines.append(f"{indent}{line}")

    # Link previews (unfurls) and shared-content attachments
    for att in msg.get("attachments", []):
        title = html.unescape(att.get("title", "")).strip()
        link = att.get("title_link") or att.get("from_url") or att.get("original_url")
        if link:
            link = html.unescape(link)
        desc = (att.get("text") or att.get("fallback") or "").strip()
        preview = []
        if title and link:
            preview.append(f"[{title}]({link})")
        elif title:
            preview.append(title)
        if desc:
            preview.append(mrkdwn_to_markdown(desc))
        if preview:
            for line in " — ".join(preview).split("\n"):
                lines.append(f"{indent}> {line}")

    for file_info in msg.get("files", []):
        name = file_info.get("name") or file_info.get("id", "file")
        local = file_info.get("_local_path")
        if local:
            lines.append(f"{indent}📎 [{name}]({local})")
        elif file_info.get("mode") == "tombstone":
            lines.append(f"{indent}📎 {name} (file was deleted)")
        elif file_info.get("url_private"):
            lines.append(f"{indent}📎 [{name}]({file_info['url_private']}) (download failed, Slack URL)")
        else:
            lines.append(f"{indent}📎 {name} (unavailable)")

    return lines


def render_markdown(messages, output_path):
    """Write the full conversation as a Markdown document grouped by month."""
    lines = ["# Slack Self-DM Archive", ""]
    current_month = None

    for msg in messages:
        month = datetime.fromtimestamp(float(msg["ts"])).strftime("%B %Y")
        if month != current_month:
            current_month = month
            lines.extend([f"## {month}", ""])

        lines.extend(render_message(msg))
        for reply in msg.get("_replies", []):
            reply_lines = render_message(reply)
            lines.extend(f"> {line}" if line else ">" for line in reply_lines)
        lines.append("")

    with open(output_path, "w") as f:
        f.write("\n".join(lines))


def main():
    args = setup_argparse().parse_args()
    client = SlackClient(args.token, args.cookie)
    os.makedirs(args.output_dir, exist_ok=True)

    print("Finding your self-DM...")
    channel_id = find_self_dm(client)
    print(f"Found self-DM channel {channel_id}")

    print("Fetching message history...")
    messages, reply_count = fetch_history(client, channel_id)
    print(f"Fetched {len(messages)} messages ({reply_count} thread replies)")

    print("Downloading file attachments...")
    downloaded, failed = download_attachments(client, messages, os.path.join(args.output_dir, "files"))

    json_path = os.path.join(args.output_dir, "messages.json")
    with open(json_path, "w") as f:
        json.dump(messages, f, indent=2)

    md_path = os.path.join(args.output_dir, "self_dm.md")
    render_markdown(messages, md_path)

    print()
    print("Export complete:")
    print(f"  Messages:       {len(messages)} (+ {reply_count} thread replies)")
    print(f"  Files:          {downloaded} downloaded" + (f", {failed} FAILED" if failed else ""))
    print(f"  Raw JSON:       {json_path}")
    print(f"  Markdown:       {md_path}")


if __name__ == "__main__":
    main()
