#!/usr/bin/env bash
# Runs the provider tests against a local fake Lambda API. No network calls.
set -euo pipefail
cd "$(dirname "$0")/../../terraform/provider"
go test ./...
