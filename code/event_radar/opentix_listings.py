"""Reconcile OPENTIX listings and iCulture schedules for the public view."""

import re
from collections import defaultdict
from urllib.parse import urlparse


def program_id(link):
    url = urlparse(link)
    if url.hostname not in {"www.opentix.life", "opentix.life"}:
        return None
    match = re.fullmatch(r"/(?:event|program)/([0-9]+)/?", url.path)
    return match[1] if match else None


def _venue(performance):
    return "".join(performance["venue"].split()).replace("臺", "台")


def _placeholder(performance):
    return performance["start"].endswith("T00:00:00") and performance["end"].endswith("T00:00:00")


def _merge(group):
    # The same tour can be returned under a previous stop's city. Match actual
    # performance starts and venues, never the top-level title or city alone.
    slots = {}
    ranges = []
    for event in group:
        for perf in event["performances"]:
            if _placeholder(perf):
                ranges.append(perf)
                continue
            # Missing venue names alone cannot establish performance identity.
            key = (perf["start"], _venue(perf) or event["id"])
            quality = (perf["city"] not in ("", "地點待確認"), perf["end"] >= perf["start"],
                       bool(perf["address"]), bool(perf["price"]))
            if key not in slots or quality > slots[key][0]:
                slots[key] = (quality, perf, event)
    if not slots:
        return group
    performances = [value[1] for value in slots.values()]
    # Drop an aggregate date span only when the corresponding detailed shows
    # are present. Keep separate listings for unmatched venues or date ranges.
    for span in ranges:
        if not any(span["start"][:10] <= p["start"][:10] <= span["end"][:10]
                   and _venue(p) and _venue(p) in _venue(span) for p in performances):
            return group

    performances.sort(key=lambda p: (p["start"], p["venue"]))
    first = performances[0]
    winner = next(item for _, perf, item in slots.values() if perf is first)
    if len(group) == 1 and len(performances) == len(winner["performances"]):
        return [dict(winner, city=first["city"] or winner["city"])]
    aliases = {key for item in group for key in [item["id"], *item["aliases"]]}
    aliases.discard(winner["id"])
    return [dict(winner, aliases=sorted(aliases), performances=performances,
                 performanceCount=len(performances), venue=first["venue"], city=first["city"] or winner["city"],
                 firstStart=first["start"], lastStart=performances[-1]["start"],
                 lastEnd=max(p["end"] or p["start"] for p in performances),
                 price=first["price"], image=winner["image"] or next((x["image"] for x in group if x["image"]), ""))]


def consolidate(events):
    result = []
    groups = defaultdict(list)
    for event in events:
        key = program_id(event["url"])
        if (not key or event["automatic"] or event["booking"] or event["checkedOn"]
                or event["source"] not in {"OPENTIX", "文化部iCulture"}):
            result.append(event)
        else:
            groups[key].append(event)
    for group in groups.values():
        result.extend(_merge(group))
    return result
