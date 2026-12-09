#!/usr/bin/env python3
"""Build the Stash icon subscription from local and remote manifests."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
CATEGORY_ORDER = [
    "策略",
    "地区",
    "流媒体",
    "机场",
    "金融",
    "游戏",
    "动漫",
    "表情",
    "群组",
    "作者",
    "应用",
    "其他",
]
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
NAME_EXTENSION_RE = re.compile(r"\.(?:jpe?g|png)$", re.IGNORECASE)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def validate_manifest(manifest: object, source_id: str) -> list[dict]:
    if not isinstance(manifest, dict):
        raise ValueError(f"{source_id}: manifest root must be an object")

    icons = manifest.get("icons")
    if not isinstance(icons, list) or not icons:
        raise ValueError(f"{source_id}: icons must be a non-empty array")

    valid = []
    for index, icon in enumerate(icons, start=1):
        if not isinstance(icon, dict):
            raise ValueError(f"{source_id}: icons[{index}] must be an object")
        name = icon.get("name")
        url = icon.get("url")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{source_id}: icons[{index}].name is invalid")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError(f"{source_id}: icons[{index}].url is invalid")
        valid.append({"name": name.strip(), "url": url.strip()})

    return valid


def fetch_manifest(url: str) -> dict:
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "009Mini-icon-generator/1.0",
                },
            )
            with urlopen(request, timeout=30) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                return json.loads(response.read().decode("utf-8-sig"))
        except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            last_error = error
            if attempt < 3:
                time.sleep(attempt * 2)
    raise RuntimeError(str(last_error))


def load_remote_source(source: dict) -> list[dict]:
    source_id = source["id"]
    cache_path = ROOT / source["cache"]
    manifest = fetch_manifest(source["manifest"])
    icons = validate_manifest(manifest, source_id)
    write_json(cache_path, manifest)
    print(f"{source_id}: fetched {len(icons)} icons")
    return icons


def load_cached_source(source: dict) -> list[dict]:
    source_id = source["id"]
    cache_path = ROOT / source["cache"]
    if not cache_path.exists():
        raise FileNotFoundError(
            f"{source_id}: no cache at {cache_path}; run with --refresh once"
        )
    icons = validate_manifest(read_json(cache_path), source_id)
    print(f"{source_id}: using cached {len(icons)} icons")
    return icons


def local_icons(source: dict, raw_base: str) -> list[dict]:
    directory = ROOT / source["directory"]
    if not directory.is_dir():
        raise FileNotFoundError(f"{source['id']}: missing directory {directory}")

    icons = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        relative = path.relative_to(ROOT).as_posix()
        icons.append(
            {
                "name": path.stem,
                "url": f"{raw_base.rstrip('/')}/{quote(relative, safe='/')}",
            }
        )

    if not icons:
        raise ValueError(f"{source['id']}: no supported images in {directory}")
    print(f"{source['id']}: found {len(icons)} local icons")
    return icons


def clean_name(raw_name: str, url: str) -> str:
    name = html.unescape(raw_name).strip()
    name = NAME_EXTENSION_RE.sub("", name)
    name = re.sub(r"\s+", " ", name).strip()
    if name:
        return name
    return Path(urlparse(url).path).stem or "未命名"


def category_for(source: dict, name: str, url: str, rules: list[dict]) -> str:
    url_path = urlparse(url).path.casefold()
    for rule in source.get("path_categories", []):
        if rule["contains"].casefold() in url_path:
            return rule["category"]

    for rule in rules:
        if re.search(rule["pattern"], name, flags=re.IGNORECASE):
            return rule["category"]

    return source.get("default_category", "应用")


def build(refresh: bool) -> None:
    config = read_json(ROOT / "scripts/stashicon_sources.json")
    raw_base = config["raw_base"]
    records = []
    seen_urls = set()
    duplicate_urls = 0

    for source in config["sources"]:
        if source["type"] == "local":
            icons = local_icons(source, raw_base)
        elif refresh:
            try:
                icons = load_remote_source(source)
            except Exception as error:
                print(
                    f"{source['id']}: refresh failed ({error}); using cache",
                    file=sys.stderr,
                )
                icons = load_cached_source(source)
        else:
            icons = load_cached_source(source)

        for icon in icons:
            url = icon["url"].strip()
            if url in seen_urls:
                duplicate_urls += 1
                continue
            seen_urls.add(url)

            name = clean_name(icon["name"], url)
            category = category_for(source, name, url, config["name_categories"])
            records.append(
                {
                    "category": category,
                    "clean_name": name,
                    "source_label": source["label"],
                    "url": url,
                }
            )

    category_rank = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    records.sort(
        key=lambda item: (
            category_rank.get(item["category"], len(CATEGORY_ORDER)),
            item["clean_name"].casefold(),
            item["source_label"].casefold(),
            item["url"],
        )
    )

    name_counts: Counter[tuple[str, str, str]] = Counter()
    icons = []
    for item in records:
        name_key = (
            item["category"],
            item["clean_name"].casefold(),
            item["source_label"],
        )
        name_counts[name_key] += 1
        occurrence = name_counts[name_key]
        source_label = item["source_label"]
        if occurrence > 1:
            source_label = f"{source_label} · {occurrence}"
        icons.append(
            {
                "name": f"{item['category']} · {item['clean_name']}（{source_label}）",
                "url": item["url"],
            }
        )

    output = {
        "name": config["name"],
        "description": config["description"],
        "icons": icons,
    }
    write_json(ROOT / config["output"], output)

    by_category = Counter(icon["name"].split(" · ", 1)[0] for icon in icons)
    print(f"build: {len(icons)} icons, {duplicate_urls} exact-URL duplicates removed")
    print(
        "categories: "
        + ", ".join(
            f"{category}={by_category[category]}"
            for category in CATEGORY_ORDER
            if by_category[category]
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="refresh remote manifests, falling back to cached copies",
    )
    args = parser.parse_args()
    build(refresh=args.refresh)


if __name__ == "__main__":
    main()
