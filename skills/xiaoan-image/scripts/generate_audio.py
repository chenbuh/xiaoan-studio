#!/usr/bin/env python3
"""CLI helper for XiaoAn TTS & omni-dubbing (seed-tts-3.0 / seed-audio-1.5)."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from connection_store import load_dotenv
from xiaoan_tts import (
    DEFAULT_POLL_INTERVAL,
    DEFAULT_POLL_TIMEOUT,
    MODELS,
    SCENARIOS,
    build_payload,
    download_audio,
    poll_task,
    submit_task,
)


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="XiaoAn TTS / Audio generation CLI")
    parser.add_argument("--model", choices=MODELS, default="seed-tts-3.0")
    parser.add_argument("--scenario", choices=SCENARIOS, default="")
    parser.add_argument("--voice-id", default="", help="Voice ID string (must preserve exact digits)")
    parser.add_argument("--prompt", required=True, help="Text to read or dubbing instruction")
    parser.add_argument("--image-url", action="append", default=[])
    parser.add_argument("--audio-url", action="append", default=[])
    parser.add_argument("--video-url", action="append", default=[])
    parser.add_argument("--base-url", default=os.environ.get("KLONG_BASE_URL", "https://app.22codex.xyz"))
    parser.add_argument("--api-key", default=os.environ.get("KLONG_API_KEY", ""))
    parser.add_argument("--output", default="", help="Output audio file path")
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    parser.add_argument("--timeout", type=float, default=DEFAULT_POLL_TIMEOUT)
    args = parser.parse_args()

    if not args.api_key:
        print("Error: missing --api-key or XIAOAN_API_KEY / KLONG_API_KEY", file=sys.stderr)
        return 1

    payload = build_payload(
        model=args.model,
        prompt=args.prompt,
        voice_id=args.voice_id,
        scenario=args.scenario,
        image_urls=args.image_url,
        audio_urls=args.audio_url,
        video_urls=args.video_url,
    )
    task_id = submit_task(args.base_url, args.api_key, payload)
    print(f"Submitted task: {task_id}")

    deadline = time.monotonic() + max(5.0, args.timeout)
    while time.monotonic() < deadline:
        time.sleep(max(1.0, args.poll_interval))
        res = poll_task(args.base_url, args.api_key, task_id)
        status = res["status"]
        if status in {"pending", "processing", "submitted", "running", "queued"}:
            print(f"Status: {status}...")
            continue
        if status == "failed":
            print(f"Failed: {res['error']}", file=sys.stderr)
            return 2
        if status in {"completed", "succeeded", "success"}:
            data, ext, _ = download_audio(args.base_url, args.api_key, res["audio_url"], task_id)
            out_path = Path(args.output) if args.output else Path(f"{task_id}{ext}")
            out_path.write_bytes(data)
            print(f"Saved: {out_path} ({len(data)} bytes, duration={res['duration']})")
            return 0
        print(f"Unexpected status: {status}", file=sys.stderr)
        return 3

    print("Timed out waiting for task completion", file=sys.stderr)
    return 4


if __name__ == "__main__":
    raise SystemExit(main())
