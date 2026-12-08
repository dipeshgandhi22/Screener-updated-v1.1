"""
Corporate Network, Proxy & Native TLS Bootstrap for Standalone On-Device Runs.

Ensures Indian Stock Terminal works seamlessly on office laptops behind corporate
SSL inspection proxies (Zscaler, Netskope, Palo Alto, Forcepoint, Cisco Umbrella):
1. Injects the OS native trust store into Python's `ssl` module via `truststore`.
2. Exports OS root/intermediate certificates (Windows Certificate Store / macOS Keychain /
   Linux system CA store) merged with `certifi` into a cached PEM bundle and sets
   `CURL_CA_BUNDLE`, `REQUESTS_CA_BUNDLE`, and `SSL_CERT_FILE` so `curl_cffi` (BoringSSL/libcurl)
   and `yfinance` trust corporate root CAs automatically.
3. Propagates OS-configured HTTP/HTTPS proxies (WinINET / macOS System Settings) into the
   environment while always bypassing `127.0.0.1` and `localhost`.
"""

from __future__ import annotations

import logging
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

import app_paths

logger = logging.getLogger("network_trust")

_CONFIGURED = False
_CA_CACHE_TTL_SECONDS = 24 * 3600


def _ensure_no_proxy_localhost() -> None:
    """Guarantee localhost / 127.0.0.1 never routes through an outbound corporate proxy."""
    existing = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    parts = [p.strip() for p in existing.split(",") if p.strip()]
    for local_host in ("127.0.0.1", "localhost", "::1"):
        if local_host not in parts:
            parts.append(local_host)
    joined = ",".join(parts)
    os.environ["NO_PROXY"] = joined
    os.environ["no_proxy"] = joined


def _propagate_os_proxies() -> None:
    """Propagate Windows/macOS OS-configured proxies to env vars if not already set."""
    _ensure_no_proxy_localhost()
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return

    http_proxy = proxies.get("http")
    https_proxy = proxies.get("https") or http_proxy

    if http_proxy and not (os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")):
        os.environ["HTTP_PROXY"] = http_proxy
        os.environ["http_proxy"] = http_proxy
    if https_proxy and not (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")):
        os.environ["HTTPS_PROXY"] = https_proxy
        os.environ["https_proxy"] = https_proxy


def _read_certifi_pem() -> str:
    try:
        import certifi
        cert_path = certifi.where()
        if cert_path and os.path.isfile(cert_path):
            return Path(cert_path).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        pass
    return ""


def _export_windows_ca_pem() -> str:
    """Extract X.509 certificates from Windows ROOT and CA stores using Python stdlib."""
    if not hasattr(ssl, "enum_certificates"):
        return ""
    pem_blocks: list[str] = []
    seen: set[bytes] = set()
    for store_name in ("ROOT", "CA"):
        try:
            for cert_bytes, encoding, _trust in ssl.enum_certificates(store_name):
                if encoding != "x509_asn" or cert_bytes in seen:
                    continue
                seen.add(cert_bytes)
                try:
                    pem_blocks.append(ssl.DER_cert_to_PEM_cert(cert_bytes))
                except Exception:
                    continue
        except Exception:
            continue
    return "\n".join(pem_blocks)


def _export_macos_ca_pem() -> str:
    """Extract trusted root & corporate CAs from macOS System Keychains."""
    keychains = [
        "/System/Library/Keychains/SystemRootCertificates.keychain",
        "/Library/Keychains/System.keychain",
    ]
    user_login_kc = os.path.expanduser("~/Library/Keychains/login.keychain-db")
    if os.path.exists(user_login_kc):
        keychains.append(user_login_kc)

    pem_chunks: list[str] = []
    for kc in keychains:
        if not os.path.exists(kc):
            continue
        try:
            res = subprocess.run(
                ["security", "find-certificate", "-a", "-p", kc],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                pem_chunks.append(res.stdout.strip())
        except Exception:
            continue
    return "\n".join(pem_chunks)


def _find_linux_system_ca() -> Optional[str]:
    for candidate in (
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/ca-bundle.pem",
        "/etc/ssl/cert.pem",
    ):
        if os.path.isfile(candidate) and os.path.getsize(candidate) > 1024:
            return candidate
    return None


def _build_or_get_ca_bundle() -> Optional[str]:
    """Return path to a PEM CA bundle that includes OS corporate root certificates."""
    # Respect explicit user/IT environment overrides first
    for env_key in ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        val = os.environ.get(env_key, "").strip()
        if val and os.path.isfile(val):
            return val

    if sys.platform.startswith("linux"):
        return _find_linux_system_ca()

    cache_path = app_paths.get_data_dir() / "system_ca_bundle.pem"
    try:
        if cache_path.exists() and cache_path.stat().st_size > 4096:
            age = time.time() - cache_path.stat().st_mtime
            if age < _CA_CACHE_TTL_SECONDS:
                return str(cache_path)
    except Exception:
        pass

    os_pem = ""
    if sys.platform == "win32":
        os_pem = _export_windows_ca_pem()
    elif sys.platform == "darwin":
        os_pem = _export_macos_ca_pem()

    if not os_pem.strip():
        return None

    base_pem = _read_certifi_pem()
    combined = "\n".join(part for part in (base_pem.strip(), os_pem.strip()) if part) + "\n"
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_suffix(".pem.tmp")
        tmp_path.write_text(combined, encoding="utf-8")
        os.replace(tmp_path, cache_path)
        return str(cache_path)
    except Exception:
        return None


def configure_corporate_network() -> dict[str, object]:
    """Idempotently initialize native OS TLS trust, curl_cffi CA bundle, and OS proxies."""
    global _CONFIGURED
    if _CONFIGURED:
        return {"configured": True}

    _CONFIGURED = True
    truststore_active = False

    # 1. Hook Python's ssl module into Windows Cert Store / macOS Keychain / Linux CAs
    try:
        import truststore
        truststore.inject_into_ssl()
        truststore_active = True
    except Exception:
        pass

    # 2. Propagate OS-configured proxies while bypassing localhost
    _propagate_os_proxies()

    # 3. Export merged OS + certifi CA bundle so curl_cffi (libcurl/BoringSSL) trusts Zscaler/Netskope
    ca_bundle = _build_or_get_ca_bundle()
    if ca_bundle:
        for env_key in ("CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
            if not os.environ.get(env_key):
                os.environ[env_key] = ca_bundle

    return {
        "configured": True,
        "truststore": truststore_active,
        "ca_bundle": ca_bundle,
    }
