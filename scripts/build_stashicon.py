#!/usr/bin/env python3
"""Build the Stash icon subscription from local and remote manifests."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlparse, urlsplit, urlunsplit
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
CATEGORY_DIRECTORIES = {
    "策略": "strategy",
    "地区": "region",
    "流媒体": "streaming",
    "机场": "airport",
    "金融": "finance",
    "游戏": "games",
    "动漫": "anime",
    "表情": "emoji",
    "群组": "group",
    "作者": "author",
    "应用": "apps",
    "其他": "other",
}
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


def request_url(url: str) -> str:
    parts = urlsplit(url)
    path = quote(parts.path, safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="=&%:/?...@!$'()*+,;-._~")
    return urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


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
                request_url(url),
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
                "relative_path": relative,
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


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii")
    ascii_value = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_value).strip("-").lower()
    return ascii_value[:48]


def mirror_relative(item: dict) -> Path:
    url_suffix = Path(unquote(urlparse(item["url"]).path)).suffix.lower()
    if url_suffix not in IMAGE_EXTENSIONS:
        raise ValueError(f"unsupported image extension: {item['url']}")
    digest = hashlib.sha256(item["url"].encode("utf-8")).hexdigest()[:10]
    source_slug = slugify(item["source_id"]) or "source"
    name_slug = slugify(item["clean_name"]) or "icon"
    filename = f"{source_slug}-{name_slug}-{digest}{url_suffix}"
    return Path("stash") / CATEGORY_DIRECTORIES[item["category"]] / filename


def download_asset(url: str, target: Path) -> str:
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            request = Request(
                request_url(url),
                headers={
                    "Accept": "image/png,image/jpeg",
                    "User-Agent": "009Mini-icon-generator/1.0",
                },
            )
            with urlopen(request, timeout=45) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                content = response.read()

            if not (
                content.startswith(b"\x89PNG\r\n\x1a\n")
                or content.startswith(b"\xff\xd8\xff")
            ):
                raise ValueError("response is not PNG or JPEG")
            if target.exists() and target.read_bytes() == content:
                return "unchanged"

            existed = target.exists()
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f"{target.name}.tmp")
            tmp.write_bytes(content)
            os.replace(tmp, target)
            return "updated" if existed else "downloaded"
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            last_error = error
            if attempt < 3:
                time.sleep(attempt)
    raise RuntimeError(str(last_error))


def sync_mirror(records: list[dict], refresh: bool) -> None:
    jobs = {}
    for item in records:
        if item["is_local"]:
            continue
        target = ROOT / item["mirror_path"]
        if refresh or not target.exists():
            jobs[target] = item["url"]

    if not jobs:
        print("mirror: all remote icons are present")
        return

    errors = []
    warnings = []
    results = Counter()
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = {
            pool.submit(download_asset, url, target): target
            for target, url in jobs.items()
        }
        for completed, future in enumerate(as_completed(futures), start=1):
            target = futures[future]
            try:
                results[future.result()] += 1
            except Exception as error:
                if target.exists():
                    warnings.append(f"{target}: {error}")
                else:
                    errors.append(f"{target}: {error}")
            if completed % 500 == 0:
                print(f"mirror: checked {completed}/{len(jobs)}")

    for warning in warnings:
        print(f"mirror warning: {warning}", file=sys.stderr)
    if errors:
        preview = "\n".join(errors[:10])
        raise RuntimeError(
            f"mirror failed for {len(errors)} icons; first errors:\n{preview}"
        )
    print(
        "mirror: "
        + ", ".join(f"{key}={value}" for key, value in sorted(results.items()))
    )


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
            record = {
                "category": category,
                "clean_name": name,
                "source_id": source["id"],
                "source_label": source["label"],
                "url": url,
                "is_local": source["type"] == "local",
            }
            if record["is_local"]:
                record["mirror_path"] = Path(icon["relative_path"])
                record["own_url"] = url
            else:
                record["mirror_path"] = mirror_relative(record)
                relative = record["mirror_path"].as_posix()
                record["own_url"] = f"{raw_base.rstrip('/')}/{quote(relative, safe='/')}"
            records.append(record)

    category_rank = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    records.sort(
        key=lambda item: (
            category_rank.get(item["category"], len(CATEGORY_ORDER)),
            item["clean_name"].casefold(),
            item["source_label"].casefold(),
            item["url"],
        )
    )

    sync_mirror(records, refresh=refresh)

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
                "url": item["own_url"],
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
