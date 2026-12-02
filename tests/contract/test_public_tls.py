import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ensure_tls.py"
spec = importlib.util.spec_from_file_location("ensure_tls", SCRIPT)
tls = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tls)


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    if not shutil.which("openssl") or not re.match(
        rb"OpenSSL (?:[3-9]|[1-9][0-9]+)\.", subprocess.check_output(["openssl", "version"])
    ):
        pytest.skip("Ubuntu TLS provisioning requires OpenSSL 3 or newer")
    root = tmp_path / "root.pem"
    key = tmp_path / "privkey.pem"
    cert = tmp_path / "leaf.pem"
    chain = tmp_path / "fullchain.pem"

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=tmp_path, check=True, capture_output=True)

    openssl(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=Fixture CA",
        "-keyout",
        "root.key",
        "-out",
        root,
        "-days",
        "30",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
    )
    openssl(
        "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=portal.test", "-keyout", key, "-out", "leaf.csr"
    )
    (tmp_path / "extensions").write_text(
        "subjectAltName=DNS:portal.test,IP:192.0.2.10\nextendedKeyUsage=serverAuth\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        "leaf.csr",
        "-CA",
        root,
        "-CAkey",
        "root.key",
        "-CAcreateserial",
        "-extfile",
        "extensions",
        "-days",
        "10",
        "-out",
        cert,
    )
    chain.write_bytes(cert.read_bytes() + root.read_bytes())
    env = tmp_path / ".env"
    env.write_text(
        f"PUBLIC_ORIGIN=https://portal.test:8087\nLIVEKIT_URL=wss://192.0.2.10:7880\n"
        f"WEB_TLS_CERT_FILE={chain}\nWEB_TLS_KEY_FILE={key}\nPOSTGRES_PASSWORD=unchanged\n"
    )
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    return env, state, root, chain, key


def test_reuse_valid_pair_and_reject_wrong_identity_or_key(deployment):
    env, state, roots, chain, key = deployment
    original = env.read_bytes()
    assert tls.provision(env, state, roots) == chain
    assert env.read_bytes() == original
    assert not list(state.iterdir())
    assert not tls.usable(chain, key, ["other.test"], roots)
    assert not tls.usable(chain, key, ["192.0.2.11"], roots)
    assert not tls.usable(chain, key.parent / "root.key", ["portal.test"], roots)


@pytest.mark.parametrize("webroot", [False, True])
def test_issue_failure_then_replace_and_reuse(deployment, webroot, monkeypatch):
    env, state, roots, chain, key = deployment
    source_key = key.with_name("fixture-key")
    key.rename(source_key)
    if webroot:
        env.write_text(env.read_text() + f"TLS_ACME_WEBROOT={state}\n")
    original = env.read_bytes()
    orders = []

    def issue(args, **kwargs):
        if args[0] != "certbot-fixture":
            return real_run(args, **kwargs)
        orders.append(args)
        location = Path(args[args.index("--config-dir") + 1]) / "live/voice-service-agent"
        location.mkdir(parents=True)
        if len(orders) == 1:
            raise subprocess.CalledProcessError(1, args)
        (location / "fullchain.pem").write_bytes(chain.read_bytes())
        shutil.copyfile(source_key, location / "privkey.pem")

    real_run = subprocess.run
    monkeypatch.setattr(tls, "certbot_executable", lambda: "certbot-fixture")
    monkeypatch.setattr(subprocess, "run", issue)
    with pytest.raises(subprocess.CalledProcessError):
        tls.provision(env, state, roots)
    assert env.read_bytes() == original
    assert not list((state / "generations").iterdir())
    issued = tls.provision(env, state, roots)
    assert issued == state / "current/fullchain.pem"
    assert issued.read_bytes() == chain.read_bytes()
    assert tls.settings(env.read_text())["WEB_TLS_CERT_FILE"] == str(issued)
    assert "POSTGRES_PASSWORD=unchanged" in env.read_text()
    assert tls.provision(env, state, roots) == issued
    assert len(orders) == 2
    assert "--ip-address" in orders[-1] and "shortlived" in orders[-1]
    assert ("--webroot" if webroot else "--standalone") in orders[-1]


def test_short_lifetime_and_untrusted_issuer(deployment):
    _, _, roots, chain, key = deployment
    assert not tls.usable(chain, key, ["portal.test"], key)
    short = key.with_name("near-expiry.pem")
    subprocess.run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            "leaf.csr",
            "-CA",
            roots,
            "-CAkey",
            "root.key",
            "-extfile",
            "extensions",
            "-days",
            "1",
            "-out",
            short,
        ],
        cwd=key.parent,
        check=True,
        capture_output=True,
    )
    assert not tls.usable(short, key, ["portal.test"], roots)


@pytest.mark.parametrize("relative_lineage", ["", "live/voice-service-agent"])
def test_cleanup_preserves_active_order_and_external_paths(tmp_path, relative_lineage):
    orders = tmp_path / "generations"
    active = orders / "order-active"
    lineage = active / relative_lineage
    lineage.mkdir(parents=True)
    (orders / "order-obsolete").mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (orders / "order-external").symlink_to(external)
    (tmp_path / "current").symlink_to(lineage)
    tls.prune_inactive_orders(tmp_path, tmp_path / "current/fullchain.pem")
    assert lineage.is_dir()
    assert not (orders / "order-obsolete").exists()
    assert (orders / "order-external").is_symlink() and external.is_dir()
