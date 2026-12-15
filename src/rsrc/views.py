"""Optional item projections. Only render after the source has screened its results."""

import argparse

from rsrc.channels import hn
from rsrc.envelope import ITEM_KEYS

PREVIEW = 1000
READ_INPUT = {"hn": "<id>", "x": "<id>", "youtube": "<id>", "tiktok": "<id>",
              "rednote": '"<url>"', "reddit": '"<url>"', "appstore": "<id>"}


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
    cut = preview(row)
    raw = item.get("raw")
    if isinstance(raw, dict):
        context = {k: raw[k] for k in ("kind", "depth", "parent_id", "post_id", "reply_to_id")
                   if raw.get(k) is not None}
        if item.get("source") == hn.SOURCE and raw.get("url"):
            context["url"] = raw["url"]
        for key, keep in (("transcript", ("status", "text")), ("quoted", ("id", "author", "text"))):
            if isinstance(nested := raw.get(key), dict):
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
    if action in ("search", "top") and channel in READ_INPUT:
        target = READ_INPUT[channel]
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
    meta["returned"] = len(items)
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
