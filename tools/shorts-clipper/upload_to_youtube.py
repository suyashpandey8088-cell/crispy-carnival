#!/usr/bin/env python3
"""
Bulk upload clips.csv to YouTube.

One-time setup
--------------
1. Google Cloud Console → new project → enable "YouTube Data API v3".
2. OAuth consent screen → add yourself as a test user.
3. Credentials → Create OAuth client ID → Desktop app → download JSON
   → save it next to this script as client_secret.json.
4. python3 -m pip install google-api-python-client google-auth-oauthlib

Usage
-----
    python3 upload_to_youtube.py --csv clips/clips.csv --privacy unlisted
    python3 upload_to_youtube.py --csv clips/clips.csv --privacy private --limit 3

Quota
-----
Each upload costs 1600 of the default 10,000 daily units → 6 uploads/day on a
fresh project. Upload in batches, request a quota increase, or use Studio's web
uploader for the rest. The script prints remaining quota and refuses to burn
through failures.

A .pickle token is written after the first browser login so later runs are
non-interactive.
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import sys
import time
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
TOKEN_FILE = Path(__file__).with_name("token.pickle")
CLIENT_SECRET = Path(__file__).with_name("client_secret.json")
UPLOAD_COST = 1600


def get_service():
    try:
        import pickle

        from google.auth.transport.requests import Request
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        sys.exit("pip install google-api-python-client google-auth-oauthlib")

    creds = None
    if TOKEN_FILE.exists():
        creds = pickle.loads(TOKEN_FILE.read_bytes())
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CLIENT_SECRET.exists():
                sys.exit(f"missing {CLIENT_SECRET.name} — see the setup notes at the top of this file")
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_bytes(pickle.dumps(creds))
    return build("youtube", "v3", credentials=creds)


def main() -> int:
    ap = argparse.ArgumentParser(description="Upload clips.csv to YouTube")
    ap.add_argument("--csv", type=Path, default=Path("clips/clips.csv"))
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default="unlisted")
    ap.add_argument("--limit", type=int, default=0, help="upload at most N clips")
    ap.add_argument("--start-at", type=int, default=1, help="first clip id to upload")
    ap.add_argument("--category", default="22", help="YouTube category id (22 = People & Blogs)")
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between uploads")
    ap.add_argument("--made-for-kids", action="store_true")
    args = ap.parse_args()

    if not args.csv.exists():
        sys.exit(f"no such csv: {args.csv}")

    rows = list(csv.DictReader(args.csv.open(encoding="utf-8")))
    rows = [r for r in rows if int(r["id"]) >= args.start_at]
    if args.limit:
        rows = rows[: args.limit]
        print(f"→ trial run: {len(rows)} clip(s), nothing else will be touched")

    total = len(rows) * UPLOAD_COST
    print(f"→ {len(rows)} uploads ≈ {total} quota units "
          f"(default daily quota is 10,000 → ~{10000 // UPLOAD_COST} uploads/day)")
    if total > 10000:
        print("  ! this batch exceeds a default daily quota; expect 403 quotaExceeded partway through")

    service = get_service()
    base = args.csv.parent
    done = 0

    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    for row in rows:
        clip = base / row["file"]
        if not clip.exists():
            print(f"  ! missing {clip}")
            continue
        body = {
            "snippet": {
                "title": row["title"][:100],
                "description": row["description"],
                "tags": [t.strip() for t in row["tags"].split(",") if t.strip()],
                "categoryId": args.category,
            },
            "status": {
                "privacyStatus": args.privacy,
                "selfDeclaredMadeForKids": bool(args.made_for_kids),
            },
        }
        media = MediaFileUpload(str(clip), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
        request = service.videos().insert(part="snippet,status", body=body, media_body=media)
        print(f"→ {row['file']}  {row['title'][:60]}", end="", flush=True)
        try:
            response = None
            while response is None:
                status, response = request.next_chunk()
                if status:
                    print(f"\r  {clip.name} {int(status.progress() * 100)}%", end="", flush=True)
            print(f"\r  ✓ https://youtu.be/{response['id']}   ({args.privacy})")
            done += 1
        except HttpError as exc:
            print(f"\r  ✗ {clip.name}: {exc.status_code} {exc.reason}")
            if exc.status_code in (403, 429):
                print("    quota or rate limit hit — stopping. Re-run tomorrow with --start-at "
                      f"{int(row['id'])}")
                break
        time.sleep(args.delay + random.random())

    print(f"\n✓ {done}/{len(rows)} uploaded ({done * UPLOAD_COST} quota units used)")
    return 0 if done else 1


if __name__ == "__main__":
    raise SystemExit(main())
