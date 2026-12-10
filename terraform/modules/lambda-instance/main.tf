resource "lambda_instance" "this" {
  region_name          = var.region_name
  instance_type_name   = var.instance_type_name
  ssh_key_name         = var.ssh_key_name
  name                 = var.instance_name
  hostname             = var.hostname
  user_data            = var.user_data
  image_id             = var.image_id
  image_family         = var.image_family
  file_system_names    = var.file_system_names
  file_system_mounts   = var.file_system_mounts
  firewall_ruleset_ids = var.firewall_ruleset_ids
  tags                 = var.tags

  lifecycle {
    precondition {
      condition     = var.confirm_paid_instance
      error_message = "Set confirm_paid_instance = true to launch a billed Lambda Cloud instance."
    }
  }
}
