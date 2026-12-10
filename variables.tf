variable "aws_profile" {
  type    = string
  default = "default"
}

variable "aws_conf_file_path" {
  type    = string
  default = "~/.aws/config"
}

variable "aws_cred_file_path" {
  type    = string
  default = "~/.aws/credentials"
}

variable "regions" {
  type = map(string)
  default = {
    singapore  = "ap-southeast-1"
    japan      = "ap-northeast-1"
    korea      = "ap-northeast-2"
    india      = "ap-south-1"
    hongkong   = "ap-east-1"
    oregon     = "us-west-2"
    california = "us-west-2" # Lightsail only offers us-west-2 (Oregon) for US West; California is EC2 only (Oregon is 0% sales tax)
    us-west    = "us-west-2"
  }
}

variable "selected_country" {
  type    = string
  default = "singapore"

  validation {
    condition     = contains(["singapore", "japan", "korea", "india", "hongkong", "oregon", "california", "us-west"], var.selected_country)
    error_message = "selected_country must be one of: singapore, japan, korea, india, hongkong, oregon, california, us-west."
  }
}

variable "zones" {
  type = map(string)
  default = {
    a = "a" # singapore, japan, korea, india, hongkong, oregon / us-west
    b = "b" # singapore, korea, india, hongkong, oregon / us-west (not japan)
    c = "c" # singapore, japan, korea, india, hongkong, oregon / us-west
    d = "d" # japan, korea, oregon / us-west (not singapore, india, hongkong)
  }
}

variable "selected_zone" {
  type    = string
  default = "a"

  validation {
    condition     = contains(["a", "b", "c", "d"], var.selected_zone)
    error_message = "selected_zone must be one of: a, b, c, d."
  }
}

variable "instance_name_prefix" {
  default = "lightsail"
}

variable "instance_customizable_name" {
  type    = string
  default = "machine"
}

variable "machine_config" {
  type = map(string)
  default = {
    os               = "ubuntu_24_04"
    nonroot_username = "ubuntu"
    # "auto" resolves to the active region-specific IPv4 2-vCPU nano_3_* bundle
    # (nano_3_0 for SG/JP/KR/US, nano_3_1 for HK/IN).
    instance_type    = "auto"
  }
}

variable "ssh_public_key_path" {
  type        = string
  description = "your ssh public key for importing to lightsail"
  default     = "~/.ssh/my_ssh_key.pub"
}

variable "ssh_private_key_path" {
  type        = string
  description = "your ssh private key for connecting to lightsail vm after deployment"
  default     = "~/.ssh/my_ssh_key_private"
}

variable "domain_name" {
  type    = string
  default = "example.com"
}

variable "subdomain_name" {
  type    = string
  default = "subdomain-name"
}

variable "namecheap_ddns_password" {
  type        = string
  description = "Namecheap Dynamic DNS password (ignored when proxy_solution = \"less-vision-reality\")."
  sensitive   = true
  default     = "youShouldPassItOnTheFly"
}

variable "proxy_server_uuid" {
  type        = string
  sensitive   = true
  description = "UUID shared by proxy solutions (Trojan-Go treats it as the password)."
  default     = "00000000-0000-4000-8000-000000000000"

  validation {
    condition     = can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", trimspace(var.proxy_server_uuid)))
    error_message = "proxy_server_uuid must be a non-empty UUID in the form xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx."
  }
}

variable "proxy_solution" {
  type        = string
  description = "Proxy solution to deploy. Supported values: trojan-go, less-vision, less-vision-reality, basic-vm."
  default     = "trojan-go"

  validation {
    condition     = contains(["trojan-go", "less-vision", "less-vision-reality", "basic-vm"], var.proxy_solution)
    error_message = "proxy_solution must be one of \"trojan-go\", \"less-vision\", \"less-vision-reality\", or \"basic-vm\"."
  }
}

variable "proxy_contact_email" {
  type        = string
  description = "Email address used by solutions that integrate with certificate authorities (required for less-vision)."
  default     = ""
}

variable "less_vision_reality_short_ids" {
  type        = list(string)
  description = "Comma-separated Reality short IDs consumed by the less-vision-reality playbook (required when selected)."
  default     = []
}

variable "less_vision_reality_private_key" {
  type        = string
  description = "Base64-encoded Reality private key used by the less-vision-reality playbook (required when selected)."
  default     = ""
  sensitive   = true
}

variable "less_vision_reality_public_key" {
  type        = string
  description = "Base64-encoded Reality public key used by the less-vision-reality playbook (required when selected)."
  default     = ""
  sensitive   = true
}

variable "less_vision_reality_decoy_domain" {
  type        = string
  description = "Optional decoy domain (Reality SNI) forwarded to the less-vision-reality playbook."
  default     = "web.wechat.com"
}

variable "playbook_branch" {
  type    = string
  default = "main"
}
