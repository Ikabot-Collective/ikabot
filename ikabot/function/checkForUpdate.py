#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import httpx

import ikabot.config as config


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
        if latest and current and latest != current:
            config.update_msg = "[+] ikabot version {} is available\n".format(latest)
    except Exception:
        return
