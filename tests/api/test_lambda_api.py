import json
from pathlib import Path

import pytest

import lambda_api
from lambda_api import (
    AmbiguousLaunchError,
    FilesystemMount,
    InstanceLookupError,
    LambdaAPIError,
    LambdaClient,
    LaunchInProgressError,
    LaunchRequest,
    NotFoundError,
    ProvisionError,
)

ROOT = Path(__file__).resolve().parents[2]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeAPI:
    def __init__(self) -> None:
        self.instances: dict[str, dict] = {}
        self.launches = 0
        self.terminations: list[list[str]] = []
        self.launch_bodies: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.launch_status = 200
        self.launch_failures_remaining = 0
        self.get_script: dict[str, list[str]] = {}
        self.page_token: str | None = None
        self.fail_launch_with: Exception | None = None
        self.seen_auth: list[str] = []

    def send(self, method, url, headers, body, timeout):
        self.seen_auth.append(headers.get("Authorization", ""))
        path = url.split("/api/v1", 1)[1]
        self.calls.append((method, path.split("?", 1)[0]))
        payload = json.loads(body.decode()) if body else None
        if path.startswith("/instance-types"):
            return self._ok(self._types())
        if path.startswith("/regions"):
            return self._ok({"data": [{"name": "us-west-1", "description": "California, USA"}]})
        if path.startswith("/ssh-keys"):
            return self._ok(
                {
                    "data": [
                        {
                            "id": "key1",
                            "name": "laptop",
                            "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample",
                        }
                    ]
                }
            )
        if path.startswith("/instance-operations/launch"):
            return self._launch(payload)
        if path.startswith("/instance-operations/terminate"):
            return self._terminate(payload)
        if method == "POST" and path.startswith("/instances/"):
            return self._update(path.rsplit("/", 1)[1], payload)
        if method == "GET" and path.startswith("/instances/"):
            return self._get(path.rsplit("/", 1)[1])
        if method == "GET" and path.startswith("/instances"):
            return self._list(path)
        return 500, {}, b'{"error":{"code":"unexpected","message":"unhandled"}}'

    def _ok(self, payload):
        return 200, {}, json.dumps(payload).encode()

    def _types(self):
        return {
            "data": {
                "gpu_1x_a10": {
                    "instance_type": {
                        "name": "gpu_1x_a10",
                        "description": "1x A10",
                        "gpu_description": "A10",
                        "price_cents_per_hour": 75,
                        "specs": {"vcpus": 30, "memory_gib": 200, "storage_gib": 512, "gpus": 1},
                        "architecture": "x86_64",
                    },
                    "regions_with_capacity_available": [{"name": "us-west-1", "description": "California, USA"}],
                }
            }
        }

    def _launch(self, payload):
        self.launches += 1
        self.launch_bodies.append(payload)
        if self.fail_launch_with is not None:
            error = self.fail_launch_with
            self.fail_launch_with = None
            raise error
        if self.launch_failures_remaining:
            self.launch_failures_remaining -= 1
            body = {"error": {"code": "global/rate-limited", "message": "slow down", "suggestion": "wait"}}
            return self.launch_status, {"Retry-After": "12"}, json.dumps(body).encode()
        instance_id = "abc123"
        self.instances[instance_id] = self._instance(instance_id, payload, "booting")
        if instance_id not in self.get_script:
            self.get_script[instance_id] = ["booting", "active"]
        return self._ok({"data": {"instance_ids": [instance_id]}})

    def _instance(self, instance_id, payload, status):
        return {
            "id": instance_id,
            "name": payload.get("name", ""),
            "ip": "",
            "private_ip": "10.0.0.5",
            "status": status,
            "ssh_key_names": payload.get("ssh_key_names", []),
            "file_system_names": payload.get("file_system_names", []),
            "file_system_mounts": payload.get("file_system_mounts", []),
            "region": {"name": payload.get("region_name", ""), "description": "region"},
            "instance_type": {
                "name": payload.get("instance_type_name", ""),
                "description": "type",
                "gpu_description": "gpu",
                "price_cents_per_hour": 75,
                "specs": {"vcpus": 30, "memory_gib": 200, "storage_gib": 512, "gpus": 1},
                "architecture": "x86_64",
            },
            "hostname": payload.get("hostname", ""),
            "tags": payload.get("tags", []),
            "firewall_rulesets": payload.get("firewall_rulesets", []),
            "image": payload.get("image", {}),
            "jupyter_token": "secret-token-should-not-leak",
        }

    def _list(self, path):
        items = list(self.instances.values())
        if "page_token=" not in path and self.page_token:
            return self._ok({"data": items[:1], "page_token": self.page_token})
        if "page_token=" in path:
            return self._ok({"data": items[1:], "page_token": None})
        return self._ok({"data": items, "page_token": None})

    def _get(self, instance_id):
        if instance_id not in self.instances:
            return 404, {}, json.dumps({"error": {"code": "global/object-does-not-exist", "message": "missing"}}).encode()
        script = self.get_script.get(instance_id) or []
        if script:
            status = script.pop(0)
            self.instances[instance_id]["status"] = status
            if status == "active":
                self.instances[instance_id]["ip"] = "198.51.100.10"
        return self._ok({"data": self.instances[instance_id]})

    def _terminate(self, payload):
        ids = payload["instance_ids"]
        self.terminations.append(list(ids))
        terminated = []
        for instance_id in ids:
            if instance_id in self.instances:
                self.instances[instance_id]["status"] = "terminating"
                self.get_script[instance_id] = ["terminated"]
                terminated.append(self.instances[instance_id])
        return self._ok({"data": {"terminated_instances": terminated}})

    def _update(self, instance_id, payload):
        item = self.instances[instance_id]
        item["name"] = payload["name"]
        item["tags"] = payload["tags"]
        return self._ok({"data": item})


def client(api: FakeAPI, clock: Clock | None = None, **kwargs) -> LambdaClient:
    clock = clock or Clock()
    return LambdaClient(
        api_key="test-key",
        base_url="https://cloud.lambda.com/api/v1",
        send=api.send,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        min_interval=kwargs.get("min_interval", 0.0),
        launch_interval=kwargs.get("launch_interval", 0.0),
        max_retries=kwargs.get("max_retries", 5),
    )


def request(**overrides) -> LaunchRequest:
    values = dict(
        region_name="us-west-1",
        instance_type_name="gpu_1x_a10",
        ssh_key_name="laptop",
        name="demo",
        wait_timeout=30,
        poll_interval=1,
    )
    values.update(overrides)
    return LaunchRequest(**values)


def test_lists_types_regions_and_ssh_keys_with_bearer_auth():
    api = FakeAPI()
    subject = client(api)
    types = subject.list_instance_types()
    assert types[0]["name"] == "gpu_1x_a10"
    assert types[0]["price_cents_per_hour"] == 75
    assert types[0]["regions_with_capacity_available"] == ["us-west-1"]
    assert types[0]["storage_gib"] == 512
    assert subject.list_regions()[0]["name"] == "us-west-1"
    keys = subject.list_ssh_keys()
    assert keys[0]["name"] == "laptop"
    assert all(header == "Bearer test-key" for header in api.seen_auth)
    assert "test-key" not in repr(subject)


def test_launch_body_uses_documented_fields_and_one_ssh_key():
    api = FakeAPI()
    created = client(api).create_instance(
        request(
            hostname="node-1",
            user_data="#cloud-config\n",
            image_family="ubuntu-lts",
            tags={"team": "platform"},
            file_system_names=["weights"],
            file_system_mounts=[FilesystemMount("/data/weights", "fs-1")],
        )
    )
    body = api.launch_bodies[0]
    assert body["ssh_key_names"] == ["laptop"]
    assert body["image"] == {"family": "ubuntu-lts"}
    assert body["file_system_mounts"] == [{"mount_point": "/data/weights", "file_system_id": "fs-1"}]
    assert {"key": "managed-by", "value": "gpu-kubernetes-platform"} in body["tags"]
    assert {"key": "resource-name", "value": "demo"} in body["tags"]
    assert "jupyter_token" not in body
    assert set(body) <= lambda_api.LAUNCH_FIELDS
    assert created.id == "abc123"
    assert created.ip == "198.51.100.10"
    assert created.status == "active"
    assert api.launches == 1


def test_retry_adopts_existing_managed_instance_without_a_second_launch():
    api = FakeAPI()
    api.instances["abc123"] = api._instance(
        "abc123",
        {
            "name": "demo",
            "region_name": "us-west-1",
            "instance_type_name": "gpu_1x_a10",
            "ssh_key_names": ["laptop"],
            "tags": [
                {"key": "managed-by", "value": "gpu-kubernetes-platform"},
                {"key": "resource-name", "value": "demo"},
            ],
        },
        "booting",
    )
    api.get_script["abc123"] = ["active"]
    created = client(api).create_instance(request())
    assert created.id == "abc123"
    assert api.launches == 0


def test_launch_in_progress_does_not_submit_another_launch():
    api = FakeAPI()
    subject = client(api)
    subject.limiter.launch_in_flight = True
    with pytest.raises(LaunchInProgressError):
        subject.create_instance(request())
    assert api.launches == 0


def test_rate_limit_on_launch_retries_once_then_succeeds():
    api = FakeAPI()
    api.launch_status = 429
    api.launch_failures_remaining = 1
    clock = Clock()
    created = client(api, clock, launch_interval=12).create_instance(request())
    assert created.id == "abc123"
    assert api.launches == 2
    assert 12 in clock.sleeps


def test_ambiguous_launch_response_adopts_the_instance_already_created():
    api = FakeAPI()
    original = api.send

    def routing(method, url, headers, body, timeout):
        path = url.split("/api/v1", 1)[1]
        if path.startswith("/instance-operations/launch") and api.launches == 0:
            api.launches += 1
            payload = json.loads(body.decode())
            api.launch_bodies.append(payload)
            api.instances["abc123"] = api._instance("abc123", payload, "active")
            api.instances["abc123"]["ip"] = "198.51.100.10"
            raise AmbiguousLaunchError("timeout")
        return original(method, url, headers, body, timeout)

    clock = Clock()
    subject = LambdaClient(
        api_key="test-key",
        send=routing,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        min_interval=0,
        launch_interval=0,
    )
    created = subject.create_instance(request())
    assert created.id == "abc123"
    assert api.launches == 1


def test_unhealthy_instance_is_terminated_and_not_left_untracked():
    api = FakeAPI()
    api.get_script["abc123"] = ["unhealthy"]
    with pytest.raises(ProvisionError) as caught:
        client(api).create_instance(request())
    assert caught.value.instance_id == "abc123"
    assert api.terminations == [["abc123"]]


def test_same_name_without_managed_tag_refuses_to_launch():
    api = FakeAPI()
    api.instances["other"] = api._instance(
        "other",
        {"name": "demo", "region_name": "us-west-1", "instance_type_name": "gpu_1x_a10", "ssh_key_names": ["laptop"], "tags": []},
        "active",
    )
    with pytest.raises(InstanceLookupError):
        client(api).create_instance(request())
    assert api.launches == 0


def test_destroy_terminates_the_exact_instance_and_waits():
    api = FakeAPI()
    api.instances["abc123"] = api._instance(
        "abc123",
        {"name": "demo", "region_name": "us-west-1", "instance_type_name": "gpu_1x_a10", "ssh_key_names": ["laptop"], "tags": []},
        "active",
    )
    client(api).destroy_instance("abc123", timeout=10, poll_interval=1)
    assert api.terminations == [["abc123"]]
    assert api.instances["abc123"]["status"] == "terminated"


def test_destroy_missing_instance_is_success():
    api = FakeAPI()
    client(api).destroy_instance("missing")
    assert api.terminations == []


def test_get_not_found_uses_error_code():
    api = FakeAPI()
    with pytest.raises(NotFoundError) as caught:
        client(api).get_instance("missing")
    assert caught.value.code == "global/object-does-not-exist"
    assert caught.value.status == 404


def test_pagination_follows_page_token():
    api = FakeAPI()
    api.page_token = "next"
    api.instances["one"] = api._instance("one", {"name": "one", "tags": []}, "active")
    api.instances["two"] = api._instance("two", {"name": "two", "tags": []}, "active")
    # The fake returns only the first item when page_token is unset on the request,
    # then the full dict on the second call because page_token is in the path.
    # Both objects live in one dict, so slice [:1] is insertion-ordered.
    found = client(api).list_instances()
    assert {item.id for item in found} == {"one", "two"}


def test_request_spacing():
    api = FakeAPI()
    clock = Clock()
    subject = client(api, clock, min_interval=1)
    subject.list_regions()
    subject.list_regions()
    assert clock.sleeps == [1]


def test_invalid_hostname_does_not_call_the_api():
    api = FakeAPI()
    with pytest.raises(lambda_api.LambdaError):
        client(api).create_instance(request(hostname="NOT_VALID"))
    assert api.calls == []


def test_get_retries_rate_limit():
    api = FakeAPI()
    calls = {"n": 0}
    original = api.send

    def send(method, url, headers, body, timeout):
        path = url.split("/api/v1", 1)[1]
        if path.startswith("/regions") and calls["n"] == 0:
            calls["n"] += 1
            return 429, {"Retry-After": "2"}, json.dumps(
                {"error": {"code": "global/rate-limited", "message": "slow"}}
            ).encode()
        return original(method, url, headers, body, timeout)

    clock = Clock()
    subject = LambdaClient(
        api_key="test-key",
        send=send,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        min_interval=0,
        launch_interval=0,
    )
    assert subject.list_regions()[0]["name"] == "us-west-1"
    assert 2 in clock.sleeps


def test_ssl_context_loads_certifi_cas():
    stats = lambda_api._ssl_context().cert_store_stats()
    assert stats["x509_ca"] > 0


def test_cloud_init_does_not_install_kubernetes_or_open_the_api():
    text = (ROOT / "provisioning" / "cloud-init.yaml").read_text()
    assert text.startswith("#cloud-config\n")
    assert "\n  - docker\n" not in text
    assert "get.k3s.io" not in text
    assert "get.rke2.io" not in text
    assert "6443" not in text
    assert "https://lambdalabs-guest-agent.s3.us-west-2.amazonaws.com/scripts/install.sh" in text
    assert "systemctl is-active --quiet lambda-guest-agent.service" in text


def test_cli_help_does_not_require_an_api_key(capsys):
    with pytest.raises(SystemExit) as caught:
        lambda_api.main(["--help"])
    assert caught.value.code == 0


def test_update_instance_posts_name_and_tags():
    api = FakeAPI()
    api.instances["abc123"] = api._instance(
        "abc123",
        {"name": "demo", "tags": [{"key": "managed-by", "value": "gpu-kubernetes-platform"}]},
        "active",
    )
    updated = client(api).update_instance(
        "abc123",
        "demo-2",
        [lambda_api.Tag("managed-by", "gpu-kubernetes-platform"), lambda_api.Tag("resource-name", "demo-2")],
    )
    assert updated.name == "demo-2"
    assert any(call == ("POST", "/instances/abc123") for call in api.calls)


def test_bad_request_is_not_retried_as_success():
    api = FakeAPI()

    def send(method, url, headers, body, timeout):
        return 400, {}, json.dumps(
            {"error": {"code": "instance-operations/launch/insufficient-capacity", "message": "none"}}
        ).encode()

    subject = LambdaClient(api_key="test-key", send=send, sleep=lambda _seconds: None, monotonic=lambda: 0, min_interval=0, launch_interval=0, max_retries=3)
    with pytest.raises(LambdaAPIError) as caught:
        subject.launch_instance(request())
    assert caught.value.code == "instance-operations/launch/insufficient-capacity"


def _type_row(**overrides):
    row = {
        "name": "gpu_1x_a100_sxm4",
        "description": "1x A100 (40 GB SXM4)",
        "gpu_description": "NVIDIA A100-SXM4-40GB",
        "price_cents_per_hour": 199,
        "gpus": 1,
        "vcpus": 30,
        "memory_gib": 200,
        "regions_with_capacity_available": ["us-west-1"],
    }
    row.update(overrides)
    return row


def test_mig_candidates_keep_a_cheap_a100_40gb_with_capacity():
    rows = [
        _type_row(name="gpu_1x_a10", description="1x A10", gpu_description="A10", price_cents_per_hour=75),
        _type_row(name="gpu_1x_gh200", description="1x GH200", gpu_description="GH200 96GB", price_cents_per_hour=259),
        _type_row(name="gpu_2x_h100", description="2x H100", gpu_description="H100 80GB", gpus=2, price_cents_per_hour=958),
        _type_row(
            name="gpu_1x_a100_80",
            description="1x A100 (80 GB)",
            gpu_description="NVIDIA A100 80GB",
            price_cents_per_hour=199,
        ),
        _type_row(name="gpu_1x_a100_pcie", description="1x A100 (40 GB PCIe)", gpu_description="NVIDIA A100-PCIe-40GB", price_cents_per_hour=189),
        _type_row(regions_with_capacity_available=[]),
        _type_row(name="gpu_1x_a100_small", memory_gib=128, vcpus=16, price_cents_per_hour=150),
        _type_row(),
    ]
    chosen = lambda_api.a100_40gb_mig_candidates(rows)
    assert [row["name"] for row in chosen] == ["gpu_1x_a100_pcie", "gpu_1x_a100_sxm4"]
    match = lambda_api.require_mig_capacity(rows, "gpu_1x_a100_sxm4", "us-west-1")
    assert match["price_cents_per_hour"] == 199
    with pytest.raises(lambda_api.LambdaError):
        lambda_api.require_mig_capacity(rows, "gpu_1x_a10", "us-west-1")
    with pytest.raises(lambda_api.LambdaError):
        lambda_api.require_mig_capacity(rows, "gpu_1x_a100_sxm4", "us-east-1")


def test_mig_check_reads_instance_type_and_region_from_tfvars():
    text = 'region_name = "us-west-1"\ninstance_type_name = "gpu_1x_a100_sxm4"\n'
    assert lambda_api.read_tfvars_string(text, "region_name") == "us-west-1"
    with pytest.raises(lambda_api.LambdaError):
        lambda_api.read_tfvars_string('instance_type_name = "REPLACE_WITH_INSTANCE_TYPE"\n', "instance_type_name")
