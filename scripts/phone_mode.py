"""Run AeroGraph for a phone on the same Wi-Fi: one command.

    python scripts/phone_mode.py            # build the dashboard if needed, then serve
    python scripts/phone_mode.py --rebuild  # rebuild the dashboard first

The laptop serves the dashboard and the API at one HTTPS address
(https://<laptop-ip>:8443). Phones only let a page use the camera and the
microphone over HTTPS, so a certificate for the laptop's addresses is made
once in data/tls/. It is self-signed: the phone warns once ("Your connection
is not private" -> Advanced -> Proceed), or install data/tls/aerograph-ca.pem
on the phone to remove the warning (docs/phone.md).

The phone becomes the camera (CAMERA_SOURCE=phone) and says everything
itself, so the laptop stays silent. The pairing link carries a code that works
once, for ten minutes, in its #fragment, which the browser never sends to a
server; the phone swaps it for a key of its own. scripts/pair_phone.py pairs
more phones and removes lost ones.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import os
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TLS_DIR = ROOT / "data" / "tls"
TOKEN_FILE = ROOT / "data" / "phone-token.txt"
DASHBOARD_OUT = ROOT / "frontend" / "out"


def lan_addresses() -> list[str]:
    found: set[str] = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            # No packet is sent; this only asks which interface has the route.
            s.connect(("192.0.2.1", 80))
            found.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    private = [a for a in found if ipaddress.ip_address(a).is_private and not a.startswith("127.")]
    return sorted(private)


def ensure_certificate(addresses: list[str]) -> tuple[Path, Path]:
    """A local CA and a server certificate for this laptop's addresses."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    TLS_DIR.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = TLS_DIR / "server.pem", TLS_DIR / "server-key.pem"
    names_path = TLS_DIR / "addresses.txt"
    wanted = sorted({"127.0.0.1", *addresses})
    if cert_path.exists() and names_path.exists() and names_path.read_text().split() == wanted:
        return cert_path, key_path

    now = dt.datetime.now(dt.timezone.utc)
    ca_key_path, ca_path = TLS_DIR / "aerograph-ca-key.pem", TLS_DIR / "aerograph-ca.pem"
    if ca_path.exists() and ca_key_path.exists():
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), None)
        ca_cert = x509.load_pem_x509_certificate(ca_path.read_bytes())
    else:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AeroGraph local CA")])
        ca_cert = (
            x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
            .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=825))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_path.write_bytes(ca_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
        # The same certificate in the form Android's installer expects.
        (TLS_DIR / "aerograph-ca.crt").write_bytes(ca_cert.public_bytes(serialization.Encoding.DER))

    key = ec.generate_private_key(ec.SECP256R1())
    san = [x509.DNSName("localhost")] + [x509.IPAddress(ipaddress.ip_address(a)) for a in wanted]
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AeroGraph")]))
        .issuer_name(ca_cert.subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=397))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    names_path.write_text(" ".join(wanted))
    return cert_path, key_path


def access_token() -> str:
    from dotenv import dotenv_values

    configured = (os.getenv("AEROGRAPH_AUTH_TOKEN") or dotenv_values(ROOT / ".env").get("AEROGRAPH_AUTH_TOKEN") or "").strip()
    if configured:
        return configured
    if TOKEN_FILE.exists() and TOKEN_FILE.read_text().strip():
        return TOKEN_FILE.read_text().strip()
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token)
    return token


def build_dashboard(force: bool) -> None:
    if DASHBOARD_OUT.joinpath("phone", "index.html").exists() and not force:
        return
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        sys.exit("pnpm is needed to build the dashboard: corepack enable, then run this again.")
    print("Building the dashboard (about a minute)...", flush=True)
    subprocess.run([pnpm, "build:static"], cwd=ROOT / "frontend", check=True)


def print_pairing(url: str) -> None:
    print("\n  On the phone (same Wi-Fi), open:\n")
    print(f"  {url}\n")
    try:
        import segno

        segno.make(url, error="m").terminal(compact=True)
    except (ImportError, UnicodeEncodeError):
        pass  # no QR code, or a console that can't draw it: the link is enough
    print("  The link works once, for 10 minutes. A phone paired before can just reopen the page.")
    print("  First time: Chrome warns the connection is not private. Tap Advanced,")
    print("  then Proceed. Allow the camera and the microphone when asked.\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--rebuild", action="store_true", help="rebuild the dashboard first")
    args = parser.parse_args()

    addresses = lan_addresses()
    if not addresses:
        sys.exit("No Wi-Fi or LAN address found: connect the laptop to the phone's Wi-Fi.")
    cert, key = ensure_certificate(addresses)
    token = access_token()
    code = secrets.token_urlsafe(24)
    build_dashboard(args.rebuild)

    for address in addresses:
        print_pairing(f"https://{address}:{args.port}/phone/#pair={code}")

    env = {
        **os.environ,
        "AEROGRAPH_AUTH_TOKEN": token,
        "AEROGRAPH_PAIR_CODE": code,
        "CAMERA_SOURCE": "phone",
        "AEROGRAPH_DASHBOARD_DIR": str(DASHBOARD_OUT.relative_to(ROOT)),
        # The wearer has the phone, not the laptop: the phone says everything.
        "AEROGRAPH_SERVER_SPEECH": "0",
        "AEROGRAPH_SAFETY_SERVER_SPEECH": "0",
    }
    cmd = [
        sys.executable, "-m", "uvicorn", "backend.main:app",
        "--host", "0.0.0.0", "--port", str(args.port),  # noqa: S104 - the phone is on the LAN
        "--ssl-certfile", str(cert), "--ssl-keyfile", str(key),
    ]
    sys.exit(subprocess.call(cmd, cwd=ROOT, env=env))


if __name__ == "__main__":
    main()
