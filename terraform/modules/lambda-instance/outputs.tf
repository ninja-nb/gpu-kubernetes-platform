output "instance_id" {
  value = lambda_instance.this.id
}

output "public_ip" {
  value = lambda_instance.this.public_ip
}

output "private_ip" {
  value = lambda_instance.this.private_ip
}

output "status" {
  value = lambda_instance.this.status
}

output "price_cents_per_hour" {
  value = lambda_instance.this.price_cents_per_hour
}

output "gpus" {
  value = lambda_instance.this.gpus
}

output "storage_gib" {
  value = lambda_instance.this.storage_gib
}
