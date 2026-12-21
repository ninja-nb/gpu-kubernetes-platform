variable "region_name" {
  type        = string
  description = "Lambda region code returned by the instance-types or regions API. Do not assume a region has capacity."
}

variable "instance_type_name" {
  type        = string
  description = "Lambda instance type name returned by the instance-types API. Use a 1-GPU type for the single-node prototype."
}

variable "ssh_key_name" {
  type        = string
  description = "Name of an SSH key already registered in the Lambda account. The API accepts exactly one key."
}

variable "instance_name" {
  type        = string
  description = "Name assigned to the instance. Retries adopt this name instead of launching a second instance."
  default     = "gpu-kubernetes-platform"
}

variable "hostname" {
  type        = string
  description = "Optional instance hostname. Lowercase letters, digits, and hyphens. Leave null to let Lambda assign one."
  default     = null
}

variable "image_id" {
  type        = string
  description = "Optional Lambda machine image id. Leave null to use the default Lambda Stack image."
  default     = null
}

variable "image_family" {
  type        = string
  description = "Lambda machine image family. Use lambda-stack-24-04. The default 22.04 stack image ships NVIDIA driver 570, and this cluster requires 580 or newer. Do not set this with image_id. scripts/up.sh sets lambda-stack-24-04 when terraform.tfvars names neither image."
  default     = null
}

variable "user_data_file" {
  type        = string
  description = "cloud-init file passed to the instance. Defaults to provisioning/cloud-init.yaml."
  default     = null
}

variable "file_system_names" {
  type        = list(string)
  description = "Optional Lambda filesystem names to mount. Root disk size cannot be set; it comes from the instance type."
  default     = []
}

variable "file_system_mounts" {
  type = list(object({
    mount_point    = string
    file_system_id = string
  }))
  description = "Optional filesystem mounts. mount_point must start with /home, /lambda/nfs, or /data."
  default     = []
}

variable "firewall_ruleset_ids" {
  type        = list(string)
  description = "Optional Lambda firewall ruleset ids in the instance region."
  default     = []
}

variable "extra_tags" {
  type        = map(string)
  description = "Extra instance tags. Keys must match Lambda's tag pattern."
  default     = {}
}

variable "confirm_paid_instance" {
  type        = bool
  description = "Must be true before Terraform will launch a billed Lambda instance."
  default     = false
}
