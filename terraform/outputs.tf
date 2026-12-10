output "instance_id" {
  description = "Lambda instance id. terraform destroy terminates this instance."
  value       = module.gpu_node.instance_id
}

output "public_ip" {
  description = "Public IPv4 address of the instance."
  value       = module.gpu_node.public_ip
}

output "private_ip" {
  description = "Private IPv4 address of the instance."
  value       = module.gpu_node.private_ip
}

output "status" {
  description = "Lambda instance status."
  value       = module.gpu_node.status
}

output "price_cents_per_hour" {
  description = "Hourly price in US cents reported by Lambda for the launched instance type."
  value       = module.gpu_node.price_cents_per_hour
}

output "gpus" {
  description = "GPU count reported for the instance type."
  value       = module.gpu_node.gpus
}

output "storage_gib" {
  description = "Root disk size in GiB reported for the instance type. The launch API has no disk-size field."
  value       = module.gpu_node.storage_gib
}
