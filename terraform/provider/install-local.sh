#!/usr/bin/env bash
# Build the local Lambda provider into a filesystem mirror and point Terraform at it.
# This does not run terraform apply and does not call the Lambda API.
set -euo pipefail

provider_dir="$(cd "$(dirname "$0")" && pwd)"
terraform_dir="$(cd "${provider_dir}/.." && pwd)"
version="0.1.0"

cd "${provider_dir}"
os="$(go env GOOS)"
arch="$(go env GOARCH)"
dest="${provider_dir}/mirror/registry.local/nbedarkar/lambda/${version}/${os}_${arch}"
mkdir -p "${dest}"
go build -o "${dest}/terraform-provider-lambda_v${version}" .

cat > "${terraform_dir}/dev.tfrc" <<EOF
provider_installation {
  filesystem_mirror {
    path    = "${provider_dir}/mirror"
    include = ["registry.local/nbedarkar/lambda"]
  }
  direct {
    exclude = ["registry.local/nbedarkar/lambda"]
  }
}
EOF

# The binary hash changes on every build. The lock file is gitignored and
# only records that hash, so drop it and let the next terraform init rewrite it.
rm -f "${terraform_dir}/.terraform.lock.hcl"

echo "Built ${dest}/terraform-provider-lambda_v${version}"
echo "export TF_CLI_CONFIG_FILE=${terraform_dir}/dev.tfrc"
