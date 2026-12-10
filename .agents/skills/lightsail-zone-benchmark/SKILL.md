---
name: lightsail-zone-benchmark
description: >-
  Benchmark and compare AWS Lightsail Asia regions and individual availability zones
  (SG, JP, KR, HK, plus optional IN, AU, US) one-by-one using ephemeral Ubuntu 24.04
  VLESS-Reality VMs, bypassing active VPN/TUN tunnels on the host, and comparing
  baseline (cubic) vs. validated BBR (fq + tcp_bbr) on the same VM. ALWAYS use this
  skill whenever the user asks to test, benchmark, or compare AWS Lightsail regions or
  zones, find the best Lightsail zone for proxy performance, evaluate Lightsail BBR vs
  cubic impact, or check YouTube, Gemini, and Antigravity latency on ephemeral Lightsail
  nodes without Terraform or DNS changes. (For managing deployed nodes like cream or
  decaf, use lightsail-proxy instead; for comparing two already-deployed nodes, use
  proxy-benchmark.)
---

# AWS Lightsail Region & Zone Proxy Benchmark

Run fair, sequential (`1-by-1`) performance benchmarks across AWS Lightsail Asia regions and availability zones using the bundled scripts in [`scripts/`](./scripts/) (`run-zone-benchmark.sh` and `lightsail_zone_benchmark.py`).

This skill lives at `lightsail-proxy/.agents/skills/lightsail-zone-benchmark/` (with a convenience wrapper at `lightsail-proxy/scripts/benchmark/run-zone-benchmark.sh`). Always invoke the bundled script relative to this skill directory (`./scripts/run-zone-benchmark.sh`) or via the repo wrapper so the workflow works cleanly from any workspace.

## What Makes This Benchmark Valid
1. **Strict 1-by-1 execution:** Provisions, tests, and immediately deletes one ephemeral `nano_3_*` instance (`bench-xray-<az>`) per AZ so concurrent nodes never compete for your local bandwidth.
2. **Automatic TUN bypass:** Auto-detects the host's active non-TUN physical interface (e.g., `en0` on macOS) and binds direct `curl --interface` probes, `ssh -B` control checks, and the isolated `sing-box` client (`bind_interface`) directly to it.
3. **Zero Terraform, Static IP, or DNS churn:** Uses `aws lightsail create-instances` with `ubuntu_24_04`, a minimal pinned Xray (`v25.10.15`) `systemd` `user-data` script, and per-instance ports `22`/`443`—no Static IPs, no Namecheap DDNS mutations, and automatic firewall teardown on `delete-instance`.
4. **Dynamic regional bundle & AZ discovery:** Queries `aws lightsail get-regions` and `aws lightsail get-bundles` per region so each region automatically uses its active IPv4 2-vCPU `nano_3_*` bundle (`nano_3_0` in SG/JP/KR/US, `nano_3_1` in HK/IN, `nano_3_2` in AU).
5. **Same-VM Baseline (`cubic`) vs. BBR (`bbr`) validation:** By default (`--bbr-mode compare`), runs the 5-stage suite under stock `cubic` + `fq_codel` first, then enables `tcp_bbr` + `fq` via SSH, restarts `xray`, **strictly asserts** `tcp_congestion_control == bbr`, `default_qdisc == fq`, and `lsmod` `tcp_bbr` loaded, and re-runs the suite on the exact same VM/IP.

---

## Workflow

### Step 1: Verify Prerequisites
Verify required local tools exist (`aws`, `sing-box`, `curl`, `ssh`, `ssh-keygen`, `python3`) and `aws` is authenticated (`aws sts get-caller-identity`).

By default, Reality credentials (`UUID`, `short_id`, and x25519 keypair via `sing-box generate reality-keypair`) are **auto-generated ephemerally per run**—no secrets or `.env` files are required. (You can still override via `.env` from [benchmark.env.example](./scripts/benchmark.env.example) or CLI flags if needed.)

### Step 2: Confirm Scope & Cost with the User
Before creating any VMs, confirm:
- **Target scope:** Default regions are **`SG JP KR HK`** (13 AZs: `ap-southeast-1a/b/c`, `ap-northeast-1a/c/d`, `ap-northeast-2a/b/c/d`, `ap-east-1a/b/c`). Also supports `IN`, `AU`, `US`, `--one-az-per-region`, or explicit `--zones`. Always recommend `--discover-zones`.
- **BBR mode:** `compare` (default: baseline `cubic` + validated `bbr` on the same VM), `baseline` (`cubic` only), or `bbr` (`bbr` only).
- **Time & cost estimate:** ~4–6 minutes per AZ in `compare` mode (~50–75 min for all 13 AZs; ~20–30 min in `baseline` or `bbr` mode, or ~25 min for `--one-az-per-region` in `compare` mode). `nano_3_*` instances (`\$5/mo` ≈ `\$0.007/hr`) cost **< \$0.15 USD total** for a full Asia sweep.
- **Output paths:** Pass explicit `--json-out` and `--md-out` inside the active workspace (or `artifacts/benchmark/`).

### Step 3: Run `--dry-run` First
Always validate dependencies, physical interface detection, live AZ discovery, and regional `nano` bundle resolution before creating cloud resources:

```bash
./scripts/run-zone-benchmark.sh \
  --regions SG JP KR HK \
  --discover-zones \
  --dry-run
```

Confirm the dry-run output reports the expected `iface` (e.g., `en0`), `Resolved nano bundles`, and target AZ list.

### Step 4: Execute the Sequential Benchmark
Run the benchmark and wait for completion (incremental JSON and Markdown reports are written after every AZ; use `--resume` if interrupted):

```bash
./scripts/run-zone-benchmark.sh \
  --regions SG JP KR HK \
  --discover-zones \
  --json-out <workspace>/artifacts/benchmark/lightsail_zone_benchmark.json \
  --md-out <workspace>/artifacts/benchmark/lightsail_zone_benchmark.md
```

Common tuning flags:
- `--one-az-per-region`: Test 1 AZ per region for a quick regional comparison.
- `--zones ap-northeast-1d ap-east-1a`: Head-to-head comparison at the same hour.
- `--bbr-mode baseline` or `--bbr-mode bbr`: Single-pass run without comparing both on the same VM.
- `--cold-samples 8` / `--direct-samples 12`: Adjust probe sample counts.
- `--no-bind-iface`: Disable interface binding if no TUN is active.

### Step 5: Mandatory Cleanup Verification
After the script exits (even after an error or cancellation), always verify no temporary `bench-xray-*` instances remain in any tested region (without touching production instances like `lightsail-japan-d-cream-*`):

```bash
for r in ap-southeast-1 ap-northeast-1 ap-northeast-2 ap-east-1; do
  echo "=== $r ==="
  aws lightsail get-instances --region "$r" --cli-connect-timeout 5 --cli-read-timeout 8 \
    --query 'instances[?starts_with(name, `bench-xray-`)].{name:name,state:state.name}' --output text
done
```

Every region must print empty. If any `bench-xray-*` instance remains, delete it immediately with `aws lightsail delete-instance --region <reg> --instance-name <name> --force-delete-add-ons`.

---

## Interpreting Results for the User
When summarizing the generated Markdown/JSON report:
- **Compare `cubic` vs. `bbr` on the same VM:** Use Section 3 (`Same-VM Baseline (cubic) vs. BBR (fq + bbr) Comparison`) to show exact TTFB and throughput deltas on the identical IP and AZ, and verify `bbr_validated: true` in the JSON.
- **Highlight time-of-day effects:** Public internet peering into mainland China swings between peak evening hours and off-peak hours. Re-test top 2–3 finalists head-to-head at the same hour with `--zones ...` if a full sweep spanned >1 hour.
- **Weight by the user's workload:** The built-in score weights **45% reliability**, **35% cold/warm responsiveness** (YouTube, Gemini App/API, Antigravity API), and **20% throughput**, penalizing confirmed Gemini geo-blocks (`NO (Geo-Blocked)` vs transient `Timeout`).
