# AWS Lightsail Asia Region & Zone Proxy Benchmark

Sequential, TUN-bypassing benchmark runner for comparing `VLESS + XTLS-Vision + Reality` performance across AWS Lightsail Asia regions and availability zones without Terraform, Static IPs, or DNS changes—and with optional same-VM `cubic` vs. `bbr` validation.

The canonical implementation and agent skill live in [`.agents/skills/lightsail-zone-benchmark/`](../../.agents/skills/lightsail-zone-benchmark/SKILL.md). `./scripts/benchmark/run-zone-benchmark.sh` is a convenience wrapper around that single source of truth.

## Prerequisites
- `aws` CLI authenticated to your AWS account (`aws sts get-caller-identity`)
- `sing-box` (`brew install sing-box`), `python3` (stdlib only), `curl`, `ssh`, and `ssh-keygen`

## Quick Start

```bash
# Validate setup, physical interface, live AZs, and nano bundle IDs without creating VMs
./scripts/benchmark/run-zone-benchmark.sh --discover-zones --dry-run

# Default Asia sweep (SG, JP, KR, HK = 13 AZs) comparing baseline (cubic) vs BBR on each VM
./scripts/benchmark/run-zone-benchmark.sh --discover-zones

# Fast 1-AZ-per-region sweep
./scripts/benchmark/run-zone-benchmark.sh --discover-zones --one-az-per-region

# Head-to-head comparison on specific AZs at the same hour
./scripts/benchmark/run-zone-benchmark.sh --zones ap-northeast-1a ap-east-1a

# Baseline-only (no BBR) or BBR-only run
./scripts/benchmark/run-zone-benchmark.sh --bbr-mode baseline --discover-zones
./scripts/benchmark/run-zone-benchmark.sh --bbr-mode bbr --discover-zones

# Resume an interrupted run
./scripts/benchmark/run-zone-benchmark.sh --discover-zones --resume
```
