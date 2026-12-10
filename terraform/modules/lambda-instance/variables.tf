variable "region_name" {
  type = string
}

variable "instance_type_name" {
  type = string
}

variable "ssh_key_name" {
  type = string
}

variable "instance_name" {
  type = string
}

variable "hostname" {
  type    = string
  default = null
}

variable "image_id" {
  type    = string
  default = null
}

variable "image_family" {
  type    = string
  default = null
}

variable "user_data" {
  type    = string
  default = null
}

variable "file_system_names" {
  type    = list(string)
  default = []
}

variable "file_system_mounts" {
  type = list(object({
    mount_point    = string
    file_system_id = string
  }))
  default = []
}

variable "firewall_ruleset_ids" {
  type    = list(string)
  default = []
}

variable "tags" {
  type    = map(string)
  default = {}
}

variable "confirm_paid_instance" {
  type = bool
}
