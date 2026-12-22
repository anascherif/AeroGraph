"""Pair another phone, or cut one off, while scripts/phone_mode.py is running.

    python scripts/pair_phone.py                # a new link and QR code: works once, for 10 minutes
    python scripts/pair_phone.py --list
    python scripts/pair_phone.py --remove ID    # a lost phone is out at once
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import ssl
import sys
import urllib.error
import urllib.request

from phone_mode import TLS_DIR, access_token, lan_addresses, print_pairing


def call(method: str, path: str, port: int) -> dict:
    request = urllib.request.Request(f"https://127.0.0.1:{port}{path}", method=method,
                                     headers={"Authorization": f"Bearer {access_token()}"})
    trust = ssl.create_default_context(cafile=str(TLS_DIR / "aerograph-ca.pem"))
    try:
        with urllib.request.urlopen(request, context=trust, timeout=10) as answer:  # noqa: S310 - always https here
            return json.load(answer)
    except urllib.error.HTTPError as err:
        sys.exit("No phone has that ID. See --list." if err.code == 404 else f"The server answered {err.code}.")
    except (OSError, urllib.error.URLError):
        sys.exit("AeroGraph is not running. Start it first: python scripts/phone_mode.py")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--remove", metavar="ID")
    args = parser.parse_args()

    if args.remove:
        call("DELETE", f"/v1/devices/{args.remove}", args.port)
        print("Removed. That phone can't connect any more.")
    elif args.list:
        phones = call("GET", "/v1/devices", args.port)["devices"]
        for p in phones:
            seen = dt.datetime.fromtimestamp(p["last_seen"]).strftime("%Y-%m-%d %H:%M")
            print(f"  {p['id']}  {p['name']:20s} last seen {seen}")
        if not phones:
            print("No phone has been paired yet.")
    else:
        code = call("POST", "/v1/devices/code", args.port)["code"]
        for address in lan_addresses():
            print_pairing(f"https://{address}:{args.port}/phone/#pair={code}")


if __name__ == "__main__":
    main()
