"""Ubuntu host-side public TLS provisioning for the production Compose deployment."""

import fcntl
import ipaddress
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

STATE = Path("/var/lib/voice-service-agent/tls")
ENV_FILE = Path(".env")
TLS_KEYS = ("WEB_TLS_CERT_FILE", "WEB_TLS_KEY_FILE")
CONFIG_KEYS = {*TLS_KEYS, "PUBLIC_ORIGIN", "LIVEKIT_URL", "TLS_ACME_WEBROOT", "VOICE_PROVIDER"}
COMPOSE = ["docker", "compose", "--env-file", ".env", "-f", "deploy/compose.production.yaml"]


def settings(content):
    values = {}
    for line in content.splitlines():
        key, separator, value = line.partition("=")
        if separator and key in CONFIG_KEYS:
            values[key] = value.strip()
    return values


def endpoint(value, scheme):
    url = urlsplit(value)
    if (
        url.scheme != scheme
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError(f"Expected a {scheme} origin in .env")
    host = url.hostname
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if (
            not re.fullmatch(r"[a-zA-Z0-9.-]+", host)
            or host == "example.com"
            or host.endswith(".example.com")
        ):
            raise ValueError("Set a real DNS name in .env") from None
        return host
    if address.version != 4:
        raise ValueError("The deployment supports DNS names and IPv4 addresses")
    return str(address)


def usable(cert, key, hosts, roots):
    if not cert.is_file() or not key.is_file():
        return False
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key, password=b"")
    except OSError:
        return False
    san = subprocess.run(
        ["openssl", "x509", "-in", cert, "-noout", "-ext", "subjectAltName"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    checks = [["openssl", "x509", "-in", cert, "-noout", "-checkend", "172800"]]
    for host in hosts:
        try:
            ipaddress.ip_address(host)
            flag = "-verify_ip"
        except ValueError:
            if "DNS:" not in san:
                return False
            flag = "-verify_hostname"
        checks.append(
            [
                "openssl",
                "verify",
                "-purpose",
                "sslserver",
                flag,
                host,
                "-CAfile",
                roots,
                "-no-CApath",
                "-no-CAstore",
                "-untrusted",
                cert,
                cert,
            ]
        )
    return all(
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        for command in checks
    )


def save_paths(env, original, paths):
    replacements = dict(zip(TLS_KEYS, map(str, paths), strict=True))
    lines = []
    for line in original.splitlines():
        key = line.partition("=")[0]
        lines.append(f"{key}={replacements[key]}" if key in replacements else line)
    present = settings(original)
    lines.extend(f"{key}={value}" for key, value in replacements.items() if key not in present)
    with tempfile.NamedTemporaryFile(mode="w", prefix=".env.", dir=env.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            stat = env.stat()
            os.fchown(out.fileno(), stat.st_uid, stat.st_gid)
            out.write("\n".join(lines) + "\n")
            out.flush()
            os.fsync(out.fileno())
            if env.read_text() != original:
                raise ValueError(".env changed during issuance. Run the command again.")
            os.replace(temporary, env)
        finally:
            temporary.unlink(missing_ok=True)


def certbot_executable():
    snap_bin = Path("/snap/bin/certbot")
    for binary in (shutil.which("certbot"), str(snap_bin) if snap_bin.exists() else None):
        if binary:
            version = subprocess.check_output([binary, "--version"], text=True)
            match = re.search(r"certbot (\d+)\.(\d+)", version)
            if match and tuple(map(int, match.groups())) >= (5, 4):
                return binary
    if not shutil.which("snap"):
        raise ValueError("Install Certbot 5.4+ or Ubuntu snapd, then rerun")
    action = ["refresh", "certbot"] if snap_bin.exists() else ["install", "--classic", "certbot"]
    subprocess.run(["snap", *action], check=True)
    return str(snap_bin)


def provision(env, state, roots):
    original = env.read_text()
    values = settings(original)
    hosts = [endpoint(values["PUBLIC_ORIGIN"], "https")]
    if values.get("VOICE_PROVIDER", "sophon_live") == "sophon_live":
        hosts.append(endpoint(values["LIVEKIT_URL"], "wss"))
    hosts = list(dict.fromkeys(hosts))
    configured = [Path(values.get(key, "")) for key in TLS_KEYS]
    if all(path.is_absolute() for path in configured) and usable(*configured, hosts, roots):
        print(f"Reusing verified certificate: {configured[0]}", flush=True)
        return configured[0]

    link = state / "current"
    names = ("fullchain.pem", "privkey.pem")
    paths = [link / name for name in names]
    if usable(*paths, hosts, roots):
        save_paths(env, original, paths)
        return paths[0]

    # Stage a complete, independent lineage. A failed order cannot damage the active pair.
    generations = state / "generations"
    generations.mkdir(exist_ok=True)
    accounts = state / "accounts"
    accounts.mkdir(mode=0o700, exist_ok=True)
    candidate = Path(tempfile.mkdtemp(prefix="order-", dir=generations))
    activated = False
    try:
        (candidate / "accounts").symlink_to(accounts)
        certbot = certbot_executable()
        command = [
            certbot,
            "certonly",
            "--config-dir",
            str(candidate),
            "--non-interactive",
            "--agree-tos",
            "--register-unsafely-without-email",
            "--cert-name",
            "voice-service-agent",
        ]
        webroot = values.get("TLS_ACME_WEBROOT", "")
        if webroot:
            if not Path(webroot).is_absolute() or not Path(webroot).is_dir():
                raise ValueError("TLS_ACME_WEBROOT must be an existing absolute webroot directory")
            command.extend(["--webroot", "-w", webroot])
        else:
            command.append("--standalone")
        for host in hosts:
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                command.extend(["-d", host])
            else:
                command.extend(["--ip-address", host])
        if "--ip-address" in command:
            command.extend(["--preferred-profile", "shortlived"])
        subprocess.run(command, check=True)
        lineage = candidate / "live" / "voice-service-agent"
        if not usable(*(lineage / name for name in names), hosts, roots):
            raise ValueError("Issued certificate failed chain, identity, lifetime or key validation")
        pending = state / "current.new"
        pending.unlink(missing_ok=True)
        pending.symlink_to(lineage)
        if env.read_text() != original:
            pending.unlink()
            raise ValueError(".env changed during issuance. Run the command again.")
        os.replace(pending, link)
        activated = True
        if configured != paths:
            save_paths(env, original, paths)
        print(f"Installed verified certificate: {paths[0]}", flush=True)
        return paths[0]
    finally:
        if not activated:
            shutil.rmtree(candidate)


def prune_inactive_orders(state, cert):
    current = state / "current"
    if cert != current / "fullchain.pem" or not current.is_symlink():
        return
    generations = state / "generations"
    lineage = current.resolve()
    if not lineage.is_relative_to(generations) or lineage == generations:
        return
    active = lineage.relative_to(generations).parts[0]
    for order in generations.glob("order-*"):
        if order.name != active and order.is_dir() and not order.is_symlink():
            shutil.rmtree(order)


def check(env, state, scheduled):
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (state / "provision.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Ubuntu's enabled distribution roots exclude locally installed private CAs.
        with tempfile.NamedTemporaryFile() as roots:
            for entry in Path("/etc/ca-certificates.conf").read_text().splitlines():
                if entry.startswith("mozilla/"):
                    roots.write((Path("/usr/share/ca-certificates") / entry).read_bytes() + b"\n")
            if roots.tell() == 0:
                raise ValueError("Install Ubuntu ca-certificates with Mozilla public roots enabled")
            roots.flush()
            cert = provision(env, state, roots.name)
        prune_inactive_orders(state, cert)
        if scheduled:
            running = subprocess.check_output([*COMPOSE, "ps", "-q", "--status", "running", "web"])
            if running.strip():
                try:
                    served = ssl.get_server_certificate(("127.0.0.1", 8087), timeout=10)
                    served_der = ssl.PEM_cert_to_DER_cert(served)
                except OSError:
                    served_der = None
                leaf = (
                    cert.read_text().partition("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----"
                )
                if served_der != ssl.PEM_cert_to_DER_cert(leaf):
                    subprocess.run(
                        [*COMPOSE, "up", "-d", "--no-deps", "--force-recreate", "--wait", "web"], check=True
                    )


if __name__ == "__main__":
    try:
        check(ENV_FILE, STATE, sys.argv[1:] == ["--scheduled"])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"TLS setup failed: {error}")
