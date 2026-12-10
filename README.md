# lightsail-proxy

For selectable native/Docker deployment, switching and the spare-validation plan, see [selectable runtime](docs/selectable-xray-runtime.md).

For agents and contributors: start with [development environment and dependencies](docs/development.md) and [AGENTS.md](AGENTS.md).

🚀 Deploy a ready-to-use proxy host on AWS Lightsail with a single script.

This project provisions and maintains a Lightsail instance, associates a static IP, uploads your SSH key, and opens the required ports so you can jump straight into configuring your proxy stack.

## Selectable Xray deployment

Use `proxy_solution=basic-vm` for this runtime path. Infrastructure provisions the
host and completes its controlled bootstrap reboot; the sibling proxy repository
then runs Ansible from the controller with `xray_deployment_mode=native|docker`.
Native 26.3.27 is the default; Docker uses official image 26.3.27. Basic bootstrap
installs neither Docker nor server-side Ansible. Runtime files live at
`/usr/local/etc/xray` (native) or `/opt/xray` (Docker).

The remaining solution-specific examples describe legacy server-side bootstrap.
Use the [runtime contract](docs/selectable-xray-runtime.md) for the current selector,
exact deployment/switch/rollback commands and the
[spare validation record](docs/selectable-runtime-validation.md) for acceptance and
cleanup. The registered infrastructure workflow has a guarded Americano/Latte spare
path while preserving its normal inputs and behavior.

## Prerequisites ✅

- A Namecheap domain with Dynamic DNS enabled and at least one A record created for the subdomain you plan to use (skip the Dynamic DNS token when deploying `less-vision-reality`, which talks directly to the Lightsail static IP).
- Terraform 1.6.6 (matches the automated checks), AWS credentials with Lightsail permissions, and the AWS CLI profile referenced in your variables (`lightsail-proxy/config.tf:1`).
- SSH key pair: the public key will be imported into Lightsail and the private key will be used for SSH/Mosh connections (`lightsail-proxy/variables.tf:38`).
- Optional but handy: `mosh` installed locally to use the generated command in the outputs.
- Optional caching boost: export `TF_PLUGIN_CACHE_DIR` to reuse Terraform provider downloads locally (the CI workflow stores plugins the same way for faster validation).

## Configuration Files 🛠️

### Variables and defaults

- `variables.tf` lists every input the configuration expects, including region maps (`singapore`, `japan`, `korea`, `india`, `hongkong`, `oregon`, `california`, `us-west`), region-specific Lightsail `nano_3_*` bundle defaults (`nano_3_0` for SG/JP/KR/US, `nano_3_1` for HK/IN), SSH paths, and secrets such as the Namecheap Dynamic DNS password.
- Copy an existing workspace file (e.g., `jp-c.tfvars` or `expresso.tfvars`) as a starting point and adjust:
  - `selected_country` / `selected_zone` choose the AWS region and AZ (`variables.tf`). Valid AZs are validated per region (`singapore`/`hongkong`/`india`: `a,b,c`; `japan`: `a,c,d`; `korea`/`oregon`/`california`/`us-west`: `a,b,c,d`).
  - `instance_customizable_name` becomes part of the instance name.
  - `ssh_public_key_path` / `ssh_private_key_path` point at your key pair.
  - Domain-related settings feed directly into the user data template so the VM can update DNS and configure certificates.
- `proxy_solution` selects which automation stack boots on the instance (`basic-vm` for controller-managed Xray, or legacy `trojan-go`, `less-vision`, `less-vision-reality`).
- `proxy_contact_email` stays optional for Trojan-Go and `less-vision-reality` but is required when `proxy_solution = "less-vision"` so Let’s Encrypt can send certificate notices.
- Selecting `less-vision-reality` also requires `less_vision_reality_short_ids` (one or more comma-separated Reality short IDs) and the matching base64-encoded Reality key pair (`less_vision_reality_private_key`/`less_vision_reality_public_key`).
- Optional: `less_vision_reality_decoy_domain` overrides the Reality SNI/decoy domain passed to the playbook. The default is `web.wechat.com`, mirroring the upstream repository.

### Choosing a proxy solution

| Capability / Variable                | `trojan-go`                                                                 | `less-vision`                                                                                               | `less-vision-reality`                                                                                                  |
|--------------------------------------|------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------|
| `proxy_solution`                     | Set to `"trojan-go"` (default).                                             | Set to `"less-vision"`.                                                                                    | Set to `"less-vision-reality"`.                                                                                        |
| Required contact email               | Optional `proxy_contact_email`; certificates are managed via built-in scripts.| Mandatory `proxy_contact_email` for ACME/Let’s Encrypt registration and expiry notices.                     | Optional; Reality handshakes do not require an email address.                                                          |
| Certificates / Reality keys          | Self-manages via the Trojan-Go automation.                                  | ACME certificates issued on first boot; reruns on each replacement host.                                   | Consumes the Reality short IDs and key pair you provide, then persists them under `/opt/lightsail-proxy/less-vision-reality/credentials.json`. |
| Decoy / SNI override                 | N/A                                                                          | N/A                                                                                                         | Optional `less_vision_reality_decoy_domain` input defaults to `web.wechat.com` and is forwarded as the Reality SNI. |
| Post-deploy services                 | Trojan-Go daemon + Nginx reverse proxy; exposes TCP/UDP 443 and 8990.        | less-vision container stack (Docker Compose) bootstrapped in `/opt/lightsail-proxy/less-vision`.           | Xray Reality/Vision Docker Compose stack under `/opt/lightsail-proxy/less-vision-reality`.                             |
| Workspace tfvars additions           | Provide a UUID via `proxy_server_uuid`; no extra toggles required.           | Provide the same `proxy_server_uuid` plus a valid `proxy_contact_email` and ensure DNS points at the host. | Provide the shared `proxy_server_uuid` along with `less_vision_reality_short_ids` and the base64 Reality key pair. Dynamic DNS inputs are ignored. |

Each workspace-specific tfvars file only needs to override the variables that differ from the defaults in `variables.tf`. For example:

After `terraform apply`, the Trojan-Go variant publishes TLS and proxy endpoints immediately; verify with `sudo systemctl status trojan-go` and expect TCP/UDP 443 plus TCP 8990 to respond externally. The less-vision deployment launches a Docker Compose application that serves the dashboard and proxy service once certificates issue—check `sudo docker compose ps` under `/opt/lightsail-proxy/less-vision` for healthy containers. The less-vision-reality deployment likewise relies on Docker Compose; inspect `/opt/lightsail-proxy/less-vision-reality` for the `credentials.json` file (it stores the Reality values you supplied) and run `sudo docker compose ps` there to confirm the Xray service is running.

```hcl
# expresso.tfvars
selected_country        = "japan"
selected_zone           = "d"
instance_customizable_name = "expresso"
domain_name             = "example.com"
subdomain_name          = "jp-proxy"
namecheap_ddns_password = "<generated-token>"
proxy_server_uuid       = "00000000-0000-0000-0000-000000000000"
proxy_solution          = "trojan-go"

# expresso.less-vision.tfvars
selected_country        = "singapore"
selected_zone           = "b"
instance_customizable_name = "expresso-lv"
domain_name             = "example.com"
subdomain_name          = "sg-lv"
namecheap_ddns_password = "<generated-token>"
proxy_server_uuid       = "11111111-1111-1111-1111-111111111111"
proxy_solution          = "less-vision"
proxy_contact_email     = "admin@example.com"

# expresso.less-vision-reality.tfvars
selected_country        = "hongkong"
selected_zone           = "b"
instance_customizable_name = "expresso-lvr"
domain_name             = "example.com"
subdomain_name          = "hk-reality"
namecheap_ddns_password = "" # Optional when proxy_solution = "less-vision-reality"
proxy_server_uuid       = "22222222-2222-2222-2222-222222222222"
proxy_solution          = "less-vision-reality"
less_vision_reality_short_ids = ["01234567", "89abcdef"]
less_vision_reality_private_key = "BASE64_PRIVATE_KEY"
less_vision_reality_public_key  = "BASE64_PUBLIC_KEY"
less_vision_reality_decoy_domain = "web.wechat.com"
```

Feel free to create additional files (e.g., `latte.tfvars`) to represent unique environments—just ensure each includes the new `proxy_solution` flag so Terraform can select the correct bootstrap logic.

### Proxy automation assets

- `scripts/trojan-go/` contains the bootstrap shell wrapper and Ansible playbook that previously lived in `setup_env.yaml`. The script downloads the playbook, pipes Terraform-provided variables into JSON, and executes everything locally with consistent logging.
- `scripts/less-vision/` mirrors that structure for the [less-vision](https://github.com/Jeonkwan/less-vision) project. Its bootstrap script clones the upstream repository into `/opt/lightsail-proxy/less-vision`, builds the required `--extra-vars`, and invokes the bundled playbook without touching Trojan-Go resources.
- `scripts/less-vision-reality/` provisions the [less-vision-reality](https://github.com/Jeonkwan/less-vision-reality) stack. It clones the repository, consumes the Reality short IDs and key pair you supplied, writes them to `/opt/lightsail-proxy/less-vision-reality/credentials.json`, and executes the upstream Ansible playbook.

### Workspaces & state

State is kept per workspace inside `terraform.tfstate.d`, so you can run several independent proxy deployments (e.g., `expresso`, `grande`) without collisions.

## How the Terraform stack works 🧩

1. **Provider configuration**  
   `aws` is configured with your chosen profile and shared config/credentials (`lightsail-proxy/config.tf:1`). Region selection comes from the `regions` map keyed by `selected_country`.

2. **Naming strategy & blue/green refresh**  
   Local `instance_name` stitches together the prefix, country, zone, and `instance_customizable_name` (`lightsail-proxy/lightsail.tf:1`). The Lightsail resource then appends a timestamp generated from `formatdate("YYYYMMDDhhmmss", timestamp())` (`lightsail-proxy/lightsail.tf:21`):

   ```hcl
   name = "${local.instance_name}-${formatdate("YYYYMMDDhhmmss", timestamp())}"
   ```

   Terraform computes a new timestamp each time the plan runs, so the `name` field changes and forces a replace of the Lightsail instance. The replacement chain does **not** affect the static IP because `aws_lightsail_static_ip.instance_ip` (`lightsail-proxy/lightsail.tf:9`) and `aws_lightsail_static_ip_attachment.lightsail_instance_ip_attachment` (`lightsail-proxy/lightsail.tf:4`) keep the same identifiers. During `terraform apply` Terraform churns the instance while leaving the static IP mapped, which gives you a blue/green-style refresh:
   - The OS boots from scratch each run, reapplying `scripts/cloud-init/setup_ubuntu.sh.tftpl`.
   - TLS certificates and proxy services are renewed automatically because the user-data script reenrolls everything on first boot.
   - Existing clients keep working once the new instance finishes provisioning, since DNS and IP remain unchanged.

3. **Lightsail resources** (`lightsail-proxy/lightsail.tf:4`)
   - `aws_lightsail_static_ip` reserves an address and `aws_lightsail_static_ip_attachment` attaches it to the VM.
   - `aws_lightsail_key_pair` imports your SSH public key for console access.
  - `aws_lightsail_instance` provisions the Ubuntu host and injects cloud-init user data from `scripts/cloud-init/setup_ubuntu.sh.tftpl`. The template now wires domain, subdomain, Namecheap token, the shared proxy server UUID, `proxy_solution`, and (when required) `proxy_contact_email` into the script. `scripts/cloud-init/setup_ubuntu.sh.tftpl` installs common prerequisites once and then downloads the matching solution bootstrap (`scripts/trojan-go/setup.sh`, `scripts/less-vision/setup.sh`, or `scripts/less-vision-reality/setup.sh`) before running its Ansible playbook. This indirection keeps the per-solution automation thin while guaranteeing every instance starts from the same base image and dependency set.
   - `aws_lightsail_instance_public_ports` opens SSH (22), HTTP (80), HTTPS (443), UDP/TCP proxy ports (8990), and a UDP range used by Mosh (60000-60010).

4. **Outputs** (`lightsail-proxy/output.tf:1`)
   Handy post-deploy commands are rendered for you:
   - `public_ip_address`, `hostname`, and `ssh_key_pair_name`
   - `ssh-connect`/`mosh-connect` strings so you can copy/paste straight into a terminal

## `tf_action.sh` Helper Script 🤖

Before running any helper command, double-check that the tfvars file you plan to use sets `proxy_solution` to the intended value. The script streamlines Terraform workflows with safety checks:

- **Workspace validation** – Ensures the active workspace matches the `.tfvars` file you target.
- **Init wrapper** – Keeps providers pinned via `.terraform.lock.hcl` by default and only upgrades when you export `TF_UPGRADE=true`.
- **Subcommands**
  - `plan <workspace>`: runs `terraform plan -var-file=<workspace>.tfvars`
  - `deploy <workspace> <apply|destroy>`: interactive apply or destroy
  - `deploy-auto <workspace> <apply|destroy>`: same as above with `-auto-approve`

Example session:

```bash
# Preview changes using the workspace + tfvars name convention
./tf_action.sh plan expresso

# Reconcile infrastructure without manual prompts
./tf_action.sh deploy-auto expresso apply
```

## Typical Workflow ☕

1. **Create workspace tfvars**: Copy an existing `.tfvars` file (e.g., `cp jp-c.tfvars expresso.tfvars`) and tailor to your region, zone, domain, passwords, and SSH paths.
2. **Initialize & plan**: `./tf_action.sh plan expresso`
3. **Deploy**: `./tf_action.sh deploy expresso apply` (or `deploy-auto` when running unattended).
4. **Connect**: Grab the `ssh-connect` command from Terraform outputs and log in.
5. **Cycle the host**: Re-run `deploy-auto expresso apply` whenever you need a fresh instance; the static IP and DNS records remain intact.

## Continuous Integration 🔄

- Every pull request runs the **Terraform Validate** GitHub Actions workflow, which performs `terraform init -backend=false` followed by `terraform validate` using Terraform 1.6.6.
- To match CI locally, run the same commands from the repository root and consider exporting `TF_PLUGIN_CACHE_DIR` so Terraform can reuse provider downloads between runs.
- For a guide on setting up the automated deployment pipeline with the S3 backend, see the [CI/CD Workflow Guide](docs/github-actions-deployment.md).

## Resilience & Resource Optimization 🛡️

By default, this repository deploys active region-specific AWS Lightsail 2-vCPU `nano_3_*` instances (`nano_3_0` in Singapore/Japan/Korea/Oregon, `nano_3_1` in Hong Kong/India; 20 GB SSD, 512 MB RAM). To prevent system freezes and Out-of-Memory (OOM) failures during intensive operations (like automatic package upgrades or multiple Docker services):

- **2GB Swap Space**: The setup automatically configures a 2GB persistent swap file on the SSD root partition.
- **TCP BBR (`fq` + `tcp_bbr`)**: Cloud-init persists `tcp_bbr` module loading (`/etc/modules-load.d/99-bbr.conf`) and `net.core.default_qdisc = fq` / `net.ipv4.tcp_congestion_control = bbr` (`/etc/sysctl.d/99-bbr.conf`, overriding Ubuntu's `fq_codel` default).
- **Replacement-based maintenance**: Background APT maintenance and routine reboots are disabled. Bounded logs, active `kho=off`, and one provisioning reboot support small hosts. Update by validating a replacement VM.

For more details on the boot stages and how these protection mechanisms work, see the [Architecture and Resilience Guide](file:///Users/jeonkwan/github/myProxyProject/lightsail-proxy/docs/architecture-and-resilience.md).

## Troubleshooting 🧯

- **Provider downloads**: The `.terraform.lock.hcl` file pins `hashicorp/aws` v6.16.0. If you intentionally want to upgrade, export `TF_UPGRADE=true` before running any `tf_action.sh` command.
- **Workspace mismatch**: The script will warn you if the currently selected workspace differs from the tfvars you requested—fix by running `terraform workspace select <name>` or by creating the workspace on first run.
- **SSH paths**: Make sure the private key path in your tfvars points to the matching private key (`.pub` is trimmed automatically when building output commands).
- **Trojan-Go certificates**: If the Trojan-Go stack redeploys without a certificate, re-run the workspace with `proxy_solution = "trojan-go"` and confirm port 80 is reachable from the public internet so the bundled ACME script can validate ownership.
- **less-vision certificate issuance**: Ensure `proxy_contact_email` is populated and the `domain_name`/`subdomain_name` A records resolve to the Lightsail static IP before boot. After deployment, you can verify renewal timers with `sudo systemctl status certbot.timer`.
- **less-vision Docker Compose services**: Log in and run `cd /opt/lightsail-proxy/less-vision && sudo docker compose ps` to check container status. Use `sudo docker compose logs <service>` if any container repeatedly restarts.

Happy proxying! 🛡️💻

## Bootstrap flow & runtime hand-off 🔄

The repository now treats `scripts/cloud-init/setup_ubuntu.sh.tftpl` as the universal entry point for every Terraform-managed instance. The template is rendered with the values from your `.tfvars` file and shipped to Lightsail as user data so that the operating system configures itself on first boot:

1. **Cloud-init stage** – Installs foundational packages (Python, Ansible, community Docker collection, logging directories) and exports Terraform-rendered variables to `/etc/profile.d` for troubleshooting.
2. **Solution fetch** – Downloads the solution-specific wrapper from this repository at the branch Terraform provided. The wrapper lives under `scripts/<solution>/setup.sh` and only cares about its own stack.
3. **Hand-off** – Executes the wrapper with the rendered variables. Each solution builds its Ansible inventory, applies its playbook, and idempotently configures the proxy services.

Because the cloud-init layer owns the shared prerequisites, each solution directory can focus solely on its distinct automation without duplicating boilerplate or secret handling logic.

```mermaid
flowchart TD
    terraform(Terraform apply) -->|render user data| cloudInit[scripts/cloud-init/setup_ubuntu.sh.tftpl]
    cloudInit -->|install base tooling| base[Ubuntu base image]
    cloudInit -->|download wrapper| wrapper[scripts/trojan-go/setup.sh<br/>or<br/>scripts/less-vision/setup.sh]
    wrapper -->|invoke Ansible| playbook[Solution playbook & assets]
    playbook --> services[Running proxy services]
```

### FAQ: Why keep the cloud-init template?

- **Single source of truth for prerequisites** – Package installs, virtualenv setup, and shared environment variables are implemented once instead of being copy/pasted into every solution.
- **Safer secret distribution** – Terraform injects sensitive values (Namecheap token, proxy UUID, contact email) into the template so the secrets stay transient and only touch the VM that needs them.
- **Predictable rebuilds** – Each `terraform apply` replaces the instance with a fresh host that replays the same cloud-init script, guaranteeing that Trojan-Go and less-vision stay in sync with the repository.
- **Future expansion** – Adding another solution only requires creating `scripts/<new-solution>/setup.sh` plus its playbook; cloud-init will handle detection and dispatching once `proxy_solution` points to it.
# Host maintenance

New instances do not schedule daily reboots. Cloud-init limits persistent system
journal storage to 100 MB and runtime journal storage to 32 MB. Reboot only for
maintenance that requires it, followed by an authenticated proxy check.

This fresh-instance bootstrap does not remove jobs on existing hosts. Proxy
container logging is configured by the separate proxy deployment repository.

See [disposable proxy VM strategy](docs/disposable-proxy-vms.md) for replacement-based updates, boot readiness and validation.

## Native Xray feature

`feature/native-xray` builds on `feature/bounded-logs`. Native runtime installation
uses runner-verified official release binaries and systemd, with persistent bounded
journald logs. See [native deployment](docs/native-xray.md). Use `basic-vm` for the
minimal host and deploy the proxy from the companion repository's Actions runner.

See [Americano/Latte validation and cleanup](docs/selectable-runtime-validation.md) for the task scope and evidence.


### Additional Podman runtime

Select `deployment_mode=podman` in proxy Actions or
`xray_deployment_mode=podman` in controller-side Ansible. Rootful Podman uses a
separate systemd-supervised container, without Docker CE or Compose. Native
remains the default; existing Docker mode stays available. See the
[Podman runtime and switching contract](docs/podman-xray.md).
