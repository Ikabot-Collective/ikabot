#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import re

import httpx

import ikabot.config as config


def _parse_version_tuple(version_str):
    """Parse a version string (e.g. '7.8.0' or 'v6.9.2') into a tuple of ints.

    Returns ``None`` if no numeric components can be extracted.
    """
    text = str(version_str or "").strip()
    if text.lower().startswith("v"):
        text = text[1:].strip()
    match = re.match(r"^(\d+(?:\.\d+)*)", text)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _is_newer_version(latest, current):
    """Return True iff parsed ``latest`` is strictly greater than ``current``."""
    latest_tuple = _parse_version_tuple(latest)
    current_tuple = _parse_version_tuple(current)
    if latest_tuple is None or current_tuple is None:
        return False
    width = max(len(latest_tuple), len(current_tuple))
    latest_padded = latest_tuple + (0,) * (width - len(latest_tuple))
    current_padded = current_tuple + (0,) * (width - len(current_tuple))
    return latest_padded > current_padded


async def checkForUpdate():
    """Check PyPI asynchronously for a newer ikabot release and update config.update_msg."""
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
            resp = await client.get("https://pypi.org/pypi/ikabot/json")
        if resp.status_code != 200:
            return
        data = resp.json()
        latest = str((data.get("info") or {}).get("version") or "").strip()
        current = str(getattr(config, "IKABOT_VERSION", "") or "").strip()
        if latest and current and _is_newer_version(latest, current):
            config.update_msg = "[+] ikabot version {} is available\n".format(latest)
    except Exception:
        return
