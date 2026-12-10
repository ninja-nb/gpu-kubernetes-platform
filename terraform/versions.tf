terraform {
  required_version = ">= 1.5.0"

  required_providers {
    lambda = {
      source  = "registry.local/nbedarkar/lambda"
      version = "0.1.0"
    }
  }
}
