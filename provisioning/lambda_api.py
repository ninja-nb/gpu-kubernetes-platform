"""Lambda Cloud API client.

Official reference: https://docs.lambda.com/api/cloud
Base URL: https://cloud.lambda.com/api/v1
Authentication: Authorization: Bearer $LAMBDA_API_KEY

This module is the preflight and test client. Terraform lifecycle goes through
the Go provider under terraform/provider. Launching an instance bills the
account. Nothing in the test suite calls the network.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import certifi
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

DEFAULT_BASE_URL = "https://cloud.lambda.com/api/v1"
# Cloudflare error 1010 rejects urllib's default User-Agent (Python-urllib/x.y).
USER_AGENT = "gpu-kubernetes-platform"
MANAGED_BY_TAG = "managed-by"
MANAGED_BY_VALUE = "gpu-kubernetes-platform"
RESOURCE_NAME_TAG = "resource-name"

HOSTNAME_RE = re.compile(r"^[a-z0-9][0-9a-z-]{0,62}$")
TAG_KEY_RE = re.compile(r"^[a-z][a-z0-9-:]+$")
MOUNT_RE = re.compile(r"^(/home|/lambda/nfs|/data)[//a-zA-Z0-9-]*$")

LAUNCH_FIELDS = frozenset(
    {
        "region_name",
        "instance_type_name",
        "ssh_key_names",
        "file_system_names",
        "file_system_mounts",
        "hostname",
        "name",
        "image",
        "user_data",
        "tags",
        "firewall_rulesets",
        "workspace_id",
    }
)

TERMINAL_STATUSES = frozenset({"terminated"})
FAILED_STATUSES = frozenset({"unhealthy", "preempted", "terminated"})
READY_STATUS = "active"


class LambdaError(Exception):
    """Base error for this client."""


class LambdaAPIError(LambdaError):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        suggestion: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.suggestion = suggestion
        self.request_id = request_id
        super().__init__(f"lambda api {status} {code}: {message}")


class NotFoundError(LambdaAPIError):
    pass


class LaunchInProgressError(LambdaError):
    pass


class AmbiguousLaunchError(LambdaError):
    """The launch request was sent and the response was lost."""


class InstanceLookupError(LambdaError):
    pass


class ProvisionError(LambdaError):
    def __init__(self, message: str, instance_id: str | None = None) -> None:
        self.instance_id = instance_id
        super().__init__(message)


@dataclass
class Tag:
    key: str
    value: str

    def as_dict(self) -> dict[str, str]:
        return {"key": self.key, "value": self.value}


@dataclass
class FilesystemMount:
    mount_point: str
    file_system_id: str

    def as_dict(self) -> dict[str, str]:
        return {"mount_point": self.mount_point, "file_system_id": self.file_system_id}


@dataclass
class Instance:
    id: str
    status: str
    name: str = ""
    ip: str = ""
    private_ip: str = ""
    ssh_key_names: list[str] = field(default_factory=list)
    file_system_names: list[str] = field(default_factory=list)
    file_system_mounts: list[FilesystemMount] = field(default_factory=list)
    region_name: str = ""
    instance_type_name: str = ""
    hostname: str = ""
    tags: list[Tag] = field(default_factory=list)
    price_cents_per_hour: int | None = None
    gpus: int | None = None
    storage_gib: int | None = None
    vcpus: int | None = None
    memory_gib: int | None = None
    image_id: str = ""
    image_family: str = ""
    firewall_ruleset_ids: list[str] = field(default_factory=list)

    def tag_map(self) -> dict[str, str]:
        return {tag.key: tag.value for tag in self.tags}


@dataclass
class LaunchRequest:
    region_name: str
    instance_type_name: str
    ssh_key_name: str
    name: str
    hostname: str = ""
    user_data: str = ""
    image_id: str = ""
    image_family: str = ""
    file_system_names: Sequence[str] = ()
    file_system_mounts: Sequence[FilesystemMount] = ()
    tags: Mapping[str, str] = field(default_factory=dict)
    firewall_ruleset_ids: Sequence[str] = ()
    workspace_id: str = ""
    wait_timeout: float = 900.0
    poll_interval: float = 5.0


SendFunc = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, Mapping[str, str], bytes]]


def _ssl_context() -> ssl.SSLContext:
    # python.org builds on macOS do not use the system trust store. certifi supplies the CA bundle.
    return ssl.create_default_context(cafile=certifi.where())


def _default_send(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            raw = response.read()
            status = getattr(response, "status", None) or response.getcode()
            return int(status), dict(response.headers.items()), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return int(exc.code), dict(exc.headers.items()), raw
    except (TimeoutError, urllib.error.URLError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, TimeoutError) or "timed out" in str(exc).lower():
            raise AmbiguousLaunchError(str(exc)) from exc
        raise LambdaError(str(exc)) from exc


class RateLimiter:
    def __init__(
        self,
        min_interval: float,
        launch_interval: float,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self.min_interval = min_interval
        self.launch_interval = launch_interval
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_request = 0.0
        self._next_launch = 0.0
        self.launch_in_flight = False

    def begin_launch(self) -> bool:
        with self._lock:
            if self.launch_in_flight:
                return False
            self.launch_in_flight = True
            return True

    def end_launch(self) -> None:
        with self._lock:
            self.launch_in_flight = False

    def acquire(self, kind: str = "request") -> None:
        with self._lock:
            now = self._monotonic()
            wait = self._next_request - now
            if kind == "launch":
                wait = max(wait, self._next_launch - now)
            if wait > 0:
                self._sleep(wait)
            now = self._monotonic()
            self._next_request = now + self.min_interval
            if kind == "launch":
                self._next_launch = now + self.launch_interval


class LambdaClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        send: SendFunc | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        min_interval: float = 1.0,
        launch_interval: float = 12.0,
        request_timeout: float = 60.0,
        max_retries: int = 5,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("LAMBDA_API_KEY", "")
        if not key:
            raise LambdaError("LAMBDA_API_KEY is required")
        self._api_key = key
        self.base_url = base_url.rstrip("/")
        self._send = send or _default_send
        self._sleep = sleep
        self._monotonic = monotonic
        self.request_timeout = request_timeout
        self.max_retries = max_retries
        self.limiter = RateLimiter(min_interval, launch_interval, monotonic, sleep)

    def __repr__(self) -> str:
        return f"LambdaClient(base_url={self.base_url!r})"

    def list_instance_types(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/instance-types")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise LambdaAPIError(200, "invalid-response", "instance-types data was not an object")
        rows: list[dict[str, Any]] = []
        for key, item in data.items():
            if not isinstance(item, dict):
                continue
            info = item.get("instance_type") or {}
            specs = info.get("specs") or {}
            regions = item.get("regions_with_capacity_available") or []
            rows.append(
                {
                    "name": info.get("name") or key,
                    "description": info.get("description", ""),
                    "gpu_description": info.get("gpu_description", ""),
                    "price_cents_per_hour": info.get("price_cents_per_hour"),
                    "gpus": specs.get("gpus"),
                    "vcpus": specs.get("vcpus"),
                    "memory_gib": specs.get("memory_gib"),
                    "storage_gib": specs.get("storage_gib"),
                    "architecture": info.get("architecture", ""),
                    "regions_with_capacity_available": [
                        region.get("name", "") for region in regions if isinstance(region, dict)
                    ],
                }
            )
        rows.sort(key=lambda row: row["name"])
        return rows

    def list_regions(self) -> list[dict[str, str]]:
        payload = self._request("GET", "/regions")
        data = payload.get("data")
        if not isinstance(data, list):
            raise LambdaAPIError(200, "invalid-response", "regions data was not a list")
        return [
            {"name": item.get("name", ""), "description": item.get("description", "")}
            for item in data
            if isinstance(item, dict)
        ]

    def list_ssh_keys(self) -> list[dict[str, str]]:
        payload = self._request("GET", "/ssh-keys")
        data = payload.get("data")
        if not isinstance(data, list):
            raise LambdaAPIError(200, "invalid-response", "ssh-keys data was not a list")
        return [
            {"id": item.get("id", ""), "name": item.get("name", ""), "public_key": item.get("public_key", "")}
            for item in data
            if isinstance(item, dict)
        ]

    def list_instances(self) -> list[Instance]:
        instances: list[Instance] = []
        path = "/instances"
        seen_tokens: set[str] = set()
        pages = 0
        while path:
            pages += 1
            if pages > 100:
                raise LambdaAPIError(200, "invalid-response", "instance list pagination exceeded 100 pages")
            payload = self._request("GET", path)
            data = payload.get("data")
            if not isinstance(data, list):
                raise LambdaAPIError(200, "invalid-response", "instances data was not a list")
            instances.extend(_parse_instance(item) for item in data if isinstance(item, dict))
            token = payload.get("page_token")
            if not token:
                break
            if not isinstance(token, str):
                break
            if token in seen_tokens:
                raise LambdaAPIError(200, "invalid-response", "repeated instance list page token")
            seen_tokens.add(token)
            path = "/instances?" + urllib.parse.urlencode({"page_token": token})
        return instances

    def get_instance(self, instance_id: str) -> Instance:
        try:
            payload = self._request("GET", f"/instances/{instance_id}")
        except NotFoundError:
            raise
        data = payload.get("data")
        if not isinstance(data, dict):
            raise LambdaAPIError(200, "invalid-response", "instance details were not an object")
        return _parse_instance(data)

    def launch_instance(self, request: LaunchRequest) -> str:
        """POST one launch. Does not retry and does not poll."""
        body = launch_body(request)
        self.limiter.acquire("launch")
        payload = self._request("POST", "/instance-operations/launch", body, retry=False)
        data = payload.get("data") or {}
        ids = data.get("instance_ids") if isinstance(data, dict) else None
        if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str) or not ids[0]:
            raise LambdaAPIError(200, "invalid-response", f"launch returned unexpected instance_ids: {ids!r}")
        return ids[0]

    def terminate_instances(self, instance_ids: Sequence[str]) -> list[str]:
        if not instance_ids:
            raise LambdaError("terminate requires at least one instance id")
        payload = self._request(
            "POST",
            "/instance-operations/terminate",
            {"instance_ids": list(instance_ids)},
        )
        data = payload.get("data") or {}
        terminated = data.get("terminated_instances") if isinstance(data, dict) else None
        if not isinstance(terminated, list):
            raise LambdaAPIError(200, "invalid-response", "terminate response missing terminated_instances")
        return [item.get("id", "") for item in terminated if isinstance(item, dict)]

    def update_instance(self, instance_id: str, name: str, tags: Sequence[Tag]) -> Instance:
        payload = self._request(
            "POST",
            f"/instances/{instance_id}",
            {"name": name, "tags": [tag.as_dict() for tag in tags]},
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise LambdaAPIError(200, "invalid-response", "update response was not an instance object")
        return _parse_instance(data)

    def wait_until_ready(self, instance_id: str, timeout: float, poll_interval: float) -> Instance:
        deadline = self._monotonic() + timeout
        while True:
            instance = self.get_instance(instance_id)
            if instance.status == READY_STATUS and instance.ip:
                return instance
            if instance.status in FAILED_STATUSES:
                raise ProvisionError(
                    f"instance {instance_id} entered status {instance.status}",
                    instance_id=instance_id,
                )
            if self._monotonic() >= deadline:
                raise ProvisionError(
                    f"timed out waiting for instance {instance_id} to become active with an IP "
                    f"(last status {instance.status or 'unknown'})",
                    instance_id=instance_id,
                )
            self._sleep(poll_interval)

    def create_instance(self, request: LaunchRequest) -> Instance:
        """Launch or adopt one managed instance, then wait until it has an IP.

        A launch HTTP call is not repeated while this client is still waiting
        on a launch. If the response is lost, the client looks up the name
        before sending another launch. If this call launched the instance and
        it never becomes ready, the client terminates that id.
        """
        validate_launch(request)
        existing = self._find_for_adopt(request.name)
        if existing is not None:
            return self.wait_until_ready(existing.id, request.wait_timeout, request.poll_interval)

        if not self.limiter.begin_launch():
            raise LaunchInProgressError(
                "a launch request is still in progress; not submitting another launch"
            )

        launched_id: str | None = None
        try:
            existing = self._find_for_adopt(request.name)
            if existing is not None:
                return self.wait_until_ready(existing.id, request.wait_timeout, request.poll_interval)
            launched_id = self._launch_with_recovery(request)
            return self.wait_until_ready(launched_id, request.wait_timeout, request.poll_interval)
        except Exception as exc:
            if launched_id:
                cleanup = self._cleanup(launched_id)
                raise ProvisionError(
                    f"provisioning instance {launched_id} failed: {exc}; cleanup: {cleanup}",
                    instance_id=launched_id,
                ) from exc
            raise
        finally:
            self.limiter.end_launch()

    def destroy_instance(self, instance_id: str, timeout: float = 600.0, poll_interval: float = 5.0) -> None:
        try:
            current = self.get_instance(instance_id)
        except NotFoundError:
            return
        if current.status == "terminated":
            return
        terminated = self.terminate_instances([instance_id])
        if instance_id not in terminated:
            raise ProvisionError(
                f"terminate response did not include instance {instance_id}",
                instance_id=instance_id,
            )
        deadline = self._monotonic() + timeout
        while True:
            try:
                current = self.get_instance(instance_id)
            except NotFoundError:
                return
            if current.status == "terminated":
                return
            if self._monotonic() >= deadline:
                raise ProvisionError(
                    f"timed out waiting for instance {instance_id} to terminate (last status {current.status})",
                    instance_id=instance_id,
                )
            self._sleep(poll_interval)

    def _launch_with_recovery(self, request: LaunchRequest) -> str:
        last_error: Exception | None = None
        for _ in range(self.max_retries):
            try:
                return self.launch_instance(request)
            except LambdaAPIError as exc:
                last_error = exc
                if exc.status != 429 and exc.status < 500:
                    raise
                if exc.status >= 500:
                    self._sleep(self.limiter.launch_interval)
                else:
                    self._sleep(_retry_delay(exc))
                found = self._find_for_adopt(request.name)
                if found is not None:
                    return found.id
            except AmbiguousLaunchError as exc:
                last_error = exc
                found = self._find_for_adopt(request.name)
                if found is not None:
                    return found.id
                self._sleep(self.limiter.launch_interval)
        raise ProvisionError(f"launch failed: {last_error}")

    def _cleanup(self, instance_id: str) -> str:
        try:
            self.destroy_instance(instance_id, timeout=120.0, poll_interval=0.01)
        except Exception as exc:  # cleanup must surface the id, not hide the original error
            return f"failed to terminate {instance_id}: {exc}"
        return f"terminated {instance_id}"

    def _find_for_adopt(self, name: str) -> Instance | None:
        matches = [item for item in self.list_instances() if item.name == name]
        live = [item for item in matches if item.status not in TERMINAL_STATUSES]
        if not live:
            return None
        if any(item.status == "terminating" for item in live):
            raise InstanceLookupError(
                f"instance named {name!r} is terminating; wait for it to finish before launching again"
            )
        managed = [item for item in live if item.tag_map().get(MANAGED_BY_TAG) == MANAGED_BY_VALUE]
        unmanaged = [item for item in live if item not in managed]
        if unmanaged:
            ids = ", ".join(item.id for item in unmanaged)
            raise InstanceLookupError(
                f"instance named {name!r} already exists without tag {MANAGED_BY_TAG}={MANAGED_BY_VALUE} "
                f"(ids: {ids}). Refusing to launch a duplicate."
            )
        if len(managed) > 1:
            ids = ", ".join(item.id for item in managed)
            raise InstanceLookupError(f"multiple managed instances named {name!r}: {ids}")
        return managed[0]

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        retry: bool = True,
    ) -> dict[str, Any]:
        if method != "POST" or path != "/instance-operations/launch":
            self.limiter.acquire("request")
        url = self.base_url + path
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": USER_AGENT,
        }
        if encoded is not None:
            headers["Content-Type"] = "application/json"
        attempts = self.max_retries if retry else 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            status, response_headers, raw = self._send(method, url, headers, encoded, self.request_timeout)
            if status == 429 and retry and attempt + 1 < attempts:
                last_error = _error_from_body(status, raw)
                self._sleep(_retry_after(response_headers, last_error))
                self.limiter.acquire("request")
                continue
            if status >= 500 and retry and attempt + 1 < attempts:
                last_error = _error_from_body(status, raw)
                self._sleep(min(2**attempt, 30))
                self.limiter.acquire("request")
                continue
            if status >= 400:
                raise _error_from_body(status, raw)
            if not raw:
                return {}
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise LambdaAPIError(status, "invalid-response", "response was not json") from exc
            if not isinstance(payload, dict):
                raise LambdaAPIError(status, "invalid-response", "response json was not an object")
            return payload
        raise last_error or LambdaError("request failed")


def managed_tags(name: str, user_tags: Mapping[str, str]) -> list[Tag]:
    merged = dict(user_tags)
    conflict = {
        key: value
        for key, value in merged.items()
        if key in {MANAGED_BY_TAG, RESOURCE_NAME_TAG} and value not in {MANAGED_BY_VALUE, name}
    }
    if MANAGED_BY_TAG in merged and merged[MANAGED_BY_TAG] != MANAGED_BY_VALUE:
        conflict[MANAGED_BY_TAG] = merged[MANAGED_BY_TAG]
    if RESOURCE_NAME_TAG in merged and merged[RESOURCE_NAME_TAG] != name:
        conflict[RESOURCE_NAME_TAG] = merged[RESOURCE_NAME_TAG]
    if conflict:
        raise LambdaError(f"tags reserved by the provider cannot be overridden: {sorted(conflict)}")
    merged[MANAGED_BY_TAG] = MANAGED_BY_VALUE
    merged[RESOURCE_NAME_TAG] = name
    return [Tag(key, value) for key, value in sorted(merged.items())]


def validate_launch(request: LaunchRequest) -> None:
    if not request.region_name:
        raise LambdaError("region_name is required")
    if not request.instance_type_name:
        raise LambdaError("instance_type_name is required")
    if not request.ssh_key_name:
        raise LambdaError("ssh_key_name is required")
    if not request.name or len(request.name) > 64:
        raise LambdaError("name must be 1 to 64 characters")
    if request.hostname and not HOSTNAME_RE.match(request.hostname):
        raise LambdaError("hostname must match ^[a-z0-9][0-9a-z-]{0,62}$")
    if request.image_id and request.image_family:
        raise LambdaError("set image_id or image_family, not both")
    if len(request.user_data.encode("utf-8")) > 1_000_000:
        raise LambdaError("user_data exceeds 1MB")
    for mount in request.file_system_mounts:
        if not MOUNT_RE.match(mount.mount_point):
            raise LambdaError(f"mount_point is not allowed by the Lambda API: {mount.mount_point}")
        if not mount.file_system_id:
            raise LambdaError("file_system_id is required for a filesystem mount")
    for key, value in request.tags.items():
        if key.startswith("lambda-ai-") or not TAG_KEY_RE.match(key) or len(key) > 55:
            raise LambdaError(f"invalid tag key {key!r}")
        if len(value) > 128:
            raise LambdaError(f"tag {key!r} value exceeds 128 characters")
    managed_tags(request.name, request.tags)


def launch_body(request: LaunchRequest) -> dict[str, Any]:
    validate_launch(request)
    body: dict[str, Any] = {
        "region_name": request.region_name,
        "instance_type_name": request.instance_type_name,
        "ssh_key_names": [request.ssh_key_name],
        "name": request.name,
        "tags": [tag.as_dict() for tag in managed_tags(request.name, request.tags)],
    }
    if request.hostname:
        body["hostname"] = request.hostname
    if request.user_data:
        body["user_data"] = request.user_data
    if request.image_id:
        body["image"] = {"id": request.image_id}
    elif request.image_family:
        body["image"] = {"family": request.image_family}
    if request.file_system_names:
        body["file_system_names"] = list(request.file_system_names)
    if request.file_system_mounts:
        body["file_system_mounts"] = [mount.as_dict() for mount in request.file_system_mounts]
    if request.firewall_ruleset_ids:
        body["firewall_rulesets"] = [{"id": item} for item in request.firewall_ruleset_ids]
    if request.workspace_id:
        body["workspace_id"] = request.workspace_id
    unknown = set(body) - LAUNCH_FIELDS
    if unknown:
        raise LambdaError(f"refusing to send undocumented launch fields: {sorted(unknown)}")
    if len(body["ssh_key_names"]) != 1:
        raise LambdaError("the Lambda API requires exactly one ssh key name")
    return body


def _parse_instance(item: dict[str, Any]) -> Instance:
    region = item.get("region") or {}
    instance_type = item.get("instance_type") or {}
    specs = instance_type.get("specs") or {}
    image = item.get("image") or {}
    mounts = []
    for mount in item.get("file_system_mounts") or []:
        if isinstance(mount, dict):
            mounts.append(
                FilesystemMount(
                    mount_point=mount.get("mount_point", ""),
                    file_system_id=mount.get("file_system_id", ""),
                )
            )
    tags = []
    for tag in item.get("tags") or []:
        if isinstance(tag, dict) and "key" in tag:
            tags.append(Tag(str(tag.get("key", "")), str(tag.get("value", ""))))
    rulesets = []
    for ruleset in item.get("firewall_rulesets") or []:
        if isinstance(ruleset, dict) and ruleset.get("id"):
            rulesets.append(str(ruleset["id"]))
    return Instance(
        id=str(item.get("id", "")),
        status=str(item.get("status", "")),
        name=str(item.get("name") or ""),
        ip=str(item.get("ip") or ""),
        private_ip=str(item.get("private_ip") or ""),
        ssh_key_names=list(item.get("ssh_key_names") or []),
        file_system_names=list(item.get("file_system_names") or []),
        file_system_mounts=mounts,
        region_name=str(region.get("name") or ""),
        instance_type_name=str(instance_type.get("name") or ""),
        hostname=str(item.get("hostname") or ""),
        tags=tags,
        price_cents_per_hour=instance_type.get("price_cents_per_hour"),
        gpus=specs.get("gpus"),
        storage_gib=specs.get("storage_gib"),
        vcpus=specs.get("vcpus"),
        memory_gib=specs.get("memory_gib"),
        image_id=str(image.get("id") or ""),
        image_family=str(image.get("family") or ""),
        firewall_ruleset_ids=rulesets,
    )


def _error_from_body(status: int, raw: bytes) -> LambdaAPIError:
    code = "http-error"
    message = raw.decode("utf-8", errors="replace")[:500] or "request failed"
    suggestion = None
    request_id = None
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except json.JSONDecodeError:
        payload = {}
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        error = payload["error"]
        code = str(error.get("code") or code)
        message = str(error.get("message") or message)
        suggestion = error.get("suggestion")
        request_id = error.get("request_id")
    error_type = NotFoundError if status == 404 else LambdaAPIError
    return error_type(status, code, message, suggestion, request_id)


def _retry_delay(error: LambdaAPIError) -> float:
    return 12.0 if error.code == "global/rate-limited" else 1.0


def _retry_after(headers: Mapping[str, str], error: Exception) -> float:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                return max(float(value), 0.0)
            except ValueError:
                break
    if isinstance(error, LambdaAPIError):
        return _retry_delay(error)
    return 1.0


def _public_dict(instance: Instance) -> dict[str, Any]:
    return {
        "id": instance.id,
        "name": instance.name,
        "status": instance.status,
        "ip": instance.ip,
        "private_ip": instance.private_ip,
        "region_name": instance.region_name,
        "instance_type_name": instance.instance_type_name,
        "hostname": instance.hostname,
        "ssh_key_names": instance.ssh_key_names,
        "gpus": instance.gpus,
        "vcpus": instance.vcpus,
        "memory_gib": instance.memory_gib,
        "storage_gib": instance.storage_gib,
        "price_cents_per_hour": instance.price_cents_per_hour,
        "image_id": instance.image_id,
        "image_family": instance.image_family,
        "tags": [tag.as_dict() for tag in instance.tags],
        "file_system_names": instance.file_system_names,
        "firewall_ruleset_ids": instance.firewall_ruleset_ids,
    }


# Three team jobs each request 8 CPU and 32Gi. These floors leave room for K3s.
A100_MIG_MIN_VCPUS = 26
A100_MIG_MIN_MEMORY_GIB = 160
_A100_40GB_RE = re.compile(r"40\s*gb")
_A100_80GB_RE = re.compile(r"80\s*gb")
_A100_NAME_RE = re.compile(r"\ba100\b")
_EXCLUDED_GPU_RE = re.compile(r"\b(?:h100|gh200|a10)\b")


def _mig_text(row: Mapping[str, Any]) -> str:
    return " ".join(str(row.get(key) or "") for key in ("name", "description", "gpu_description")).lower()


def _is_a100_40gb_mig_row(row: Mapping[str, Any]) -> bool:
    if row.get("gpus") != 1:
        return False
    text = _mig_text(row)
    if _EXCLUDED_GPU_RE.search(text) or not _A100_NAME_RE.search(text):
        return False
    if not _A100_40GB_RE.search(text) or _A100_80GB_RE.search(text):
        return False
    vcpus = row.get("vcpus")
    memory = row.get("memory_gib")
    if isinstance(vcpus, bool) or not isinstance(vcpus, int) or vcpus < A100_MIG_MIN_VCPUS:
        return False
    if isinstance(memory, bool) or not isinstance(memory, int) or memory < A100_MIG_MIN_MEMORY_GIB:
        return False
    regions = row.get("regions_with_capacity_available") or []
    return any(isinstance(region, str) and region for region in regions)


def a100_40gb_mig_candidates(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """1× A100 40 GB rows that have capacity and can run three slice jobs at once."""
    chosen = [dict(row) for row in rows if _is_a100_40gb_mig_row(row)]

    def sort_key(row: Mapping[str, Any]) -> tuple[int, str]:
        price = row.get("price_cents_per_hour")
        if isinstance(price, bool) or not isinstance(price, int):
            price = 10**9
        return price, str(row.get("name") or "")

    chosen.sort(key=sort_key)
    return chosen


def read_tfvars_string(text: str, name: str) -> str:
    match = re.search(rf'(?m)^\s*{re.escape(name)}\s*=\s*"([^"]*)"\s*$', text)
    if match is None or not match.group(1) or match.group(1).startswith("REPLACE_"):
        raise LambdaError(f"{name} is missing from terraform.tfvars")
    return match.group(1)


def require_mig_capacity(rows: Sequence[Mapping[str, Any]], instance_type: str, region: str) -> dict[str, Any]:
    matches = [
        row
        for row in a100_40gb_mig_candidates(rows)
        if row.get("name") == instance_type and region in (row.get("regions_with_capacity_available") or [])
    ]
    if not matches:
        raise LambdaError(
            f"{instance_type} in {region} is not a 1x A100 40 GB with capacity. "
            "List candidates with: python provisioning/lambda_api.py mig-capacity"
        )
    return matches[0]


def _print_json(data: Any) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def _client_from_args(args: argparse.Namespace) -> LambdaClient:
    return LambdaClient(api_key=args.api_key, base_url=args.base_url)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lambda Cloud API helper. Reads LAMBDA_API_KEY.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--api-key", default=None, help="Overrides LAMBDA_API_KEY. Prefer the environment variable.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("instance-types", help="List instance types, prices, and regions with capacity")
    sub.add_parser("mig-capacity", help="List 1x A100 40 GB types that have capacity for the MIG proof")
    mig_check = sub.add_parser("mig-check", help="Exit 0 when terraform.tfvars names a 1x A100 40 GB with capacity")
    mig_check.add_argument("--tfvars", required=True, help="Path to terraform.tfvars")
    sub.add_parser("regions", help="List regions")
    sub.add_parser("ssh-keys", help="List SSH key names")
    sub.add_parser("instances", help="List instances")

    get_parser = sub.add_parser("get", help="Get one instance")
    get_parser.add_argument("instance_id")

    launch = sub.add_parser("launch", help="Launch one billed instance and wait until it has an IP")
    launch.add_argument("--region", required=True)
    launch.add_argument("--instance-type", required=True)
    launch.add_argument("--ssh-key-name", required=True)
    launch.add_argument("--name", required=True)
    launch.add_argument("--hostname", default="")
    launch.add_argument("--user-data-file", default="")
    launch.add_argument("--image-id", default="")
    launch.add_argument("--image-family", default="")

    terminate = sub.add_parser("terminate", help="Terminate one instance and wait until it is terminated")
    terminate.add_argument("instance_id")

    wait = sub.add_parser("wait", help="Poll an existing instance until it is active and has an IP")
    wait.add_argument("instance_id")
    wait.add_argument("--timeout", type=float, default=900.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        client = _client_from_args(args)
        if args.command == "instance-types":
            _print_json(client.list_instance_types())
        elif args.command == "mig-capacity":
            rows = a100_40gb_mig_candidates(client.list_instance_types())
            if not rows:
                raise LambdaError("no 1x A100 40 GB type has capacity")
            _print_json(rows)
        elif args.command == "mig-check":
            with open(args.tfvars, encoding="utf-8") as handle:
                tfvars = handle.read()
            instance_type = read_tfvars_string(tfvars, "instance_type_name")
            region = read_tfvars_string(tfvars, "region_name")
            chosen = require_mig_capacity(client.list_instance_types(), instance_type, region)
            _print_json(chosen)
        elif args.command == "regions":
            _print_json(client.list_regions())
        elif args.command == "ssh-keys":
            keys = client.list_ssh_keys()
            _print_json([{"id": item["id"], "name": item["name"]} for item in keys])
        elif args.command == "instances":
            _print_json([_public_dict(instance) for instance in client.list_instances()])
        elif args.command == "get":
            _print_json(_public_dict(client.get_instance(args.instance_id)))
        elif args.command == "launch":
            print("This command launches a billed Lambda Cloud instance.", file=sys.stderr)
            user_data = ""
            if args.user_data_file:
                with open(args.user_data_file, encoding="utf-8") as handle:
                    user_data = handle.read()
            request = LaunchRequest(
                region_name=args.region,
                instance_type_name=args.instance_type,
                ssh_key_name=args.ssh_key_name,
                name=args.name,
                hostname=args.hostname,
                user_data=user_data,
                image_id=args.image_id,
                image_family=args.image_family,
            )
            instance = client.create_instance(request)
            _print_json({"id": instance.id, "ip": instance.ip, "status": instance.status})
        elif args.command == "terminate":
            print(f"This command terminates Lambda instance {args.instance_id}.", file=sys.stderr)
            client.destroy_instance(args.instance_id)
            _print_json({"id": args.instance_id, "status": "terminated"})
        elif args.command == "wait":
            instance = client.wait_until_ready(args.instance_id, args.timeout, 5.0)
            _print_json({"id": instance.id, "ip": instance.ip, "status": instance.status})
        else:
            parser.error(f"unknown command {args.command}")
    except LambdaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
