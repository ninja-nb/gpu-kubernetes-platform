.PHONY: test python go terraform fmt

test: python go terraform

python:
	@if [ -x .venv/bin/pytest ]; then .venv/bin/pytest -q; else python3 -m pytest -q; fi

go:
	cd terraform/provider && go test ./...

fmt:
	cd terraform/provider && test -z "$$(gofmt -l .)"
	cd terraform && terraform fmt -check -recursive

terraform:
	terraform/provider/install-local.sh
	cd terraform && TF_CLI_CONFIG_FILE="$${PWD}/dev.tfrc" terraform init -backend=false && TF_CLI_CONFIG_FILE="$${PWD}/dev.tfrc" terraform validate
