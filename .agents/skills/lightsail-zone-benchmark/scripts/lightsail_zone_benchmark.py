#!/usr/bin/env python3
"""
Sequential, TUN-bypassing AWS Lightsail region/AZ benchmark for VLESS + XTLS-Vision + Reality.

Creates one ephemeral Ubuntu 24.04 Lightsail instance per AZ with a minimal Xray
systemd user-data bootstrap, opens port 443, optionally benchmarks both baseline
(cubic) and BBR (fq + tcp_bbr) on the exact same VM with strict sysctl validation,
and deletes the instance immediately before advancing to the next AZ.
"""

import argparse
import concurrent.futures
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid as uuid_lib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent


def find_repo_root() -> Optional[Path]:
    for parent in [SCRIPT_DIR, *SCRIPT_DIR.parents]:
        if (parent / "lightsail.tf").exists() and (parent / ".git").exists():
            return parent
    return None


REPO_ROOT = find_repo_root()

# Verified live against AWS Lightsail regions
COUNTRY_REGIONS: Dict[str, str] = {
    "SG": "ap-southeast-1",
    "JP": "ap-northeast-1",
    "KR": "ap-northeast-2",
    "HK": "ap-east-1",
    "IN": "ap-south-1",
    "AU": "ap-southeast-2",
    "US": "us-west-2",
    "US-OR": "us-west-2",
}

DEFAULT_ASIA_REGIONS = ["SG", "JP", "KR", "HK"]

# Fallback AZ list when --discover-zones is not passed
DEFAULT_REGION_ZONES: List[Tuple[str, str, str]] = [
    ("SG", "ap-southeast-1", "ap-southeast-1a"),
    ("SG", "ap-southeast-1", "ap-southeast-1b"),
    ("SG", "ap-southeast-1", "ap-southeast-1c"),
    ("JP", "ap-northeast-1", "ap-northeast-1a"),
    ("JP", "ap-northeast-1", "ap-northeast-1c"),
    ("JP", "ap-northeast-1", "ap-northeast-1d"),
    ("KR", "ap-northeast-2", "ap-northeast-2a"),
    ("KR", "ap-northeast-2", "ap-northeast-2b"),
    ("KR", "ap-northeast-2", "ap-northeast-2c"),
    ("KR", "ap-northeast-2", "ap-northeast-2d"),
    ("HK", "ap-east-1", "ap-east-1a"),
    ("HK", "ap-east-1", "ap-east-1b"),
    ("HK", "ap-east-1", "ap-east-1c"),
    ("IN", "ap-south-1", "ap-south-1a"),
    ("IN", "ap-south-1", "ap-south-1b"),
    ("IN", "ap-south-1", "ap-south-1c"),
    ("AU", "ap-southeast-2", "ap-southeast-2a"),
    ("AU", "ap-southeast-2", "ap-southeast-2b"),
    ("AU", "ap-southeast-2", "ap-southeast-2c"),
    ("US", "us-west-2", "us-west-2a"),
    ("US", "us-west-2", "us-west-2b"),
    ("US", "us-west-2", "us-west-2c"),
    ("US", "us-west-2", "us-west-2d"),
]

# Known active IPv4 nano bundles (overridden dynamically by get-bundles when not --dry-run)
DEFAULT_NANO_BUNDLES: Dict[str, str] = {
    "ap-southeast-1": "nano_3_0",
    "ap-northeast-1": "nano_3_0",
    "ap-northeast-2": "nano_3_0",
    "ap-east-1": "nano_3_1",
    "ap-south-1": "nano_3_1",
    "ap-southeast-2": "nano_3_2",
    "us-west-2": "nano_3_0",
}

LATENCY_ENDPOINTS = [
    {
        "key": "youtube",
        "name": "YouTube",
        "url": "https://www.youtube.com/generate_204",
        "ok_codes": {204, 200},
        "head": False,
        "category": "Video / YouTube",
    },
    {
        "key": "gemini_app",
        "name": "Gemini App",
        "url": "https://gemini.google.com/",
        "ok_codes": {200, 301, 302},
        "head": True,
        "category": "Gemini Web/App",
    },
    {
        "key": "gemini_api",
        "name": "Gemini API",
        "url": "https://generativelanguage.googleapis.com/",
        "ok_codes": {200, 401, 403, 404},
        "head": False,
        "category": "Gemini / AI API",
    },
    {
        "key": "antigravity_api",
        "name": "Antigravity API",
        "url": "https://cloudcode-pa.googleapis.com/",
        "ok_codes": {200, 401, 403, 404},
        "head": False,
        "category": "Antigravity Backend",
    },
    {
        "key": "cloudflare",
        "name": "Cloudflare",
        "url": "https://cp.cloudflare.com/generate_204",
        "ok_codes": {204, 200},
        "head": False,
        "category": "Global CDN",
    },
]

GOOGLE_CDN_TEST_URL = (
    "https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/"
    "google-cloud-cli-darwin-arm.tar.gz"
)


@dataclass
class RealityCredentials:
    uuid: str
    private_key: str
    public_key: str
    short_id: str
    sni: str = "web.wechat.com"
    ephemeral: bool = False


@dataclass
class LightsailConfig:
    aws_profile: Optional[str]
    blueprint_id: str
    xray_version: str
    bbr_mode: str


def log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def detect_singbox_path(explicit: Optional[str]) -> str:
    if explicit:
        if os.path.isfile(explicit) and os.access(explicit, os.X_OK):
            return explicit
        raise SystemExit(f"sing-box binary not found or not executable: {explicit}")
    for cand in [shutil.which("sing-box"), "/opt/homebrew/bin/sing-box", "/usr/local/bin/sing-box"]:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    raise SystemExit("sing-box binary not found in PATH or standard Homebrew locations (install sing-box or pass --singbox).")


def detect_physical_interface() -> Optional[str]:
    """Detects the primary non-TUN physical interface so benchmarks bypass active VPN/TUN tunnels."""
    system = platform.system()
    if system == "Darwin":
        try:
            out = subprocess.check_output(["netstat", "-rn", "-f", "inet"], text=True, timeout=5)
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[0] == "default":
                    netif = parts[3]
                    if not re.match(r"^(utun|tun|tap|ppp|lo|gif|stf)\d*$", netif):
                        return netif
        except Exception:
            pass
    elif system == "Linux":
        try:
            out = subprocess.check_output(["ip", "-4", "route", "show", "default"], text=True, timeout=5)
            for line in out.splitlines():
                m = re.search(r"\bdev\s+(\S+)", line)
                if m and not re.match(r"^(tun|tap|wg|utun|lo)\d*$", m.group(1)):
                    return m.group(1)
        except Exception:
            pass
    return None


def generate_reality_keypair(singbox_path: str) -> Tuple[str, str]:
    res = subprocess.run([singbox_path, "generate", "reality-keypair"], capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        raise SystemExit(f"Failed to generate Reality keypair via sing-box: {res.stderr}")
    priv = ""
    pub = ""
    for line in res.stdout.splitlines():
        if line.startswith("PrivateKey:"):
            priv = line.split(":", 1)[1].strip()
        elif line.startswith("PublicKey:"):
            pub = line.split(":", 1)[1].strip()
    if not priv or not pub:
        raise SystemExit(f"Unexpected output from 'sing-box generate reality-keypair': {res.stdout}")
    return priv, pub


def load_credentials_from_singbox(config_path: str, tag: Optional[str]) -> Tuple[str, str, str, str]:
    with open(config_path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    for ob in cfg.get("outbounds", []):
        if ob.get("type") != "vless":
            continue
        if tag and ob.get("tag") != tag:
            continue
        tls = ob.get("tls", {})
        reality = tls.get("reality", {})
        if ob.get("uuid") and reality.get("public_key") and reality.get("short_id"):
            return (
                ob["uuid"],
                reality["public_key"],
                reality["short_id"],
                tls.get("server_name") or "web.wechat.com",
            )
    raise SystemExit(
        f"No matching VLESS+Reality outbound found in {config_path}"
        + (f" with tag '{tag}'" if tag else "")
    )


def resolve_credentials(args: argparse.Namespace, singbox_path: str) -> RealityCredentials:
    sni = args.sni or os.environ.get("REALITY_SNI", "").strip() or "web.wechat.com"

    if args.singbox_config:
        cfg_uuid, cfg_pub, cfg_sid, cfg_sni = load_credentials_from_singbox(args.singbox_config, args.node_tag)
        priv = args.private_key or os.environ.get("REALITY_PRIVATE_KEY", "").strip()
        if not priv:
            raise SystemExit(
                "--singbox-config only contains the public key; Lightsail user-data also needs "
                "--private-key / REALITY_PRIVATE_KEY (or omit --singbox-config to auto-generate ephemeral keys)."
            )
        return RealityCredentials(
            uuid=args.uuid or cfg_uuid,
            private_key=priv,
            public_key=args.public_key or cfg_pub,
            short_id=args.short_id or cfg_sid,
            sni=args.sni or cfg_sni,
            ephemeral=False,
        )

    uuid = args.uuid or os.environ.get("VLESS_UUID", "").strip()
    priv = args.private_key or os.environ.get("REALITY_PRIVATE_KEY", "").strip()
    pub = args.public_key or os.environ.get("REALITY_PUBLIC_KEY", "").strip()
    sid = args.short_id or os.environ.get("REALITY_SHORT_ID", "").strip()

    if any([uuid, priv, pub, sid]):
        missing = [
            k for k, v in [
                ("VLESS_UUID/--uuid", uuid),
                ("REALITY_PRIVATE_KEY/--private-key", priv),
                ("REALITY_PUBLIC_KEY/--public-key", pub),
                ("REALITY_SHORT_ID/--short-id", sid),
            ]
            if not v
        ]
        if missing:
            raise SystemExit(
                "Partial Reality credentials supplied; missing: " + ", ".join(missing)
                + ". Provide all four or omit all to auto-generate ephemeral credentials."
            )
        return RealityCredentials(uuid=uuid, private_key=priv, public_key=pub, short_id=sid, sni=sni, ephemeral=False)

    gen_priv, gen_pub = generate_reality_keypair(singbox_path)
    return RealityCredentials(
        uuid=str(uuid_lib.uuid4()),
        private_key=gen_priv,
        public_key=gen_pub,
        short_id=secrets.token_hex(4),
        sni=sni,
        ephemeral=True,
    )


def run_aws(
    aws_profile: Optional[str],
    region: str,
    args: List[str],
    retries: int = 5,
    timeout: int = 60,
) -> subprocess.CompletedProcess:
    """Runs an AWS Lightsail CLI command with bounded timeouts and exponential backoff."""
    cmd = ["aws", "lightsail", *args, "--region", region, "--cli-connect-timeout", "8", "--cli-read-timeout", "20"]
    if aws_profile:
        cmd.extend(["--profile", aws_profile])

    last_res = None
    for attempt in range(1, retries + 1):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            last_res = res
            if res.returncode == 0:
                return res
            err = (res.stderr or "") + (res.stdout or "")
            if any(
                s in err
                for s in (
                    "DoesNotExist",
                    "NotFoundException",
                    "InvalidInputException",
                    "UnrecognizedClientException",
                )
            ):
                return res
            tail = err.strip().splitlines()[-1] if err.strip() else "unknown error"
            log(f"  [aws retry {attempt}/{retries}] rc={res.returncode}: {tail}")
        except subprocess.TimeoutExpired:
            log(f"  [aws retry {attempt}/{retries}] command timed out after {timeout}s")
        time.sleep(min(2 ** attempt, 10))
    if last_res is not None:
        return last_res
    raise RuntimeError(f"aws command failed after {retries} retries: {' '.join(cmd)}")


def discover_zones_live(aws_profile: Optional[str], region_codes: List[str]) -> List[Tuple[str, str, str]]:
    """Queries AWS Lightsail live for available AZs in the requested regions."""
    out: List[Tuple[str, str, str]] = []
    seen = set()
    for code in region_codes:
        reg = COUNTRY_REGIONS[code]
        res = run_aws(
            aws_profile,
            reg,
            ["get-regions", "--include-availability-zones", "--output", "json"],
            retries=3,
            timeout=30,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to query Lightsail AZs in {reg} ({code}): {res.stderr.strip()}")
        regions_data = json.loads(res.stdout or "{}").get("regions", [])
        me = next((r for r in regions_data if r.get("name") == reg), None)
        if not me:
            continue
        azs = sorted(
            z["zoneName"]
            for z in me.get("availabilityZones", [])
            if z.get("state") == "available"
        )
        for z in azs:
            if z not in seen:
                seen.add(z)
                out.append((code, reg, z))
    return out


def resolve_targets(args: argparse.Namespace, ls_cfg: LightsailConfig) -> List[Tuple[str, str, str]]:
    if args.zones:
        known = {z: (c, r, z) for c, r, z in DEFAULT_REGION_ZONES}
        targets: List[Tuple[str, str, str]] = []
        seen = set()
        for z in args.zones:
            if z in seen:
                continue
            seen.add(z)
            if z in known:
                targets.append(known[z])
            else:
                reg = z[:-1]
                code = next((k for k, v in COUNTRY_REGIONS.items() if v == reg), reg.upper())
                targets.append((code, reg, z))
        return targets

    regions = args.regions or DEFAULT_ASIA_REGIONS
    invalid = [r for r in regions if r not in COUNTRY_REGIONS]
    if invalid:
        raise SystemExit(f"Unsupported region code(s): {invalid}. Valid: {sorted(COUNTRY_REGIONS.keys())}")

    if args.discover_zones:
        log(f"Discovering live Lightsail AZs for regions: {', '.join(regions)}...")
        targets = discover_zones_live(ls_cfg.aws_profile, regions)
    else:
        wanted_regions = {COUNTRY_REGIONS[c]: c for c in regions}
        seen_z = set()
        targets = []
        for _, reg, z in DEFAULT_REGION_ZONES:
            if reg in wanted_regions and z not in seen_z:
                seen_z.add(z)
                targets.append((wanted_regions[reg], reg, z))

    if args.one_az_per_region:
        picked_regions = set()
        reduced = []
        for item in targets:
            if item[1] not in picked_regions:
                picked_regions.add(item[1])
                reduced.append(item)
        return reduced
    return targets


def resolve_nano_bundle(aws_profile: Optional[str], region: str, cache: Dict[str, str]) -> str:
    if region in cache:
        return cache[region]
    res = run_aws(aws_profile, region, ["get-bundles", "--output", "json"], retries=3, timeout=30)
    if res.returncode != 0:
        fallback = DEFAULT_NANO_BUNDLES.get(region)
        if fallback:
            cache[region] = fallback
            return fallback
        raise RuntimeError(f"Failed to query Lightsail bundles in {region}: {res.stderr.strip()}")

    bundles = json.loads(res.stdout or "{}").get("bundles", [])
    candidates = [
        b for b in bundles
        if b.get("isActive")
        and "LINUX_UNIX" in b.get("supportedPlatforms", [])
        and b.get("publicIpv4AddressCount", 0) >= 1
        and "nano" in b.get("bundleId", "")
    ]
    if not candidates:
        raise RuntimeError(f"No active IPv4 Linux nano bundle found in {region}")
    candidates.sort(key=lambda b: (b.get("price", 9999), b.get("bundleId", "")))
    bundle_id = candidates[0]["bundleId"]
    cache[region] = bundle_id
    return bundle_id


def instance_name_for_zone(zone: str) -> str:
    return f"bench-xray-{zone}"


def build_xray_config_dict(creds: RealityCredentials) -> Dict[str, Any]:
    """Mirrors less-vision-reality/ansible/templates/config.json.j2."""
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "tag": "reality-vision",
                "listen": "0.0.0.0",
                "port": 443,
                "protocol": "vless",
                "settings": {
                    "clients": [
                        {
                            "id": creds.uuid,
                            "flow": "xtls-rprx-vision",
                            "email": "vision@less",
                            "shortIds": [creds.short_id],
                        }
                    ],
                    "decryption": "none",
                    "fallbacks": [],
                },
                "streamSettings": {
                    "network": "tcp",
                    "security": "reality",
                    "realitySettings": {
                        "show": False,
                        "dest": f"{creds.sni}:443",
                        "xver": 0,
                        "serverNames": [creds.sni],
                        "privateKey": creds.private_key,
                        "publicKey": creds.public_key,
                        "maxClient": 64,
                        "shortIds": [creds.short_id],
                        "spiderX": "/",
                    },
                },
            }
        ],
        "outbounds": [
            {"protocol": "freedom", "tag": "direct"},
            {"protocol": "blackhole", "settings": {}, "tag": "blocked"},
        ],
    }


def build_user_data(creds: RealityCredentials, xray_version: str, ssh_pubkey: Optional[str]) -> str:
    xray_url = f"https://github.com/XTLS/Xray-core/releases/download/{xray_version}/Xray-linux-64.zip"
    cfg_json = json.dumps(build_xray_config_dict(creds), indent=2)
    ssh_block = ""
    if ssh_pubkey:
        escaped_key = ssh_pubkey.strip()
        ssh_block = f"""
mkdir -p /home/ubuntu/.ssh
chmod 700 /home/ubuntu/.ssh
grep -qxF {shlex.quote(escaped_key)} /home/ubuntu/.ssh/authorized_keys 2>/dev/null || echo {shlex.quote(escaped_key)} >> /home/ubuntu/.ssh/authorized_keys
chmod 600 /home/ubuntu/.ssh/authorized_keys
chown -R ubuntu:ubuntu /home/ubuntu/.ssh
"""
    return f"""#!/bin/sh
set -eu
{ssh_block}
mkdir -p /usr/local/etc/xray /tmp/xray-dl
python3 - <<'PY'
import time, urllib.request, zipfile

url = {xray_url!r}
dest = '/tmp/xray-dl/xray.zip'
last_err = None
for attempt in range(1, 6):
    try:
        req = urllib.request.Request(url, headers={{'User-Agent': 'lightsail-bench/1.0'}})
        with urllib.request.urlopen(req, timeout=45) as resp, open(dest, 'wb') as out:
            out.write(resp.read())
        last_err = None
        break
    except Exception as exc:
        last_err = exc
        print(f'xray download attempt {{attempt}} failed: {{exc}}', flush=True)
        time.sleep(3)
if last_err is not None:
    raise SystemExit(f'Failed to download xray: {{last_err}}')
with zipfile.ZipFile(dest) as zf:
    zf.extract('xray', '/usr/local/bin')
PY
chmod 0755 /usr/local/bin/xray
rm -rf /tmp/xray-dl

cat <<'EOF' > /usr/local/etc/xray/config.json
{cfg_json}
EOF
chmod 0644 /usr/local/etc/xray/config.json

cat <<'EOF' > /etc/systemd/system/xray.service
[Unit]
Description=Xray VLESS Reality Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/xray run -c /usr/local/etc/xray/config.json
Restart=on-failure
RestartSec=2s
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now xray
"""


def delete_lightsail_vm(aws_profile: Optional[str], region: str, zone: str) -> None:
    name = instance_name_for_zone(zone)
    res = run_aws(
        aws_profile,
        region,
        ["delete-instance", "--instance-name", name, "--force-delete-add-ons"],
        retries=4,
        timeout=60,
    )
    err = (res.stderr or "") + (res.stdout or "")
    if res.returncode != 0 and "DoesNotExist" not in err and "NotFoundException" not in err:
        log(f"  WARNING: failed to delete {name} in {region}: {err.strip()}")


def create_lightsail_vm(
    ls_cfg: LightsailConfig,
    region: str,
    zone: str,
    bundle_id: str,
    user_data: str,
) -> Tuple[Optional[str], Optional[str]]:
    name = instance_name_for_zone(zone)
    chk = run_aws(ls_cfg.aws_profile, region, ["get-instance", "--instance-name", name], retries=2, timeout=25)
    if chk.returncode == 0:
        log(f"  Found existing '{name}', deleting first...")
        delete_lightsail_vm(ls_cfg.aws_profile, region, zone)
        time.sleep(4)

    res = run_aws(
        ls_cfg.aws_profile,
        region,
        [
            "create-instances",
            "--instance-names", name,
            "--availability-zone", zone,
            "--blueprint-id", ls_cfg.blueprint_id,
            "--bundle-id", bundle_id,
            "--ip-address-type", "ipv4",
            "--user-data", user_data,
            "--tags", "key=purpose,value=benchmark",
        ],
        retries=3,
        timeout=60,
    )
    if res.returncode != 0:
        return None, (res.stderr or res.stdout or "").strip()

    ip = ""
    state = ""
    start = time.time()
    while time.time() - start < 120:
        desc = run_aws(
            ls_cfg.aws_profile,
            region,
            ["get-instance", "--instance-name", name, "--output", "json"],
            retries=2,
            timeout=25,
        )
        if desc.returncode == 0 and desc.stdout.strip():
            inst = json.loads(desc.stdout).get("instance", {})
            state = inst.get("state", {}).get("name", "")
            ip = inst.get("publicIpAddress", "") or ""
            if state == "running" and ip:
                break
        time.sleep(3)

    if not ip:
        return None, f"Instance timed out waiting for running/public IP (last state={state})"

    port_infos = json.dumps([
        {"fromPort": 22, "toPort": 22, "protocol": "tcp"},
        {"fromPort": 443, "toPort": 443, "protocol": "tcp"},
        {"fromPort": 443, "toPort": 443, "protocol": "udp"},
    ])
    p_res = run_aws(
        ls_cfg.aws_profile,
        region,
        ["put-instance-public-ports", "--instance-name", name, "--port-infos", port_infos],
        retries=4,
        timeout=30,
    )
    if p_res.returncode != 0:
        return None, f"Failed to open ports 22/443 on {name}: {(p_res.stderr or p_res.stdout).strip()}"

    return ip, None


def curl_iface_args(iface: Optional[str]) -> List[str]:
    return ["--interface", iface] if iface else []


def wait_for_xray_systemd(ip: str, priv_key_path: str, iface: Optional[str], timeout_sec: int = 120) -> Tuple[bool, str]:
    """Waits via SSH for cloud-init/xray.service to become active before probing :443 externally."""
    start = time.time()
    last_out = ""
    while time.time() - start < timeout_sec:
        res = run_ssh_command(
            ip,
            priv_key_path,
            iface,
            "systemctl is-active xray 2>/dev/null || true",
            retries=1,
            timeout=10,
        )
        out = (res.stdout or "").strip()
        if out == "active":
            return True, out
        last_out = out or (res.stderr or "").strip()
        time.sleep(3)
    return False, last_out


def wait_for_xray_ready(ip: str, sni: str, iface: Optional[str], timeout_sec: int = 120) -> bool:
    start = time.time()
    while time.time() - start < timeout_sec:
        res = subprocess.run(
            [
                "curl", *curl_iface_args(iface), "-s", "-o", "/dev/null",
                "-w", "%{http_code}",
                "--resolve", f"{sni}:443:{ip}",
                "--connect-timeout", "3", "--max-time", "5",
                f"https://{sni}/",
            ],
            capture_output=True, text=True,
        )
        code = res.stdout.strip()
        if res.returncode == 0 and code not in ("", "000"):
            return True
        time.sleep(2.5)
    return False


class EphemeralSshKey:
    """Generates a throwaway Ed25519 SSH keypair in a temporary directory."""

    def __init__(self) -> None:
        self.temp_dir: Optional[str] = None
        self.priv_path: Optional[str] = None
        self.pub_key: Optional[str] = None

    def generate(self) -> Tuple[str, str]:
        self.temp_dir = tempfile.mkdtemp(prefix="ls_bench_ssh_")
        self.priv_path = os.path.join(self.temp_dir, "id_ed25519")
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", self.priv_path, "-q"],
            check=True,
            timeout=10,
        )
        with open(self.priv_path + ".pub", "r", encoding="utf-8") as fh:
            self.pub_key = fh.read().strip()
        return self.priv_path, self.pub_key

    def cleanup(self) -> None:
        if self.temp_dir and os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None


def run_ssh_command(
    ip: str,
    priv_key_path: str,
    iface: Optional[str],
    remote_cmd: str,
    retries: int = 8,
    timeout: int = 20,
) -> subprocess.CompletedProcess:
    cmd = [
        "ssh",
        "-i", priv_key_path,
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR",
        "-o", "ConnectTimeout=6",
    ]
    if iface and platform.system() == "Darwin":
        cmd.extend(["-B", iface])
    cmd.extend([f"ubuntu@{ip}", remote_cmd])

    last_res = None
    for attempt in range(1, retries + 1):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            last_res = res
            if res.returncode == 0:
                return res
            if retries > 1:
                log(f"  [ssh retry {attempt}/{retries}] rc={res.returncode}: {(res.stderr or '').strip()}")
        except subprocess.TimeoutExpired:
            if retries > 1:
                log(f"  [ssh retry {attempt}/{retries}] timed out after {timeout}s")
        if attempt < retries:
            time.sleep(min(2 * attempt, 6))
    if last_res is not None:
        return last_res
    raise RuntimeError(f"SSH command failed on {ip}")


def inspect_vm_tcp_stack(ip: str, priv_key_path: str, iface: Optional[str]) -> Dict[str, Any]:
    script = (
        "python3 - <<'PY'\n"
        "import json, subprocess\n"
        "def read_sys(p):\n"
        "    return open(p).read().strip()\n"
        "lsmod = subprocess.run(['lsmod'], capture_output=True, text=True).stdout\n"
        "has_bbr_mod = any(line.startswith('tcp_bbr ') or line.startswith('tcp_bbr\\t') for line in lsmod.splitlines())\n"
        "print(json.dumps({\n"
        "    'cc': read_sys('/proc/sys/net/ipv4/tcp_congestion_control'),\n"
        "    'qdisc': read_sys('/proc/sys/net/core/default_qdisc'),\n"
        "    'avail_cc': read_sys('/proc/sys/net/ipv4/tcp_available_congestion_control'),\n"
        "    'tcp_bbr_loaded': has_bbr_mod,\n"
        "}))\n"
        "PY"
    )
    res = run_ssh_command(ip, priv_key_path, iface, script, retries=8, timeout=20)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to inspect VM TCP sysctl state: {res.stderr.strip()}")
    return json.loads(res.stdout.strip().splitlines()[-1])


def enable_and_validate_bbr(ip: str, priv_key_path: str, iface: Optional[str]) -> Tuple[bool, Dict[str, Any], Optional[str]]:
    toggle_cmd = (
        "sudo modprobe tcp_bbr && "
        "sudo sysctl -w net.core.default_qdisc=fq >/dev/null && "
        "sudo sysctl -w net.ipv4.tcp_congestion_control=bbr >/dev/null && "
        "sudo systemctl restart xray"
    )
    res = run_ssh_command(ip, priv_key_path, iface, toggle_cmd, retries=4, timeout=25)
    if res.returncode != 0:
        return False, {}, f"Failed to enable BBR via SSH: {(res.stderr or res.stdout).strip()}"

    state = inspect_vm_tcp_stack(ip, priv_key_path, iface)
    ok = (
        state.get("cc") == "bbr"
        and state.get("qdisc") == "fq"
        and bool(state.get("tcp_bbr_loaded"))
    )
    if not ok:
        return False, state, f"BBR validation failed: {state}"
    return True, state, None


class IsolatedSingbox:
    """Temporary sing-box client bound directly to physical interface (bypassing TUN)."""

    def __init__(self, singbox_path: str, server_ip: str, creds: RealityCredentials, iface: Optional[str], listen_port: int):
        self.singbox_path = singbox_path
        self.server_ip = server_ip
        self.creds = creds
        self.iface = iface
        self.listen_port = listen_port
        self.temp_dir: Optional[str] = None
        self.proc: Optional[subprocess.Popen] = None

    def _config(self) -> Dict[str, Any]:
        outbound: Dict[str, Any] = {
            "type": "vless",
            "tag": "bench-vless",
            "server": self.server_ip,
            "server_port": 443,
            "uuid": self.creds.uuid,
            "flow": "xtls-rprx-vision",
            "packet_encoding": "xudp",
            "tls": {
                "enabled": True,
                "server_name": self.creds.sni,
                "utls": {"enabled": True, "fingerprint": "chrome"},
                "reality": {
                    "enabled": True,
                    "public_key": self.creds.public_key,
                    "short_id": self.creds.short_id,
                },
            },
        }
        if self.iface:
            outbound["bind_interface"] = self.iface

        return {
            "log": {"level": "error"},
            "inbounds": [
                {
                    "type": "mixed",
                    "tag": "mixed-bench",
                    "listen": "127.0.0.1",
                    "listen_port": self.listen_port,
                }
            ],
            "outbounds": [outbound],
            "route": {"final": "bench-vless"},
        }

    def start(self) -> None:
        try:
            out = subprocess.check_output(["lsof", "-ti", f":{self.listen_port}"], text=True).strip()
            for pid in out.split():
                if pid:
                    os.kill(int(pid), signal.SIGKILL)
        except Exception:
            pass

        self.temp_dir = tempfile.mkdtemp(prefix="ls_bench_sb_")
        cfg_path = os.path.join(self.temp_dir, "singbox.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(self._config(), fh, indent=2)

        self.proc = subprocess.Popen(
            [self.singbox_path, "run", "-c", cfg_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            preexec_fn=os.setsid,
        )

        start = time.time()
        while time.time() - start < 6:
            if self.proc.poll() is not None:
                _, err = self.proc.communicate()
                raise RuntimeError(f"sing-box exited early: {err.decode(errors='replace')}")
            try:
                with socket.create_connection(("127.0.0.1", self.listen_port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.15)
        raise RuntimeError(f"sing-box failed to listen on 127.0.0.1:{self.listen_port}")

    def stop(self) -> None:
        if self.proc:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                except Exception:
                    pass
            self.proc = None
        if self.temp_dir and os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None


def percentile(vals: List[float], pct: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    idx = (len(s) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    frac = idx - lo
    return s[lo] * (1.0 - frac) + s[hi] * frac


def probe_direct_vm(ip: str, sni: str, iface: Optional[str], samples: int = 12) -> Dict[str, Any]:
    fmt = '{"code":%{http_code},"tcp":%{time_connect},"tls":%{time_appconnect},"tot":%{time_total}}'
    tcp_ms: List[float] = []
    tls_ms: List[float] = []
    ok = 0
    for _ in range(samples):
        r = subprocess.run(
            [
                "curl", *curl_iface_args(iface), "-s", "-o", "/dev/null",
                "-w", fmt,
                "--resolve", f"{sni}:443:{ip}",
                "--connect-timeout", "3", "--max-time", "5",
                f"https://{sni}/",
            ],
            capture_output=True, text=True,
        )
        if r.returncode == 0:
            try:
                d = json.loads(r.stdout.strip())
                if d.get("code", 0) > 0:
                    ok += 1
                    tcp_ms.append(d["tcp"] * 1000.0)
                    tls_ms.append(d["tls"] * 1000.0)
            except Exception:
                pass
        time.sleep(0.08)

    return {
        "samples": samples,
        "success_count": ok,
        "success_pct": (ok / samples) * 100.0,
        "tcp_p50_ms": statistics.median(tcp_ms) if tcp_ms else None,
        "tcp_p95_ms": percentile(tcp_ms, 95),
        "tcp_jitter_ms": statistics.stdev(tcp_ms) if len(tcp_ms) > 1 else 0.0,
        "reality_tls_p50_ms": statistics.median(tls_ms) if tls_ms else None,
    }


def fetch_egress_geo(port: int, fallback_ip: str) -> Dict[str, Any]:
    for _ in range(2):
        r = subprocess.run(
            ["curl", "-x", f"socks5h://127.0.0.1:{port}", "-s", "--connect-timeout", "5", "--max-time", "8", "https://ipinfo.io/json"],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and r.stdout.strip():
            try:
                return json.loads(r.stdout)
            except Exception:
                pass
        time.sleep(0.4)
    return {"ip": fallback_ip, "city": "unknown", "region": "unknown", "country": "unknown", "org": "unknown"}


def probe_cold_endpoints(port: int, samples: int = 8) -> Dict[str, Any]:
    fmt = '{"code":%{http_code},"tls":%{time_appconnect},"ttfb":%{time_starttransfer},"tot":%{time_total},"redir":"%{redirect_url}"}'
    stats: Dict[str, Dict[str, Any]] = {}

    for ep in LATENCY_ENDPOINTS:
        tls_list: List[float] = []
        ttfb_list: List[float] = []
        tot_list: List[float] = []
        codes: List[int] = []
        redirs: List[str] = []
        ok = 0
        attempted = 0

        for idx in range(samples):
            attempted += 1
            cmd = [
                "curl", "-x", f"socks5h://127.0.0.1:{port}",
                "-s", "-o", "/dev/null", "-w", fmt,
                "--connect-timeout", "4", "--max-time", "6",
            ]
            if ep.get("head"):
                cmd.append("-I")
            cmd.append(ep["url"])
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0:
                try:
                    d = json.loads(r.stdout.strip())
                    code = int(d.get("code", 0))
                    codes.append(code)
                    if d.get("redir"):
                        redirs.append(d["redir"])
                    if code in ep["ok_codes"]:
                        ok += 1
                        tls_list.append(d["tls"] * 1000.0)
                        ttfb_list.append(d["ttfb"] * 1000.0)
                        tot_list.append(d["tot"] * 1000.0)
                except Exception:
                    pass
            if idx == 3 and ok == 0:
                break
            time.sleep(0.05)

        geo_blocked = False
        if ep["key"] == "gemini_app":
            if any("unavailable" in u.lower() or "support.google.com/gemini" in u.lower() for u in redirs):
                geo_blocked = True
            elif codes and all(c in (403, 451) for c in codes):
                geo_blocked = True

        stats[ep["key"]] = {
            "name": ep["name"],
            "category": ep["category"],
            "samples": attempted,
            "success_count": ok,
            "success_pct": (ok / samples) * 100.0,
            "tls_p50_ms": statistics.median(tls_list) if tls_list else None,
            "ttfb_p50_ms": statistics.median(ttfb_list) if ttfb_list else None,
            "ttfb_p95_ms": percentile(ttfb_list, 95),
            "total_p50_ms": statistics.median(tot_list) if tot_list else None,
            "jitter_ms": statistics.stdev(ttfb_list) if len(ttfb_list) > 1 else (0.0 if len(ttfb_list) == 1 else None),
            "sample_codes": sorted(set(codes)),
            "sample_redirects": sorted(set(redirs))[:3],
            "geo_blocked": geo_blocked,
        }
    return stats


def probe_warm_keepalive(port: int, url: str, requests_count: int = 10) -> Dict[str, Any]:
    fmt = "%{http_code} %{time_starttransfer}\\n"
    cmd = [
        "curl", "-x", f"socks5h://127.0.0.1:{port}",
        "-s", "-o", "/dev/null", "-w", fmt,
        "--connect-timeout", "5", "--max-time", "20",
    ]
    for _ in range(requests_count):
        cmd.append(url)

    r = subprocess.run(cmd, capture_output=True, text=True)
    ttfbs: List[float] = []
    for idx, line in enumerate(r.stdout.strip().splitlines()):
        parts = line.split()
        if len(parts) == 2:
            try:
                code = int(parts[0])
                t_ms = float(parts[1]) * 1000.0
                if idx > 0 and code > 0:
                    ttfbs.append(t_ms)
            except ValueError:
                pass
    return {
        "warm_samples": len(ttfbs),
        "warm_ttfb_p50_ms": statistics.median(ttfbs) if ttfbs else None,
        "warm_ttfb_p95_ms": percentile(ttfbs, 95),
        "warm_jitter_ms": statistics.stdev(ttfbs) if len(ttfbs) > 1 else (0.0 if len(ttfbs) == 1 else None),
    }


def check_gemini_page_access(port: int) -> Dict[str, Any]:
    blocked_markers = [
        "gemini isn't currently supported in your country",
        "not available in your country",
        "supported countries",
        "support.google.com/gemini/answer/13575153",
    ]
    for _ in range(2):
        r = subprocess.run(
            [
                "curl", "-x", f"socks5h://127.0.0.1:{port}",
                "-sL", "--max-redirs", "3",
                "--connect-timeout", "5", "--max-time", "15",
                "-D", "-",
                "https://gemini.google.com/app",
            ],
            capture_output=True, text=True,
        )
        out = r.stdout or ""
        lower = out.lower()
        blocked = any(m in lower for m in blocked_markers)
        codes = []
        for line in out.splitlines():
            if line.startswith("HTTP/"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    codes.append(int(parts[1]))
        if codes or blocked:
            return {
                "accessible": (not blocked and any(c == 200 for c in codes)),
                "geo_blocked_detected": blocked,
                "http_codes": codes,
            }
        time.sleep(0.5)
    return {"accessible": False, "geo_blocked_detected": False, "http_codes": []}


def measure_download(port: int, url: str, extra_args: Optional[List[str]] = None, max_time: int = 15) -> Optional[Dict[str, Any]]:
    fmt = '{"code":%{http_code},"time":%{time_total},"speed":%{speed_download},"bytes":%{size_download}}'
    cmd = [
        "curl", "-x", f"socks5h://127.0.0.1:{port}",
        "-s", "-o", "/dev/null", "-w", fmt,
        "--connect-timeout", "5", "--max-time", str(max_time),
    ]
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=max_time + 5)
        if r.stdout.strip():
            d = json.loads(r.stdout.strip())
            if d.get("code") in (200, 206) and d.get("bytes", 0) > 0 and d.get("time", 0) > 0:
                bps = d["speed"]
                return {
                    "mbps": round((bps * 8.0) / 1_000_000.0, 2),
                    "duration_sec": round(d["time"], 2),
                    "bytes": d["bytes"],
                    "partial": (r.returncode != 0),
                }
    except Exception:
        pass
    return None


def measure_parallel_download(port: int, streams: int = 4, mb_per_stream: int = 10) -> Optional[Dict[str, Any]]:
    byte_len = mb_per_stream * 1024 * 1024
    url = f"https://speed.cloudflare.com/__down?bytes={byte_len}"
    start = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=streams) as ex:
        futs = [ex.submit(measure_download, port, url, None, 18) for _ in range(streams)]
        results = [f.result() for f in futs]
    wall = time.time() - start
    ok_res = [x for x in results if x is not None]
    if not ok_res or wall <= 0:
        return None
    total_bytes = sum(x["bytes"] for x in ok_res)
    return {
        "streams_ok": len(ok_res),
        "streams_total": streams,
        "mbps": round((total_bytes * 8.0) / (wall * 1_000_000.0), 2),
        "duration_sec": round(wall, 2),
        "bytes": total_bytes,
        "partial": any(x.get("partial") for x in ok_res) or len(ok_res) < streams,
    }


def measure_upload(port: int, size_mb: int = 10) -> Optional[Dict[str, Any]]:
    byte_len = size_mb * 1024 * 1024
    fmt = '{"code":%{http_code},"time":%{time_total},"speed":%{speed_upload},"bytes":%{size_upload}}'
    with tempfile.NamedTemporaryFile(delete=False) as tf:
        tf.write(b"\x00" * byte_len)
        payload_path = tf.name
    try:
        cmd = [
            "curl", "-x", f"socks5h://127.0.0.1:{port}",
            "-s", "-o", "/dev/null", "-w", fmt,
            "--connect-timeout", "5", "--max-time", "15",
            "--data-binary", f"@{payload_path}",
            "https://speed.cloudflare.com/__up",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.stdout.strip():
            d = json.loads(r.stdout.strip())
            if d.get("code") in (200, 204) and d.get("bytes", 0) > 0:
                bps = d["speed"]
                return {
                    "mbps": round((bps * 8.0) / 1_000_000.0, 2),
                    "duration_sec": round(d["time"], 2),
                    "bytes": d["bytes"],
                    "partial": (r.returncode != 0),
                }
    except Exception:
        pass
    finally:
        try:
            os.remove(payload_path)
        except Exception:
            pass
    return None


def run_probe_suite(
    ip: str,
    creds: RealityCredentials,
    iface: Optional[str],
    singbox_path: str,
    port: int,
    cold_samples: int,
    direct_samples: int,
    label: str,
) -> Dict[str, Any]:
    log(f"  [{label}] [1/5] Direct Client -> VM probe (iface={iface or 'default'})...")
    direct = probe_direct_vm(ip, creds.sni, iface, samples=direct_samples)
    if direct["tcp_p50_ms"] is not None:
        log(
            f"    Direct TCP p50={direct['tcp_p50_ms']:.1f}ms, "
            f"Reality TLS p50={direct['reality_tls_p50_ms']:.1f}ms, "
            f"ok={direct['success_pct']:.0f}%"
        )
    else:
        log(f"    Direct probe failed (ok={direct['success_pct']:.0f}%)")

    sb = IsolatedSingbox(singbox_path, ip, creds, iface, port)
    sb.start()
    try:
        log(f"  [{label}] [2/5] Egress Geo & Gemini regional access check...")
        geo = fetch_egress_geo(port, ip)
        gemini_access = check_gemini_page_access(port)
        log(
            f"    Egress={geo.get('ip')} ({geo.get('city')}, {geo.get('country')}) | "
            f"Gemini accessible={gemini_access['accessible']} (geo_blocked={gemini_access['geo_blocked_detected']})"
        )

        log(f"  [{label}] [3/5] Cold handshake & TTFB ({cold_samples} samples/endpoint)...")
        cold = probe_cold_endpoints(port, samples=cold_samples)
        for k in ("youtube", "gemini_app", "gemini_api", "antigravity_api"):
            c = cold[k]
            ttfb_s = f"{c['ttfb_p50_ms']:.0f}ms" if c["ttfb_p50_ms"] is not None else "N/A"
            log(f"    {c['name']:15s}: ok={c['success_pct']:3.0f}% | p50 TTFB={ttfb_s}")

        log(f"  [{label}] [4/5] Warm keep-alive session responsiveness...")
        warm_yt = probe_warm_keepalive(port, "https://www.youtube.com/generate_204", requests_count=10)
        warm_ai = probe_warm_keepalive(port, "https://generativelanguage.googleapis.com/", requests_count=10)
        log(f"    Warm TTFB p50: YouTube={warm_yt['warm_ttfb_p50_ms']}ms | GeminiAPI={warm_ai['warm_ttfb_p50_ms']}ms")

        log(f"  [{label}] [5/5] Bandwidth tests (25MB 1x CF, 40MB 4x CF, 15MB Google CDN, 10MB Upload)...")
        dl_25 = measure_download(port, "https://speed.cloudflare.com/__down?bytes=26214400", max_time=15)
        dl_4x = measure_parallel_download(port, streams=4, mb_per_stream=10)
        dl_goog = measure_download(port, GOOGLE_CDN_TEST_URL, extra_args=["-r", "0-15728639"], max_time=15)
        ul_10 = measure_upload(port, size_mb=10)

        def _fmt_sp(x: Optional[Dict[str, Any]]) -> str:
            if not x:
                return "ERR"
            return f"{x['mbps']:.1f}Mbps" + ("(p)" if x.get("partial") else "")

        log(
            f"    CF 1x={_fmt_sp(dl_25)} | CF 4x={_fmt_sp(dl_4x)} | "
            f"GoogleCDN={_fmt_sp(dl_goog)} | Upload={_fmt_sp(ul_10)}"
        )
    finally:
        sb.stop()

    return {
        "egress_geo": geo,
        "gemini_access": gemini_access,
        "direct": direct,
        "cold": cold,
        "warm": {"youtube": warm_yt, "gemini_api": warm_ai},
        "throughput": {
            "cf_single_25mb": dl_25,
            "cf_4stream_40mb": dl_4x,
            "google_cdn_15mb": dl_goog,
            "cf_upload_10mb": ul_10,
        },
    }


def benchmark_single_zone(
    ls_cfg: LightsailConfig,
    creds: RealityCredentials,
    code: str,
    region: str,
    zone: str,
    bundle_id: str,
    iface: Optional[str],
    singbox_path: str,
    port: int,
    cold_samples: int,
    direct_samples: int,
    ssh_priv_path: Optional[str],
    ssh_pub_key: Optional[str],
) -> List[Dict[str, Any]]:
    log(f"=== AZ {zone} ({code} / {region} / {bundle_id} / mode={ls_cfg.bbr_mode}) ===")
    t0 = time.time()
    user_data = build_user_data(creds, ls_cfg.xray_version, ssh_pub_key)
    ip, create_err = create_lightsail_vm(ls_cfg, region, zone, bundle_id, user_data)

    wanted_variants = ["baseline", "bbr"] if ls_cfg.bbr_mode == "compare" else [ls_cfg.bbr_mode]

    def fail_records(status: str, err_msg: str) -> List[Dict[str, Any]]:
        return [
            {
                "id": f"{zone}:{v}",
                "country_code": code,
                "region": region,
                "zone": zone,
                "bundle_id": bundle_id,
                "variant": v,
                "bbr_enabled": (v == "bbr"),
                "vm_ip": ip,
                "status": status,
                "error": err_msg,
            }
            for v in wanted_variants
        ]

    if not ip:
        log(f"  FAILED to provision Lightsail VM in {zone}: {create_err}")
        return fail_records("provision_failed", create_err or "unknown")

    log(f"  VM created with ephemeral IP {ip}. Waiting for Xray service & :443...")
    records: List[Dict[str, Any]] = []
    try:
        if ssh_priv_path:
            svc_ok, svc_info = wait_for_xray_systemd(ip, ssh_priv_path, iface, timeout_sec=120)
            if not svc_ok:
                log(f"  TIMEOUT waiting for xray.service on {ip} (last={svc_info})")
                diag_tail = ""
                try:
                    d_res = run_ssh_command(
                        ip,
                        ssh_priv_path,
                        iface,
                        "sudo tail -n 35 /var/log/cloud-init-output.log 2>&1; "
                        "echo '--- XRAY STATUS ---'; "
                        "sudo systemctl status xray --no-pager 2>&1 || true; "
                        "sudo journalctl -u xray -n 20 --no-pager 2>&1 || true",
                        retries=2,
                        timeout=15,
                    )
                    diag_tail = (d_res.stdout or "") + (d_res.stderr or "")
                    for line in diag_tail.splitlines():
                        log(f"    [diag] {line}")
                except Exception as exc:
                    log(f"    [diag] SSH diagnostics failed: {exc}")
                return fail_records("xray_timeout", f"xray.service not active within 120s. {diag_tail[-400:].strip()}")

        if not wait_for_xray_ready(ip, creds.sni, iface, timeout_sec=60):
            log(f"  TIMEOUT waiting for Xray on {ip}:443")
            return fail_records("xray_timeout", "Xray :443 did not respond within 60s after service became active")

        # Phase 1: Baseline (cubic) if requested
        if ls_cfg.bbr_mode in ("baseline", "compare"):
            t_p1 = time.time()
            tcp_state: Dict[str, Any] = {}
            if ssh_priv_path:
                try:
                    tcp_state = inspect_vm_tcp_stack(ip, ssh_priv_path, iface)
                    log(
                        f"  [baseline] SSH sysctl verified: cc={tcp_state.get('cc')}, "
                        f"qdisc={tcp_state.get('qdisc')}, tcp_bbr_loaded={tcp_state.get('tcp_bbr_loaded')}"
                    )
                    if tcp_state.get("cc") != "cubic":
                        raise RuntimeError(f"Expected baseline cc='cubic', got {tcp_state}")
                except Exception as exc:
                    log(f"  [baseline] SSH sysctl validation failed: {exc}")
                    records.append({
                        "id": f"{zone}:baseline",
                        "country_code": code,
                        "region": region,
                        "zone": zone,
                        "bundle_id": bundle_id,
                        "variant": "baseline",
                        "bbr_enabled": False,
                        "bbr_validated": False,
                        "sysctl": tcp_state,
                        "vm_ip": ip,
                        "status": "baseline_validation_failed",
                        "error": str(exc),
                    })
                    if ls_cfg.bbr_mode == "baseline":
                        return records
                    tcp_state = {}

            if not any(r.get("variant") == "baseline" for r in records):
                metrics = run_probe_suite(
                    ip=ip,
                    creds=creds,
                    iface=iface,
                    singbox_path=singbox_path,
                    port=port,
                    cold_samples=cold_samples,
                    direct_samples=direct_samples,
                    label="baseline:cubic",
                )
                records.append({
                    "id": f"{zone}:baseline",
                    "country_code": code,
                    "region": region,
                    "zone": zone,
                    "bundle_id": bundle_id,
                    "variant": "baseline",
                    "bbr_enabled": False,
                    "bbr_validated": bool(tcp_state),
                    "sysctl": tcp_state,
                    "vm_ip": ip,
                    "status": "ok",
                    "elapsed_sec": round(time.time() - t_p1, 1),
                    **metrics,
                })

        # Phase 2: BBR (fq + tcp_bbr) on the exact same VM if requested
        if ls_cfg.bbr_mode in ("bbr", "compare"):
            t_p2 = time.time()
            if not ssh_priv_path:
                raise RuntimeError("SSH key is required for BBR enablement & validation")
            log("  [bbr] Enabling tcp_bbr + fq via SSH, restarting xray, and validating...")
            bbr_ok, bbr_state, bbr_err = enable_and_validate_bbr(ip, ssh_priv_path, iface)
            if not bbr_ok:
                log(f"  [bbr] VALIDATION FAILED: {bbr_err}")
                records.append({
                    "id": f"{zone}:bbr",
                    "country_code": code,
                    "region": region,
                    "zone": zone,
                    "bundle_id": bundle_id,
                    "variant": "bbr",
                    "bbr_enabled": False,
                    "bbr_validated": False,
                    "sysctl": bbr_state,
                    "vm_ip": ip,
                    "status": "bbr_validation_failed",
                    "error": bbr_err,
                })
                return records

            log(
                f"  [bbr] Validated on VM: cc={bbr_state.get('cc')}, "
                f"qdisc={bbr_state.get('qdisc')}, tcp_bbr_loaded={bbr_state.get('tcp_bbr_loaded')}"
            )
            if not wait_for_xray_ready(ip, creds.sni, iface, timeout_sec=30):
                log(f"  [bbr] TIMEOUT waiting for Xray restart on {ip}:443")
                records.append({
                    "id": f"{zone}:bbr",
                    "country_code": code,
                    "region": region,
                    "zone": zone,
                    "bundle_id": bundle_id,
                    "variant": "bbr",
                    "bbr_enabled": True,
                    "bbr_validated": True,
                    "sysctl": bbr_state,
                    "vm_ip": ip,
                    "status": "xray_timeout",
                    "error": "Xray did not come back after systemctl restart",
                })
                return records

            metrics = run_probe_suite(
                ip=ip,
                creds=creds,
                iface=iface,
                singbox_path=singbox_path,
                port=port,
                cold_samples=cold_samples,
                direct_samples=direct_samples,
                label="bbr:fq+bbr",
            )
            records.append({
                "id": f"{zone}:bbr",
                "country_code": code,
                "region": region,
                "zone": zone,
                "bundle_id": bundle_id,
                "variant": "bbr",
                "bbr_enabled": True,
                "bbr_validated": True,
                "sysctl": bbr_state,
                "vm_ip": ip,
                "status": "ok",
                "elapsed_sec": round(time.time() - t_p2, 1),
                **metrics,
            })

        log(f"  Completed {zone} in {time.time() - t0:.1f}s. Deleting VM...")
        return records
    finally:
        delete_lightsail_vm(ls_cfg.aws_profile, region, zone)


def compute_scores(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ok_rows = [r for r in results if r.get("status") == "ok"]
    if not ok_rows:
        return results

    def safe_vals(getter):
        return [v for v in (getter(r) for r in ok_rows) if v is not None]

    def avg_key_ttfb(r: Dict[str, Any]) -> Optional[float]:
        keys = ["youtube", "gemini_app", "gemini_api", "antigravity_api"]
        vals = [r["cold"][k]["ttfb_p50_ms"] for k in keys if k in r["cold"] and r["cold"][k]["ttfb_p50_ms"] is not None]
        return statistics.mean(vals) if vals else None

    def overall_success(r: Dict[str, Any]) -> float:
        vals = [r["direct"]["success_pct"]] + [r["cold"][k]["success_pct"] for k in r["cold"]]
        return statistics.mean(vals)

    def avg_warm_ttfb(r: Dict[str, Any]) -> Optional[float]:
        vals = [
            r["warm"]["youtube"]["warm_ttfb_p50_ms"],
            r["warm"]["gemini_api"]["warm_ttfb_p50_ms"],
        ]
        vals = [v for v in vals if v is not None]
        return statistics.mean(vals) if vals else None

    def max_bw(r: Dict[str, Any]) -> float:
        tp = r["throughput"]
        return statistics.mean([
            tp["cf_single_25mb"]["mbps"] if tp.get("cf_single_25mb") else 0.0,
            tp["cf_4stream_40mb"]["mbps"] if tp.get("cf_4stream_40mb") else 0.0,
            tp["google_cdn_15mb"]["mbps"] if tp.get("google_cdn_15mb") else 0.0,
        ])

    cold_vals = safe_vals(avg_key_ttfb)
    warm_vals = safe_vals(avg_warm_ttfb)
    bw_vals = [max_bw(r) for r in ok_rows]

    c_min, c_max = (min(cold_vals), max(cold_vals)) if cold_vals else (100.0, 1000.0)
    w_min, w_max = (min(warm_vals), max(warm_vals)) if warm_vals else (50.0, 500.0)
    b_min, b_max = (min(bw_vals), max(bw_vals)) if bw_vals else (1.0, 100.0)

    def norm_low_good(val: Optional[float], lo: float, hi: float) -> float:
        if val is None:
            return 0.0
        if hi <= lo:
            return 100.0
        return max(0.0, min(100.0, 100.0 * (hi - val) / (hi - lo)))

    def norm_high_good(val: float, lo: float, hi: float) -> float:
        if hi <= lo:
            return 100.0
        return max(0.0, min(100.0, 100.0 * (val - lo) / (hi - lo)))

    for r in ok_rows:
        rel_score = overall_success(r)
        cold_s = norm_low_good(avg_key_ttfb(r), c_min, c_max)
        warm_s = norm_low_good(avg_warm_ttfb(r), w_min, w_max)
        resp_score = 0.6 * cold_s + 0.4 * warm_s
        bw_score = norm_high_good(max_bw(r), b_min, b_max)

        total_score = 0.45 * rel_score + 0.35 * resp_score + 0.20 * bw_score
        gemini_geo_blocked = r["gemini_access"]["geo_blocked_detected"] or r["cold"]["gemini_app"]["geo_blocked"]
        gemini_ok = r["gemini_access"]["accessible"] and not gemini_geo_blocked
        ai_compatible_score = total_score if not gemini_geo_blocked else total_score * 0.5

        r["scores"] = {
            "reliability": round(rel_score, 1),
            "responsiveness": round(resp_score, 1),
            "bandwidth": round(bw_score, 1),
            "default_usage_raw": round(total_score, 1),
            "default_usage_ai_adjusted": round(ai_compatible_score, 1),
            "gemini_ok": gemini_ok,
            "gemini_geo_blocked": gemini_geo_blocked,
            "avg_cold_ttfb_ms": round(avg_key_ttfb(r), 1) if avg_key_ttfb(r) is not None else None,
            "avg_warm_ttfb_ms": round(avg_warm_ttfb(r), 1) if avg_warm_ttfb(r) is not None else None,
            "overall_success_pct": round(rel_score, 1),
        }
    return results


def render_markdown_report(results: List[Dict[str, Any]], iface: Optional[str], ls_cfg: LightsailConfig) -> str:
    compute_scores(results)
    lines: List[str] = []
    lines.append(f"# AWS Lightsail Asia Benchmark Report (`{ls_cfg.bbr_mode}`, TUN-Bypassed)")
    lines.append(
        f"*Generated: {time.strftime('%Y-%m-%d %H:%M:%S')} | "
        f"Interface: `{iface or 'default'}` | OS: `{ls_cfg.blueprint_id}` | "
        f"Xray: `{ls_cfg.xray_version}` | BBR Mode: `{ls_cfg.bbr_mode}`*\n"
    )

    ok_rows = [r for r in results if r.get("status") == "ok"]
    ranked = sorted(ok_rows, key=lambda r: r["scores"]["default_usage_ai_adjusted"], reverse=True)

    def fmt_ms(v: Optional[float]) -> str:
        return f"{v:.0f}ms" if v is not None else "N/A"

    def cc_label(r: Dict[str, Any]) -> str:
        cc = (r.get("sysctl") or {}).get("cc")
        if cc:
            return cc
        return "bbr" if r.get("bbr_enabled") else "cubic"

    if ranked:
        top = ranked[0]
        lines.append("## 1. Executive Summary & Usage-Based Winners\n")
        lines.append(
            f"- **Best Overall (Default Usage: Web/AI/Antigravity + Reliability):** "
            f"**`{top['zone']}` (`{cc_label(top)}`)** ({top['country_code']} / `{top['region']}` / `{top['bundle_id']}`) — "
            f"Score **{top['scores']['default_usage_ai_adjusted']}**, "
            f"Success **{top['scores']['overall_success_pct']}%**, "
            f"Cold TTFB **{top['scores']['avg_cold_ttfb_ms']}ms**, "
            f"Warm TTFB **{top['scores']['avg_warm_ttfb_ms']}ms**"
        )
        ai_ok = [r for r in ok_rows if r["scores"]["gemini_ok"]]
        if ai_ok:
            best_ai = min(ai_ok, key=lambda r: r["scores"]["avg_cold_ttfb_ms"] or 99999)
            lines.append(
                f"- **Best for Gemini App & Antigravity (Lowest AI TTFB + Accessible):** "
                f"**`{best_ai['zone']}` (`{cc_label(best_ai)}`)** (Cold TTFB **{best_ai['scores']['avg_cold_ttfb_ms']}ms**, "
                f"Warm **{best_ai['scores']['avg_warm_ttfb_ms']}ms**, Success **{best_ai['scores']['overall_success_pct']}%**)"
            )
        best_rel = max(ok_rows, key=lambda r: (r["scores"]["overall_success_pct"], -(r["scores"]["avg_cold_ttfb_ms"] or 99999)))
        lines.append(
            f"- **Lowest Drop Rate / Most Reliable:** **`{best_rel['zone']}` (`{cc_label(best_rel)}`)** "
            f"(Success **{best_rel['scores']['overall_success_pct']}%**, Direct VM ok **{best_rel['direct']['success_pct']:.0f}%**)"
        )
        best_yt = max(
            ok_rows,
            key=lambda r: (
                (r["throughput"]["cf_4stream_40mb"]["mbps"] if r["throughput"].get("cf_4stream_40mb") else 0.0)
                + (r["throughput"]["google_cdn_15mb"]["mbps"] if r["throughput"].get("google_cdn_15mb") else 0.0)
            ),
        )
        yt_4x = best_yt["throughput"]["cf_4stream_40mb"]["mbps"] if best_yt["throughput"].get("cf_4stream_40mb") else 0.0
        yt_g = best_yt["throughput"]["google_cdn_15mb"]["mbps"] if best_yt["throughput"].get("google_cdn_15mb") else 0.0
        lines.append(
            f"- **Best for YouTube 4K & Bulk Downloads:** **`{best_yt['zone']}` (`{cc_label(best_yt)}`)** "
            f"(4-stream CF **{yt_4x:.1f} Mbps**, Google CDN **{yt_g:.1f} Mbps**)"
        )
        best_ul = max(
            ok_rows,
            key=lambda r: r["throughput"]["cf_upload_10mb"]["mbps"] if r["throughput"].get("cf_upload_10mb") else 0.0,
        )
        ul_mbps = best_ul["throughput"]["cf_upload_10mb"]["mbps"] if best_ul["throughput"].get("cf_upload_10mb") else 0.0
        lines.append(f"- **Best for Uploads / Calls:** **`{best_ul['zone']}` (`{cc_label(best_ul)}`)** (**{ul_mbps:.1f} Mbps**)\n")

    lines.append("## 2. Master Ranking & Reliability / Responsiveness Matrix\n")
    lines.append("| Rank | Zone | Code | Bundle | CC | Direct TCP p50 | Direct Ok | Cold Avg TTFB | Warm Avg TTFB | Overall Ok | Gemini OK | Score |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")

    for idx, r in enumerate(ranked, 1):
        d = r["direct"]
        sc = r["scores"]
        gem = "Yes" if sc["gemini_ok"] else ("NO (Geo-Blocked)" if sc.get("gemini_geo_blocked") else "Timeout")
        lines.append(
            f"| {idx} | `{r['zone']}` | {r['country_code']} | `{r['bundle_id']}` | `{cc_label(r)}` | "
            f"{fmt_ms(d['tcp_p50_ms'])} | {d['success_pct']:.0f}% | {fmt_ms(sc['avg_cold_ttfb_ms'])} | "
            f"{fmt_ms(sc['avg_warm_ttfb_ms'])} | {sc['overall_success_pct']:.1f}% | {gem} | **{sc['default_usage_ai_adjusted']}** |"
        )
    lines.append("")

    # Section 3: Same-VM Baseline (cubic) vs BBR (bbr) Delta Table
    by_zone: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for r in ok_rows:
        by_zone.setdefault(r["zone"], {})[r.get("variant", "baseline")] = r

    paired_zones = [z for z, m in by_zone.items() if "baseline" in m and "bbr" in m]
    if paired_zones:
        lines.append("## 3. Same-VM Baseline (`cubic`) vs. BBR (`fq` + `bbr`) Comparison\n")
        lines.append("| Zone | Code | Cold TTFB (`cubic -> bbr`) | Warm TTFB (`cubic -> bbr`) | CF 1x Mbps (`cubic -> bbr`) | CF 4x Mbps (`cubic -> bbr`) | Google CDN Mbps (`cubic -> bbr`) | Upload Mbps (`cubic -> bbr`) | Score (`cubic -> bbr`) |")
        lines.append("|---|---|---|---|---|---|---|---|---|")

        def delta_ms(b_val: Optional[float], r_val: Optional[float]) -> str:
            if b_val is None or r_val is None:
                return f"{fmt_ms(b_val)} -> {fmt_ms(r_val)}"
            diff = r_val - b_val
            sign = "+" if diff > 0 else ""
            return f"{b_val:.0f} -> {r_val:.0f} ({sign}{diff:.0f}ms)"

        def delta_mbps(b_obj: Optional[Dict[str, Any]], r_obj: Optional[Dict[str, Any]]) -> str:
            b_v = b_obj["mbps"] if b_obj else None
            r_v = r_obj["mbps"] if r_obj else None
            if b_v is None and r_v is None:
                return "ERR"
            if b_v is None:
                return f"ERR -> {r_v:.1f}"
            if r_v is None:
                return f"{b_v:.1f} -> ERR"
            diff = r_v - b_v
            sign = "+" if diff > 0 else ""
            return f"{b_v:.1f} -> {r_v:.1f} ({sign}{diff:.1f})"

        for z in paired_zones:
            base = by_zone[z]["baseline"]
            bbr = by_zone[z]["bbr"]
            btp, rtp = base["throughput"], bbr["throughput"]
            bs, rs = base["scores"], bbr["scores"]
            s_diff = rs["default_usage_ai_adjusted"] - bs["default_usage_ai_adjusted"]
            s_sign = "+" if s_diff > 0 else ""
            lines.append(
                f"| `{z}` | {base['country_code']} | "
                f"{delta_ms(bs['avg_cold_ttfb_ms'], rs['avg_cold_ttfb_ms'])} | "
                f"{delta_ms(bs['avg_warm_ttfb_ms'], rs['avg_warm_ttfb_ms'])} | "
                f"{delta_mbps(btp.get('cf_single_25mb'), rtp.get('cf_single_25mb'))} | "
                f"{delta_mbps(btp.get('cf_4stream_40mb'), rtp.get('cf_4stream_40mb'))} | "
                f"{delta_mbps(btp.get('google_cdn_15mb'), rtp.get('google_cdn_15mb'))} | "
                f"{delta_mbps(btp.get('cf_upload_10mb'), rtp.get('cf_upload_10mb'))} | "
                f"{bs['default_usage_ai_adjusted']} -> **{rs['default_usage_ai_adjusted']}** ({s_sign}{s_diff:.1f}) |"
            )
        lines.append("")

    lines.append("## 4. App-Specific TTFB & Success Rate Breakdown\n")
    lines.append("| Zone | CC | YouTube (p50 / ok) | Gemini App (p50 / ok) | Gemini API (p50 / ok) | Antigravity API (p50 / ok) | Cloudflare (p50 / ok) |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in ranked:
        c = r["cold"]
        def cell(k: str) -> str:
            x = c[k]
            return f"{fmt_ms(x['ttfb_p50_ms'])} / {x['success_pct']:.0f}%"
        lines.append(
            f"| `{r['zone']}` | `{cc_label(r)}` | {cell('youtube')} | {cell('gemini_app')} | "
            f"{cell('gemini_api')} | {cell('antigravity_api')} | {cell('cloudflare')} |"
        )
    lines.append("")

    lines.append("## 5. Throughput & Upload Matrix (Mbps)\n")
    lines.append("| Zone | CC | CF 25MB (1-stream) | CF 40MB (4-stream) | Google CDN 15MB | CF 10MB Upload | Egress City / IP |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in ranked:
        tp = r["throughput"]
        def mbps(k: str) -> str:
            v = tp.get(k)
            if not v:
                return "ERR"
            return f"{v['mbps']:.1f}" + ("*" if v.get("partial") else "")
        g = r["egress_geo"]
        lines.append(
            f"| `{r['zone']}` | `{cc_label(r)}` | {mbps('cf_single_25mb')} | {mbps('cf_4stream_40mb')} | "
            f"{mbps('google_cdn_15mb')} | {mbps('cf_upload_10mb')} | {g.get('city')}, {g.get('country')} (`{g.get('ip')}`) |"
        )
    lines.append("")

    failed = [r for r in results if r.get("status") != "ok"]
    if failed:
        lines.append("## 6. Failed / Skipped Zones\n")
        for r in failed:
            lines.append(
                f"- `{r['zone']}` ({r['country_code']} / `{r.get('variant', '?')}`): "
                f"`{r['status']}` — {r.get('error', '')}"
            )
        lines.append("")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    if REPO_ROOT is not None:
        default_out_dir = REPO_ROOT / "artifacts" / "benchmark"
    else:
        default_out_dir = Path.cwd() / "artifacts" / "benchmark"

    parser = argparse.ArgumentParser(description="Sequential TUN-bypassing AWS Lightsail Asia region/AZ proxy benchmark")
    parser.add_argument("--aws-profile", default=os.environ.get("AWS_PROFILE", ""), help="AWS CLI profile (optional)")
    parser.add_argument("--blueprint-id", default=os.environ.get("BLUEPRINT_ID", "ubuntu_24_04"), help="Lightsail OS blueprint ID (default: ubuntu_24_04)")
    parser.add_argument("--xray-version", default=os.environ.get("XRAY_VERSION", "v25.10.15"), help="Xray-core GitHub release tag (default: v25.10.15)")

    parser.add_argument("--regions", nargs="*", default=None, help=f"Region codes (default: {' '.join(DEFAULT_ASIA_REGIONS)}; also supports IN, AU, US)")
    parser.add_argument("--zones", nargs="*", default=None, help="Explicit Lightsail AZs to test (overrides --regions)")
    parser.add_argument("--discover-zones", action="store_true", help="Query AWS Lightsail live for available AZs")
    parser.add_argument("--one-az-per-region", action="store_true", help="Test only the first AZ per region for a fast regional sweep")

    parser.add_argument(
        "--bbr-mode",
        choices=["compare", "baseline", "bbr"],
        default="compare",
        help="compare (baseline cubic then BBR on same VM, default), baseline (cubic only), or bbr (BBR only)",
    )

    parser.add_argument("--iface", default=os.environ.get("BENCH_IFACE", ""), help="Physical interface for TUN bypass (default: auto-detect)")
    parser.add_argument("--no-bind-iface", action="store_true", help="Do not bind sockets to a physical interface")
    parser.add_argument("--singbox", default=os.environ.get("SINGBOX_BIN", ""), help="Path to sing-box binary")
    parser.add_argument("--port", type=int, default=20812, help="Local mixed inbound port for isolated sing-box")

    parser.add_argument("--uuid", default="", help="VLESS UUID (or auto-generated ephemerally)")
    parser.add_argument("--private-key", default="", help="Reality private key (or auto-generated ephemerally)")
    parser.add_argument("--public-key", default="", help="Reality public key (or auto-generated ephemerally)")
    parser.add_argument("--short-id", default="", help="Reality short ID (or auto-generated ephemerally)")
    parser.add_argument("--sni", default="", help="Reality decoy SNI (default: web.wechat.com)")
    parser.add_argument("--singbox-config", default=os.environ.get("SINGBOX_CONFIG", ""), help="Read VLESS+Reality client credentials from an existing sing-box JSON config")
    parser.add_argument("--node-tag", default=os.environ.get("SINGBOX_NODE_TAG", ""), help="Outbound tag inside --singbox-config")

    parser.add_argument("--cold-samples", type=int, default=8, help="Cold latency samples per endpoint (default: 8)")
    parser.add_argument("--direct-samples", type=int, default=12, help="Direct TCP/TLS probes to VM:443 (default: 12)")
    parser.add_argument("--json-out", default=str(default_out_dir / "lightsail_zone_benchmark.json"), help="Output JSON path")
    parser.add_argument("--md-out", default=str(default_out_dir / "lightsail_zone_benchmark.md"), help="Output Markdown path")
    parser.add_argument("--resume", action="store_true", help="Skip AZs whose requested variant(s) are already status=ok in --json-out")
    parser.add_argument("--dry-run", action="store_true", help="Validate dependencies, credentials, bundles, and target AZs without creating VMs")
    return parser


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    parser = build_parser()
    args = parser.parse_args()

    for bin_name in ("aws", "curl", "ssh", "ssh-keygen"):
        if not shutil.which(bin_name):
            raise SystemExit(f"Required binary '{bin_name}' not found in PATH.")

    singbox_path = detect_singbox_path(args.singbox or None)
    creds = resolve_credentials(args, singbox_path)

    iface: Optional[str]
    if args.no_bind_iface:
        iface = None
    elif args.iface:
        iface = args.iface
    else:
        iface = detect_physical_interface()

    ls_cfg = LightsailConfig(
        aws_profile=args.aws_profile.strip() or None,
        blueprint_id=args.blueprint_id,
        xray_version=args.xray_version,
        bbr_mode=args.bbr_mode,
    )

    targets = resolve_targets(args, ls_cfg)
    if not targets:
        raise SystemExit("No target Lightsail AZs resolved.")

    bundle_cache: Dict[str, str] = {}
    unique_regions = []
    for _, reg, _ in targets:
        if reg not in unique_regions:
            unique_regions.append(reg)
    for reg in unique_regions:
        resolve_nano_bundle(ls_cfg.aws_profile, reg, bundle_cache)

    if args.dry_run:
        cred_mode = "ephemeral" if creds.ephemeral else "configured"
        log(
            f"Dry run OK | blueprint={ls_cfg.blueprint_id} xray={ls_cfg.xray_version} "
            f"bbr_mode={ls_cfg.bbr_mode} iface={iface or 'default'} singbox={singbox_path}"
        )
        log(f"Credentials={cred_mode} SNI={creds.sni} UUID={creds.uuid[:8]}...")
        log(f"Resolved nano bundles: {bundle_cache}")
        log(f"Targets ({len(targets)}): {[t[2] for t in targets]}")
        return

    os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.md_out)), exist_ok=True)

    wanted_variants = ["baseline", "bbr"] if ls_cfg.bbr_mode == "compare" else [ls_cfg.bbr_mode]
    results_by_id: Dict[str, Dict[str, Any]] = {}
    if args.resume and os.path.exists(args.json_out):
        with open(args.json_out, "r", encoding="utf-8") as fh:
            for item in json.load(fh):
                if item.get("status") == "ok":
                    rec_id = item.get("id") or f"{item['zone']}:{item.get('variant', 'baseline')}"
                    results_by_id[rec_id] = item
        log(f"Resuming: loaded {len(results_by_id)} completed records from {args.json_out}")

    ssh_helper = EphemeralSshKey()
    ssh_priv_path: Optional[str] = None
    ssh_pub_key: Optional[str] = None
    try:
        ssh_priv_path, ssh_pub_key = ssh_helper.generate()

        for code, region, zone in targets:
            if all(f"{zone}:{v}" in results_by_id for v in wanted_variants):
                log(f"Skipping already completed AZ {zone} ({wanted_variants})")
                continue

            zone_records = benchmark_single_zone(
                ls_cfg=ls_cfg,
                creds=creds,
                code=code,
                region=region,
                zone=zone,
                bundle_id=bundle_cache[region],
                iface=iface,
                singbox_path=singbox_path,
                port=args.port,
                cold_samples=args.cold_samples,
                direct_samples=args.direct_samples,
                ssh_priv_path=ssh_priv_path,
                ssh_pub_key=ssh_pub_key,
            )
            for rec in zone_records:
                results_by_id[rec["id"]] = rec

            ordered: List[Dict[str, Any]] = []
            for _, _, z in targets:
                for v in ("baseline", "bbr"):
                    rid = f"{z}:{v}"
                    if rid in results_by_id:
                        ordered.append(results_by_id[rid])

            with open(args.json_out, "w", encoding="utf-8") as jf:
                json.dump(ordered, jf, indent=2)
            md = render_markdown_report(ordered, iface, ls_cfg)
            with open(args.md_out, "w", encoding="utf-8") as mf:
                mf.write(md)
    finally:
        ssh_helper.cleanup()

    ordered = []
    for _, _, z in targets:
        for v in ("baseline", "bbr"):
            rid = f"{z}:{v}"
            if rid in results_by_id:
                ordered.append(results_by_id[rid])

    md = render_markdown_report(ordered, iface, ls_cfg)
    with open(args.md_out, "w", encoding="utf-8") as mf:
        mf.write(md)
    log(f"Saved JSON: {args.json_out}")
    log(f"Saved Markdown: {args.md_out}")


if __name__ == "__main__":
    main()
