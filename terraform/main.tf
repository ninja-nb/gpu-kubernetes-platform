module "gpu_node" {
  source = "./modules/lambda-instance"

  region_name           = var.region_name
  instance_type_name    = var.instance_type_name
  ssh_key_name          = var.ssh_key_name
  instance_name         = var.instance_name
  hostname              = var.hostname
  image_id              = var.image_id
  image_family          = var.image_family
  user_data             = var.user_data_file != null ? file(var.user_data_file) : file("${path.module}/../provisioning/cloud-init.yaml")
  file_system_names     = var.file_system_names
  file_system_mounts    = var.file_system_mounts
  firewall_ruleset_ids  = var.firewall_ruleset_ids
  tags                  = var.extra_tags
  confirm_paid_instance = var.confirm_paid_instance
}
