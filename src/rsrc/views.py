"""Optional item projections. Only render after the source has screened its results."""

import argparse

from rsrc.channels import hn
from rsrc.envelope import ITEM_KEYS

PREVIEW = 1000


def fields(value: str) -> list[str]:
    names = [name.strip() for name in value.split(",")]
    for name in names:
        if name not in ITEM_KEYS:
            raise argparse.ArgumentTypeError(f"unknown field {name!r}; choose from {', '.join(ITEM_KEYS)}")
    return names


def add_options(parser):
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--fields", type=fields, metavar="KEY,...",
                         help=f"return only these item fields (default: all): {', '.join(ITEM_KEYS)}")
    options.add_argument("--brief", action="store_true",
                         help=f"omit nulls, source and most raw data; preview {PREVIEW} characters of text per item")


def preview(row):
    text = row.get("text")
    if isinstance(text, str) and len(text) > PREVIEW:
        row["text_chars"] = len(text)
        row["text"] = text[:PREVIEW]
        return True
    return False


def brief(item):
    row = {k: v for k, v in item.items() if k not in ("source", "raw") and v is not None}
    if "title" in row and row["title"] == row.get("text"):
        del row["title"]
    cut = preview(row)
    raw = item.get("raw")
    if isinstance(raw, dict):
        context = {k: raw[k] for k in ("kind", "depth", "parent_id", "post_id", "reply_to_id", "reposted_by")
                   if raw.get(k) is not None}
        if item.get("source") == hn.SOURCE and raw.get("url"):
            context["url"] = raw["url"]
        if item.get("source") == "linkedin" and raw.get("kind") == "profile":  # raw is most of the answer
            context.update({k: v for k, v in raw.items() if k != "image" and v is not None})
        if isinstance(raw.get("replies"), list):  # RedNote's inline replies: items of their own, on the same URL
            context["replies"] = []
            for reply in raw["replies"]:
                row_, cut_ = brief({**reply, "url": None})
                context["replies"].append(row_)
                cut |= cut_
        if isinstance(attrs := raw.get("attrs"), dict):
            for key, name in (("depth", "depth"), ("parentid", "parent_id"), ("postid", "post_id")):
                if attrs.get(key) is not None:
                    context[name] = attrs[key]
        for key, keep in (("transcript", ("status", "text")), ("quoted", ("id", "author", "text"))):
            nested = raw.get(key)
            if key == "transcript" and isinstance(nested, str):
                nested = {"text": nested}
            if isinstance(nested, dict):
                summary = {k: nested[k] for k in keep if nested.get(k) is not None}
                cut |= preview(summary)
                context[key] = summary
        if context:
            row["raw"] = context
    return row, cut


def next_steps(result, args):
    channel, action, meta = result["channel"], result["action"], result["meta"]
    if not result["ok"] or meta["truncated"] or meta["failed"] or not result["items"]:
        return
    if action in ("search", "top"):
        selected = args.fields or ITEM_KEYS
        has_url = "url" in selected and any(item["url"] for item in result["items"])
        url_only = channel in ("instagram", "rednote")
        if has_url and (url_only or channel == "reddit" or "id" not in selected):
            target = '"<url>"'
        elif "id" in selected and not url_only:
            target = {"youtube": "-- <id>", "reddit": "<post-id>"}.get(channel, "<id>")
        else:
            return
        if channel == "appstore":
            target += f' --country {result["input"]["country"]}'
        if channel == "reddit" and args.backend:
            target += f" --backend {args.backend}"
        yield f"rsrc {channel} read {target}"
    if channel == "hn" and action == "read":
        limit = min(meta["readable_comments"], hn.MAX_COMMENTS)
        if args.comments < limit:
            yield f"rsrc hn read <id> --comments {limit}"


def render(result, args):
    items = result["items"]
    meta = result["meta"]
    hints = list(next_steps(result, args))
    if args.fields:
        result["items"] = [{key: item[key] for key in args.fields} for item in items]
    elif args.brief:
        rows = []
        clipped = False
        for item in items:
            row, cut = brief(item)
            rows.append(row)
            clipped |= cut
        result["items"] = rows
        if clipped and result["ok"] and not meta["truncated"]:
            hints.append("Omit --brief for uncut item text.")
    if hints:
        meta["help"] = hints
