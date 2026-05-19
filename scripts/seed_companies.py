"""Validate every (ats_provider, ats_slug) pair in companies.yaml against the live API.

Reports which slugs are alive, which 404, and which got other errors. Doesn't auto-edit
companies.yaml — surfaces the dead ones for you to fix or remove. Run:

    uv run python scripts/seed_companies.py
    uv run python scripts/seed_companies.py --update    # auto-disable dead slugs (active: false)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

import httpx
import yaml

# Add src/ to path for `workflowai` import when running directly
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workflowai.utils.http import USER_AGENT  # noqa: E402

# Endpoint templates per provider — same as the adapters use
ENDPOINTS = {
    "greenhouse":      "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=false",
    "lever":           "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby":           "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "workable":        "https://apply.workable.com/api/v3/accounts/{slug}/jobs?limit=1",
    "recruitee":       "https://{slug}.recruitee.com/api/offers/",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
}


async def check_one(client: httpx.AsyncClient, provider: str, slug: str) -> tuple[str, int | str]:
    """Return (status_label, payload_count_or_error)."""
    template = ENDPOINTS.get(provider)
    if template is None:
        return "unsupported", f"provider {provider} has no validator"

    url = template.format(slug=slug)
    try:
        resp = await client.get(url, timeout=15.0)
    except httpx.RequestError as e:
        return "network_error", str(e)

    if resp.status_code == 404:
        return "404_not_found", 0
    if resp.status_code != 200:
        return f"http_{resp.status_code}", resp.text[:100]

    # Try to count postings — best-effort, varies per ATS
    try:
        data = resp.json()
    except Exception:
        return "non_json_200", 0

    count: Any = "?"
    if provider == "greenhouse":
        count = len(data.get("jobs", []))
    elif provider == "lever":
        count = len(data) if isinstance(data, list) else len(data.get("data", []))
    elif provider == "ashby":
        count = len(data.get("jobs", []))
    elif provider == "workable":
        count = data.get("total", len(data.get("results", [])))
    elif provider == "recruitee":
        count = len(data.get("offers", []))
    elif provider == "smartrecruiters":
        count = data.get("totalFound", len(data.get("content", [])))

    return "ok", count


async def validate_all(companies: list[dict], concurrency: int = 6) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)
    headers = {"User-Agent": USER_AGENT}
    results: list[dict] = []

    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        async def _one(c: dict) -> dict:
            async with sem:
                status, info = await check_one(client, c["ats_provider"], c["ats_slug"])
            return {**c, "validate_status": status, "validate_info": info}

        tasks = [_one(c) for c in companies if c.get("active", True)]
        results = await asyncio.gather(*tasks)

    return results


def print_report(results: list[dict]) -> None:
    ok = [r for r in results if r["validate_status"] == "ok"]
    dead = [r for r in results if r["validate_status"] == "404_not_found"]
    other = [r for r in results if r["validate_status"] not in ("ok", "404_not_found")]

    print(f"\nValidated {len(results)} active companies:")
    print(f"  OK:           {len(ok)}")
    print(f"  404 not found:{len(dead)}")
    print(f"  Other errors: {len(other)}")
    print()

    if dead:
        print("=== Dead slugs (404) — recommend disabling in companies.yaml ===")
        for r in dead:
            print(f"  {r['name']:30s} ({r['ats_provider']}:{r['ats_slug']})")
        print()

    if other:
        print("=== Other errors ===")
        for r in other:
            print(f"  {r['name']:30s} {r['ats_provider']}:{r['ats_slug']} -> "
                  f"{r['validate_status']} ({str(r['validate_info'])[:60]})")
        print()

    if ok:
        print("=== Working slugs (top 20 by posting count) ===")
        ok_sorted = sorted(
            ok, key=lambda r: r["validate_info"] if isinstance(r["validate_info"], int) else 0,
            reverse=True,
        )
        for r in ok_sorted[:20]:
            print(f"  {r['name']:30s} ({r['ats_provider']}:{r['ats_slug']:25s}) "
                  f"-> {r['validate_info']} postings")


def maybe_update_yaml(companies_path: Path, results: list[dict]) -> int:
    """If --update, flip active=false on every 404 row. Returns count changed."""
    dead_keys = {(r["ats_provider"], r["ats_slug"]) for r in results if r["validate_status"] == "404_not_found"}
    if not dead_keys:
        return 0

    with companies_path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    changed = 0
    for c in data.get("companies", []):
        key = (c["ats_provider"], c["ats_slug"])
        if key in dead_keys and c.get("active", True):
            c["active"] = False
            c["notes"] = f"{c.get('notes', '') or ''} | auto-disabled 2026-05-11: slug 404'd".strip(" |")
            changed += 1

    with companies_path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, default_flow_style=False)

    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true",
                        help="Auto-flip active=false on 404 slugs (modifies companies.yaml)")
    parser.add_argument("--companies", default=str(Path(__file__).resolve().parents[1] / "companies.yaml"))
    parser.add_argument("--concurrency", type=int, default=6)
    args = parser.parse_args(argv)

    companies_path = Path(args.companies)
    with companies_path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    companies = data.get("companies", [])

    if not companies:
        print(f"No companies found in {companies_path}")
        return 1

    results = asyncio.run(validate_all(companies, concurrency=args.concurrency))
    print_report(results)

    if args.update:
        changed = maybe_update_yaml(companies_path, results)
        print(f"Disabled {changed} dead-slug companies in {companies_path}.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
