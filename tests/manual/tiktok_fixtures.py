"""Rebuild tests/fixtures/tiktok.json from raw TikTok captures, keeping only the fields rsrc reads.

    uv run python tests/manual/tiktok_fixtures.py CAPTURE_DIR

CAPTURE_DIR holds the page's own answers saved from a signed-in Ego Lite session:
`videos-_api_search_item_full_-*.json`, `item-detail-fetch.json` and `comment-list-fetch.json`.
Fields are copied by name, so session and viewer fields (log_pb, extra, digged, relation, secUid,
device ids) never reach the fixture, and every caption address becomes an example.invalid one.
"""

import json
import sys
from pathlib import Path

OUT = Path(__file__).parents[1] / "fixtures" / "tiktok.json"
SEARCH_IDS = ("7633454570873654544", "7627875864797056273", "7706642712296000781", "7694052432443165983")
COMMENTS = 6
STATS = ("playCount", "diggCount", "commentCount", "shareCount", "collectCount")


def pick(record, keys):
    return {key: record[key] for key in keys if key in record}


def video(record):
    kept = pick(record, ("id", "desc", "createTime", "isAd", "textLanguage"))
    kept["author"] = pick(record["author"], ("uniqueId", "nickname", "verified"))
    kept["stats"] = pick(record["stats"], STATS)
    kept["statsV2"] = pick(record["statsV2"], STATS)
    tracks = record["video"].get("subtitleInfos") or []
    kept["video"] = {"duration": record["video"]["duration"], "subtitleInfos": [
        {**pick(track, ("LanguageCodeName", "Format", "Source")),
         "Url": f"https://example.invalid/caption/{record['id']}-{index}.vtt"}
        for index, track in enumerate(tracks)]}
    return kept


def comment(record):
    kept = pick(record, ("cid", "aweme_id", "text", "create_time", "digg_count", "reply_comment_total"))
    kept["user"] = pick(record["user"], ("unique_id", "nickname"))
    replies = record.get("reply_comment") or []
    kept["reply_comment"] = [{**pick(r, ("cid", "text", "create_time", "digg_count")),
                              "user": pick(r["user"], ("unique_id", "nickname"))} for r in replies] or None
    return kept


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main(captures: Path):
    pages = [read(path) for path in sorted(captures.glob("videos-_api_search_item_full_-*.json"))]
    if not pages:
        sys.exit(f"no videos-_api_search_item_full_-*.json capture in {captures}")
    by_id = {}
    for page in pages:
        for item in page.get("item_list") or []:
            if isinstance(item, dict) and item.get("id") in SEARCH_IDS:
                by_id.setdefault(item["id"], item)
    missing = [i for i in SEARCH_IDS if i not in by_id]
    if missing:
        sys.exit(f"the search captures lack video(s) {', '.join(missing)}")
    search = pages[0]
    detail = read(captures / "item-detail-fetch.json")
    comments = read(captures / "comment-list-fetch.json")
    rows = [comment(c) for c in comments["comments"][:COMMENTS]]
    half = COMMENTS // 2
    page = {"status_code": 0, "status_msg": "", "total": comments["total"]}
    fixture = {
        "search": {**pick(search, ("status_code", "has_more", "cursor")),
                   "item_list": [video(by_id[i]) for i in SEARCH_IDS]},
        "detail": {**pick(detail, ("status_code", "statusCode", "status_msg")),
                   "itemInfo": {"itemStruct": video(detail["itemInfo"]["itemStruct"])}},
        "comments": [{**page, "comments": rows[:half], "cursor": half, "has_more": 1},
                     {**page, "comments": rows[half:], "cursor": COMMENTS, "has_more": 0}],
    }
    OUT.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
