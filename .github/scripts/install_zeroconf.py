"""Install the Zeroconf pin from one Home Assistant Core manifest."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen


def fetch(url):
    with urlopen(url, timeout=30) as response:
        return json.load(response)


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
    manifest = fetch(f"https://raw.githubusercontent.com/home-assistant/core/{ref}/"
                     "homeassistant/components/zeroconf/manifest.json")

    # Pass only an exact package pin to pip. Fail visibly if upstream changes
    # its dependency format rather than silently testing a different version.
    pins = [req for req in manifest["requirements"]
            if re.fullmatch(r"zeroconf==[0-9]+\.[0-9]+\.[0-9]+", req)]
    if len(pins) != 1:
        raise ValueError(f"Expected one exact Zeroconf pin for Home Assistant {ref}")
    return ref, pins[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=("minimum", "stable", "dev"))
    ref, pin = resolve(parser.parse_args().channel)
    print(f"Home Assistant {ref}: {pin}", flush=True)
    subprocess.run([sys.executable, "-m", "pip", "install", pin], check=True)
