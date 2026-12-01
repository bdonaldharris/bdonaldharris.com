#!/usr/bin/env python3
"""Generate the Home Media artifact from three public YouTube playlist playlist pages."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = ROOT / "content" / "media.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--podcast-playlist-id", default=os.environ.get("YOUTUBE_PODCAST_PLAYLIST_ID", ""))
    parser.add_argument("--recent-videos-playlist-id", default=os.environ.get("YOUTUBE_RECENT_VIDEOS_PLAYLIST_ID", ""))
    parser.add_argument("--shorts-playlist-id", default=os.environ.get("YOUTUBE_SHORTS_PLAYLIST_ID", ""))
    parser.add_argument("--podcast-feed-file", type=Path)
    parser.add_argument("--recent-videos-feed-file", type=Path)
    parser.add_argument("--shorts-feed-file", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    return parser.parse_args()


def read_feed(playlist_id: str, feed_file: Path | None) -> bytes:
    if feed_file:
        return feed_file.read_bytes()
    if not playlist_id:
        raise ValueError("A YouTube playlist ID is required.")

    page_url = "https://www.youtube.com/playlist?" + urlencode({"list": playlist_id})
    request = Request(
        page_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; bdonaldharris.com media updater)", "Accept-Language": "en-US,en;q=0.9"},
    )
    # YouTube intermittently answers scheduled runs with a transient HTTP
    # failure (429/5xx) or a playlist page missing its data block, which is
    # what failed the Nov 23, 2026 run. Retry those a few times before
    # giving up; the final attempt returns or raises exactly as before.
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                page = response.read()
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
                time.sleep(2 ** attempt)
                    continue
                if b"ytInitialData" in page or attempt == 2:
                    return page
                    time.sleep(2 ** attempt)
                    raise AssertionError("unreachable")


def extract_entry(renderer: dict) -> tuple[str, str]:
    # Legacy playlist markup used a flat playlistVideoRenderer; YouTube now
    # renders regular entries as lockupViewModel and Shorts as
    # shortsLockupViewModel. Support all three so the scraper keeps working
    # across markup changes.
    if "title" in renderer and "videoId" in renderer:
        video_id = renderer.get("videoId", "")
        title = "".join(run.get("text", "") for run in renderer.get("title", {}).get("runs", [])).strip()
        return video_id, title

    if "overlayMetadata" in renderer:
        video_id = (
            renderer.get("onTap", {})
            .get("innertubeCommand", {})
            .get("reelWatchEndpoint", {})
            .get("videoId", "")
        )
        title = renderer.get("overlayMetadata", {}).get("primaryText", {}).get("content", "").strip()
        return video_id, title

    video_id = renderer.get("contentId", "")
    title = (
        renderer.get("metadata", {})
        .get("lockupMetadataViewModel", {})
        .get("title", {})
        .get("content", "")
        .strip()
    )
    return video_id, title


def find_renderers(node: object) -> list[dict]:
    found: list[dict] = []
    if isinstance(node, dict):
        if "playlistVideoRenderer" in node:
            found.append(node["playlistVideoRenderer"])
        elif "shortsLockupViewModel" in node:
            found.append(node["shortsLockupViewModel"])
        elif node.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO":
            found.append(node)
        else:
            for value in node.values():
                found.extend(find_renderers(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(find_renderers(value))
    return found


def parse_entries(page: bytes, *, format: str, limit: int, previous: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    html = page.decode("utf-8", errors="replace")
    match = re.search(r"var ytInitialData\s*=\s*", html)
    if not match:
        raise ValueError("The playlist page did not contain playlist data.")
    data, _ = json.JSONDecoder().raw_decode(html, match.end())
    items: list[dict[str, str]] = []

    for renderer in find_renderers(data)[:limit]:
        video_id, title = extract_entry(renderer)

        if not video_id or not title:
            raise ValueError("A playlist entry is missing required video data.")

        known = previous.get(video_id, {})
        path = f"shorts/{video_id}" if format == "short" else f"watch?v={video_id}"
        items.append(
            {
                "videoId": video_id,
                "title": title,
                "description": known.get("description", ""),
                "url": f"https://www.youtube.com/{path}",
                "thumbnailUrl": f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
                "publishedAt": known.get("publishedAt", ""),
                "format": format,
            }
        )

    return items


def load_previous(path: Path) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    items = [data.get("featuredPodcast", {}), *data.get("recentVideos", []), *data.get("shorts", [])]
    return {item["videoId"]: item for item in items if isinstance(item, dict) and "videoId" in item}


def main() -> int:
    args = parse_args()
    previous = load_previous(args.output)
    try:
        featured = parse_entries(
            read_feed(args.podcast_playlist_id, args.podcast_feed_file), format="landscape", limit=1, previous=previous
        )
        if not featured:
            raise ValueError(
                "The Podcast playlist did not contain any episodes. "
                f"Check that YOUTUBE_PODCAST_PLAYLIST_ID ({args.podcast_playlist_id!r}) is the full, public playlist ID "
                "(YouTube playlist IDs are typically 34 characters, e.g. PL...)."
            )
        recent_videos = parse_entries(
            read_feed(args.recent_videos_playlist_id, args.recent_videos_feed_file), format="landscape", limit=4, previous=previous
        )
        recent_videos = [
            item for item in recent_videos if item["videoId"] != featured[0]["videoId"]
        ][:3]
        shorts = parse_entries(
            read_feed(args.shorts_playlist_id, args.shorts_feed_file), format="short", limit=3, previous=previous
        )
    except (OSError, ValueError) as error:
        print(f"Media update failed: {error}", file=sys.stderr)
        return 1

    artifact = {
        "featuredPodcast": featured[0],
        "recentVideos": recent_videos,
        "shorts": shorts,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    previous = args.output.read_text() if args.output.exists() else ""
    updated = json.dumps(artifact, indent=2, ensure_ascii=False) + "\n"
    if updated == previous:
        print("Media artifact is already current.")
        return 0

    args.output.write_text(updated)
    print("Updated Media artifact.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
