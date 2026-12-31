"""Install the Zeroconf pin from one Home Assistant Core manifest."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def fetch(url, fallback=None):
    """Retry transient failures and bypass a busy raw content server."""
    for attempt in range(3):
        try:
            target = fallback if attempt == 1 and fallback else url
            accept = "application/vnd.github.raw+json" if fallback else "application/json"
            request = Request(target, headers={"Accept": accept})
            # Local runs can fetch public data anonymously. Never forward
            # credentials to raw content hosts or a redirect destination.
            token = os.environ.get("GITHUB_TOKEN")
            if token and target.startswith("https://api.github.com/repos/home-assistant/core/"):
                request.add_unredirected_header("Authorization", f"Bearer {token}")
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except (URLError, TimeoutError) as error:
            if isinstance(error, HTTPError) and error.code < 500 and error.code not in (403, 429):
                raise
            if attempt == 2:
                raise
            print(f"Retrying {target} after {error}", flush=True)
            time.sleep(2 ** attempt)


def resolve(channel):
    if channel == "minimum":
        ref = json.loads((Path(__file__).resolve().parents[2] / "hacs.json").read_text())["homeassistant"]
    elif channel == "stable":
        # GitHub's latest release endpoint excludes drafts and prereleases.
        ref = fetch("https://api.github.com/repos/home-assistant/core/releases/latest")["tag_name"]
    elif channel == "dev":
        ref = "dev"
    else:
        raise ValueError(f"Unknown Home Assistant channel: {channel}")

    if channel != "dev" and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", ref):
        raise ValueError(f"Unexpected Home Assistant release: {ref}")
    path = "homeassistant/components/zeroconf/manifest.json"
    manifest = fetch(
        f"https://raw.githubusercontent.com/home-assistant/core/{ref}/{path}",
        f"https://api.github.com/repos/home-assistant/core/contents/{path}?ref={ref}",
    )

    # Pass only an exact package pin to pip. Fail visibly if upstream changes
    # its dependency format rather than silently testing a different version.
    pins = [req for req in manifest["requirements"]
            if re.fullmatch(r"zeroconf==[0-9]+\.[0-9]+\.[0-9]+", req)]
    if len(pins) != 1:
        raise ValueError(f"Expected one exact Zeroconf pin for Home Assistant {ref}")
    return ref, pins[0]


def install(channel):
    ref, pin = resolve(channel)
    print(f"Home Assistant {ref}: {pin}", flush=True)
    # Package installation does not need the runner's API credentials.
    env = os.environ.copy()
    env.pop("GITHUB_TOKEN", None)
    subprocess.run([sys.executable, "-m", "pip", "install", pin], check=True, env=env)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=("minimum", "stable", "dev"))
    install(parser.parse_args().channel)
