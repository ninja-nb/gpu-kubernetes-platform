// Package client talks to the Lambda Cloud REST API.
//
// Reference: https://docs.lambda.com/api/cloud
// Base URL: https://cloud.lambda.com/api/v1
// Auth: Authorization: Bearer <api key>
package client

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	DefaultBaseURL    = "https://cloud.lambda.com/api/v1"
	ManagedByTag      = "managed-by"
	ManagedByValue    = "gpu-kubernetes-platform"
	ResourceNameTag   = "resource-name"
	defaultMinGap     = time.Second
	defaultLaunchGap  = 12 * time.Second
	defaultHTTPTimout = 60 * time.Second
)

var (
	hostnamePattern = regexp.MustCompile(`^[a-z0-9][0-9a-z-]{0,62}$`)
	tagKeyPattern   = regexp.MustCompile(`^[a-z][a-z0-9-:]+$`)
	mountPattern    = regexp.MustCompile(`^(/home|/lambda/nfs|/data)[//a-zA-Z0-9-]*$`)
	launchFields    = map[string]bool{
		"region_name": true, "instance_type_name": true, "ssh_key_names": true,
		"file_system_names": true, "file_system_mounts": true, "hostname": true,
		"name": true, "image": true, "user_data": true, "tags": true,
		"firewall_rulesets": true, "workspace_id": true,
	}
)

var (
	ErrNotFound         = errors.New("instance not found")
	ErrLaunchInProgress = errors.New("a launch request is still in progress")
	ErrAmbiguousLaunch  = errors.New("launch response was ambiguous")
)

// APIError is a Lambda error envelope. Callers should branch on Code, not Message.
type APIError struct {
	Status     int
	Code       string
	Message    string
	Suggestion string
	RequestID  string
}

func (e *APIError) Error() string {
	return fmt.Sprintf("lambda api %d %s: %s", e.Status, e.Code, e.Message)
}

// ProvisionError is returned when an instance was launched and did not become ready.
type ProvisionError struct {
	InstanceID string
	Err        error
}

func (e *ProvisionError) Error() string {
	if e.InstanceID == "" {
		return e.Err.Error()
	}
	return fmt.Sprintf("instance %s: %s", e.InstanceID, e.Err.Error())
}

func (e *ProvisionError) Unwrap() error { return e.Err }

type Tag struct {
	Key   string `json:"key"`
	Value string `json:"value"`
}

type FilesystemMount struct {
	MountPoint   string `json:"mount_point"`
	FileSystemID string `json:"file_system_id"`
}

type Instance struct {
	ID                 string
	Name               string
	Status             string
	IP                 string
	PrivateIP          string
	SSHKeyNames        []string
	FileSystemNames    []string
	FileSystemMounts   []FilesystemMount
	RegionName         string
	InstanceTypeName   string
	Hostname           string
	Tags               []Tag
	PriceCentsPerHour  int
	GPUs               int
	StorageGiB         int
	VCPUs              int
	MemoryGiB          int
	ImageID            string
	ImageFamily        string
	FirewallRulesetIDs []string
}

func (i Instance) TagMap() map[string]string {
	out := make(map[string]string, len(i.Tags))
	for _, tag := range i.Tags {
		out[tag.Key] = tag.Value
	}
	return out
}

type InstanceType struct {
	Name                         string
	Description                  string
	GPUDescription               string
	PriceCentsPerHour            int
	GPUs                         int
	VCPUs                        int
	MemoryGiB                    int
	StorageGiB                   int
	Architecture                 string
	RegionsWithCapacityAvailable []string
}

type Region struct {
	Name        string
	Description string
}

type SSHKey struct {
	ID        string
	Name      string
	PublicKey string
}

type LaunchRequest struct {
	RegionName         string
	InstanceTypeName   string
	SSHKeyName         string
	Name               string
	Hostname           string
	UserData           string
	ImageID            string
	ImageFamily        string
	FileSystemNames    []string
	FileSystemMounts   []FilesystemMount
	Tags               map[string]string
	FirewallRulesetIDs []string
	WorkspaceID        string
	WaitTimeout        time.Duration
	PollInterval       time.Duration
}

// Client is safe for concurrent reads. CreateInstance refuses a second launch
// while one launch from this client is still in progress.
type Client struct {
	BaseURL        string
	APIKey         string
	HTTP           *http.Client
	MinInterval    time.Duration
	LaunchInterval time.Duration
	MaxRetries     int
	Now            func() time.Time
	Sleep          func(context.Context, time.Duration) error

	mu           sync.Mutex
	nextRequest  time.Time
	nextLaunch   time.Time
	launchActive bool
}

func New(baseURL, apiKey string) (*Client, error) {
	if apiKey == "" {
		return nil, errors.New("LAMBDA_API_KEY is required")
	}
	if baseURL == "" {
		baseURL = DefaultBaseURL
	}
	return &Client{
		BaseURL:        strings.TrimRight(baseURL, "/"),
		APIKey:         apiKey,
		HTTP:           &http.Client{Timeout: defaultHTTPTimout},
		MinInterval:    defaultMinGap,
		LaunchInterval: defaultLaunchGap,
		MaxRetries:     5,
		Now:            time.Now,
		Sleep:          sleepContext,
	}, nil
}

func (c *Client) ListInstanceTypes(ctx context.Context) ([]InstanceType, error) {
	payload, err := c.request(ctx, http.MethodGet, "/instance-types", nil, true, false)
	if err != nil {
		return nil, err
	}
	raw, ok := payload["data"].(map[string]any)
	if !ok {
		return nil, errors.New("instance-types data was not an object")
	}
	var rows []InstanceType
	for key, value := range raw {
		item, ok := value.(map[string]any)
		if !ok {
			continue
		}
		info, _ := item["instance_type"].(map[string]any)
		specs, _ := info["specs"].(map[string]any)
		var regions []string
		for _, region := range asSlice(item["regions_with_capacity_available"]) {
			if obj, ok := region.(map[string]any); ok {
				regions = append(regions, asString(obj["name"]))
			}
		}
		sort.Strings(regions)
		name := asString(info["name"])
		if name == "" {
			name = key
		}
		rows = append(rows, InstanceType{
			Name: name, Description: asString(info["description"]),
			GPUDescription:    asString(info["gpu_description"]),
			PriceCentsPerHour: asInt(info["price_cents_per_hour"]),
			GPUs:              asInt(specs["gpus"]), VCPUs: asInt(specs["vcpus"]),
			MemoryGiB: asInt(specs["memory_gib"]), StorageGiB: asInt(specs["storage_gib"]),
			Architecture:                 asString(info["architecture"]),
			RegionsWithCapacityAvailable: regions,
		})
	}
	sort.Slice(rows, func(i, j int) bool { return rows[i].Name < rows[j].Name })
	return rows, nil
}

func (c *Client) ListRegions(ctx context.Context) ([]Region, error) {
	payload, err := c.request(ctx, http.MethodGet, "/regions", nil, true, false)
	if err != nil {
		return nil, err
	}
	var regions []Region
	for _, item := range asSlice(payload["data"]) {
		obj, ok := item.(map[string]any)
		if !ok {
			continue
		}
		regions = append(regions, Region{Name: asString(obj["name"]), Description: asString(obj["description"])})
	}
	return regions, nil
}

func (c *Client) ListSSHKeys(ctx context.Context) ([]SSHKey, error) {
	payload, err := c.request(ctx, http.MethodGet, "/ssh-keys", nil, true, false)
	if err != nil {
		return nil, err
	}
	var keys []SSHKey
	for _, item := range asSlice(payload["data"]) {
		obj, ok := item.(map[string]any)
		if !ok {
			continue
		}
		keys = append(keys, SSHKey{ID: asString(obj["id"]), Name: asString(obj["name"]), PublicKey: asString(obj["public_key"])})
	}
	return keys, nil
}

func (c *Client) ListInstances(ctx context.Context) ([]Instance, error) {
	var all []Instance
	path := "/instances"
	seen := map[string]bool{}
	for page := 0; path != ""; page++ {
		if page > 100 {
			return nil, errors.New("instance list pagination exceeded 100 pages")
		}
		payload, err := c.request(ctx, http.MethodGet, path, nil, true, false)
		if err != nil {
			return nil, err
		}
		for _, item := range asSlice(payload["data"]) {
			obj, ok := item.(map[string]any)
			if !ok {
				continue
			}
			all = append(all, parseInstance(obj))
		}
		token := asString(payload["page_token"])
		if token == "" {
			break
		}
		if seen[token] {
			return nil, errors.New("repeated instance list page token")
		}
		seen[token] = true
		path = "/instances?" + url.Values{"page_token": {token}}.Encode()
	}
	return all, nil
}

func (c *Client) GetInstance(ctx context.Context, id string) (*Instance, error) {
	payload, err := c.request(ctx, http.MethodGet, "/instances/"+url.PathEscape(id), nil, true, false)
	if err != nil {
		return nil, err
	}
	obj, ok := payload["data"].(map[string]any)
	if !ok {
		return nil, errors.New("instance details were not an object")
	}
	instance := parseInstance(obj)
	return &instance, nil
}

// LaunchInstance sends one launch request. It does not poll and it does not retry.
func (c *Client) LaunchInstance(ctx context.Context, req LaunchRequest) (string, error) {
	body, err := LaunchBody(req)
	if err != nil {
		return "", err
	}
	if err := c.acquire(ctx, true); err != nil {
		return "", err
	}
	payload, err := c.request(ctx, http.MethodPost, "/instance-operations/launch", body, false, true)
	if err != nil {
		return "", err
	}
	data, _ := payload["data"].(map[string]any)
	ids := asSlice(data["instance_ids"])
	if len(ids) != 1 {
		return "", fmt.Errorf("launch returned unexpected instance_ids: %v", ids)
	}
	id := asString(ids[0])
	if id == "" {
		return "", errors.New("launch returned an empty instance id")
	}
	return id, nil
}

func (c *Client) TerminateInstances(ctx context.Context, ids []string) ([]string, error) {
	if len(ids) == 0 {
		return nil, errors.New("terminate requires at least one instance id")
	}
	payload, err := c.request(ctx, http.MethodPost, "/instance-operations/terminate", map[string]any{
		"instance_ids": ids,
	}, true, false)
	if err != nil {
		return nil, err
	}
	data, _ := payload["data"].(map[string]any)
	var terminated []string
	for _, item := range asSlice(data["terminated_instances"]) {
		obj, ok := item.(map[string]any)
		if !ok {
			continue
		}
		terminated = append(terminated, asString(obj["id"]))
	}
	if terminated == nil {
		return nil, errors.New("terminate response missing terminated_instances")
	}
	return terminated, nil
}

func (c *Client) UpdateInstance(ctx context.Context, id, name string, tags []Tag) (*Instance, error) {
	payload, err := c.request(ctx, http.MethodPost, "/instances/"+url.PathEscape(id), map[string]any{
		"name": name,
		"tags": tags,
	}, true, false)
	if err != nil {
		return nil, err
	}
	obj, ok := payload["data"].(map[string]any)
	if !ok {
		return nil, errors.New("update response was not an instance object")
	}
	instance := parseInstance(obj)
	return &instance, nil
}

func (c *Client) WaitUntilReady(ctx context.Context, id string, timeout, poll time.Duration) (*Instance, error) {
	if poll <= 0 {
		poll = 5 * time.Second
	}
	deadline := c.Now().Add(timeout)
	for {
		instance, err := c.GetInstance(ctx, id)
		if err != nil {
			return nil, err
		}
		if instance.Status == "active" && instance.IP != "" {
			return instance, nil
		}
		if instance.Status == "unhealthy" || instance.Status == "preempted" || instance.Status == "terminated" {
			return nil, &ProvisionError{InstanceID: id, Err: fmt.Errorf("entered status %s", instance.Status)}
		}
		if !c.Now().Before(deadline) {
			return nil, &ProvisionError{InstanceID: id, Err: fmt.Errorf("timed out waiting for an IP (last status %s)", instance.Status)}
		}
		if err := c.Sleep(ctx, poll); err != nil {
			return nil, &ProvisionError{InstanceID: id, Err: err}
		}
	}
}

// CreateInstance launches one instance, or adopts the managed instance with the
// same name. It does not send a second launch while a launch is in progress.
// If this call launched the instance and the instance does not become ready,
// it terminates that instance id.
func (c *Client) CreateInstance(ctx context.Context, req LaunchRequest) (*Instance, error) {
	if err := ValidateLaunch(req); err != nil {
		return nil, err
	}
	existing, err := c.findForAdopt(ctx, req.Name)
	if err != nil {
		return nil, err
	}
	if existing != nil {
		return c.WaitUntilReady(ctx, existing.ID, durationOr(req.WaitTimeout, 15*time.Minute), durationOr(req.PollInterval, 5*time.Second))
	}
	if !c.beginLaunch() {
		return nil, ErrLaunchInProgress
	}
	defer c.endLaunch()

	existing, err = c.findForAdopt(ctx, req.Name)
	if err != nil {
		return nil, err
	}
	if existing != nil {
		return c.WaitUntilReady(ctx, existing.ID, durationOr(req.WaitTimeout, 15*time.Minute), durationOr(req.PollInterval, 5*time.Second))
	}
	id, err := c.launchWithRecovery(ctx, req)
	if err != nil {
		return nil, err
	}
	ready, waitErr := c.WaitUntilReady(ctx, id, durationOr(req.WaitTimeout, 15*time.Minute), durationOr(req.PollInterval, 5*time.Second))
	if waitErr != nil {
		cleanup := c.cleanup(ctx, id)
		return nil, &ProvisionError{InstanceID: id, Err: fmt.Errorf("%w; cleanup: %s", waitErr, cleanup)}
	}
	return ready, nil
}

// DestroyInstance terminates the exact instance id and waits until it is gone.
func (c *Client) DestroyInstance(ctx context.Context, id string, timeout, poll time.Duration) error {
	current, err := c.GetInstance(ctx, id)
	if errors.Is(err, ErrNotFound) {
		return nil
	}
	if err != nil {
		return err
	}
	if current.Status == "terminated" {
		return nil
	}
	terminated, err := c.TerminateInstances(ctx, []string{id})
	if err != nil {
		return err
	}
	found := false
	for _, item := range terminated {
		if item == id {
			found = true
		}
	}
	if !found {
		return &ProvisionError{InstanceID: id, Err: errors.New("terminate response did not include the instance id")}
	}
	if poll <= 0 {
		poll = 5 * time.Second
	}
	deadline := c.Now().Add(durationOr(timeout, 10*time.Minute))
	for {
		current, err = c.GetInstance(ctx, id)
		if errors.Is(err, ErrNotFound) {
			return nil
		}
		if err != nil {
			return err
		}
		if current.Status == "terminated" {
			return nil
		}
		if !c.Now().Before(deadline) {
			return &ProvisionError{InstanceID: id, Err: fmt.Errorf("timed out waiting for termination (last status %s)", current.Status)}
		}
		if err := c.Sleep(ctx, poll); err != nil {
			return err
		}
	}
}

func (c *Client) launchWithRecovery(ctx context.Context, req LaunchRequest) (string, error) {
	var last error
	attempts := c.MaxRetries
	if attempts < 1 {
		attempts = 1
	}
	for attempt := 0; attempt < attempts; attempt++ {
		id, err := c.LaunchInstance(ctx, req)
		if err == nil {
			return id, nil
		}
		last = err
		var apiErr *APIError
		ambiguous := errors.Is(err, ErrAmbiguousLaunch) || isTimeout(err)
		if errors.As(err, &apiErr) && (apiErr.Status == http.StatusTooManyRequests || apiErr.Status >= 500) {
			ambiguous = true
		}
		if !ambiguous {
			return "", err
		}
		delay := c.LaunchInterval
		if errors.As(err, &apiErr) && apiErr.Status == http.StatusTooManyRequests {
			delay = retryDelay(apiErr, c.LaunchInterval)
		}
		if sleepErr := c.Sleep(ctx, delay); sleepErr != nil {
			return "", sleepErr
		}
		found, findErr := c.findForAdopt(ctx, req.Name)
		if findErr != nil {
			return "", findErr
		}
		if found != nil {
			return found.ID, nil
		}
	}
	return "", fmt.Errorf("launch failed: %w", last)
}

func (c *Client) cleanup(ctx context.Context, id string) string {
	cleanupCtx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	if err := c.DestroyInstance(cleanupCtx, id, 2*time.Minute, 10*time.Millisecond); err != nil {
		return fmt.Sprintf("failed to terminate %s: %v", id, err)
	}
	return "terminated " + id
}

func (c *Client) findForAdopt(ctx context.Context, name string) (*Instance, error) {
	instances, err := c.ListInstances(ctx)
	if err != nil {
		return nil, err
	}
	var live []Instance
	for _, item := range instances {
		if item.Name == name && item.Status != "terminated" {
			live = append(live, item)
		}
	}
	if len(live) == 0 {
		return nil, nil
	}
	for _, item := range live {
		if item.Status == "terminating" {
			return nil, fmt.Errorf("instance named %q is terminating; wait for it to finish before launching again", name)
		}
	}
	var managed, unmanaged []Instance
	for _, item := range live {
		if item.TagMap()[ManagedByTag] == ManagedByValue {
			managed = append(managed, item)
		} else {
			unmanaged = append(unmanaged, item)
		}
	}
	if len(unmanaged) > 0 {
		ids := make([]string, len(unmanaged))
		for i, item := range unmanaged {
			ids[i] = item.ID
		}
		return nil, fmt.Errorf("instance named %q already exists without tag %s=%s (ids: %s); refusing to launch a duplicate", name, ManagedByTag, ManagedByValue, strings.Join(ids, ", "))
	}
	if len(managed) > 1 {
		ids := make([]string, len(managed))
		for i, item := range managed {
			ids[i] = item.ID
		}
		return nil, fmt.Errorf("multiple managed instances named %q: %s", name, strings.Join(ids, ", "))
	}
	return &managed[0], nil
}

func (c *Client) request(ctx context.Context, method, path string, body map[string]any, retry, launch bool) (map[string]any, error) {
	if !launch {
		if err := c.acquire(ctx, false); err != nil {
			return nil, err
		}
	}
	var encoded []byte
	if body != nil {
		var err error
		encoded, err = json.Marshal(body)
		if err != nil {
			return nil, err
		}
	}
	attempts := 1
	if retry {
		attempts = c.MaxRetries
		if attempts < 1 {
			attempts = 1
		}
	}
	var last error
	for attempt := 0; attempt < attempts; attempt++ {
		req, err := http.NewRequestWithContext(ctx, method, c.BaseURL+path, bytes.NewReader(encoded))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Accept", "application/json")
		req.Header.Set("Authorization", "Bearer "+c.APIKey)
		if encoded != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		resp, err := c.HTTP.Do(req)
		if err != nil {
			if launch && isTimeout(err) {
				return nil, fmt.Errorf("%w: %s", ErrAmbiguousLaunch, err.Error())
			}
			if retry && attempt+1 < attempts && isTimeout(err) {
				last = err
				if sleepErr := c.Sleep(ctx, time.Duration(attempt+1)*time.Second); sleepErr != nil {
					return nil, sleepErr
				}
				continue
			}
			return nil, err
		}
		raw, readErr := io.ReadAll(resp.Body)
		resp.Body.Close()
		if readErr != nil {
			return nil, readErr
		}
		if resp.StatusCode == http.StatusTooManyRequests && retry && attempt+1 < attempts {
			last = parseAPIError(resp.StatusCode, raw)
			if sleepErr := c.Sleep(ctx, retryAfter(resp.Header, last)); sleepErr != nil {
				return nil, sleepErr
			}
			if err := c.acquire(ctx, false); err != nil {
				return nil, err
			}
			continue
		}
		if resp.StatusCode >= 500 && retry && attempt+1 < attempts {
			last = parseAPIError(resp.StatusCode, raw)
			if sleepErr := c.Sleep(ctx, time.Duration(1<<attempt)*time.Second); sleepErr != nil {
				return nil, sleepErr
			}
			if err := c.acquire(ctx, false); err != nil {
				return nil, err
			}
			continue
		}
		if resp.StatusCode >= 400 {
			return nil, parseAPIError(resp.StatusCode, raw)
		}
		if len(bytes.TrimSpace(raw)) == 0 {
			return map[string]any{}, nil
		}
		var payload map[string]any
		if err := json.Unmarshal(raw, &payload); err != nil {
			return nil, fmt.Errorf("response was not json: %w", err)
		}
		return payload, nil
	}
	if last == nil {
		last = errors.New("request failed")
	}
	return nil, last
}

func (c *Client) acquire(ctx context.Context, launch bool) error {
	c.mu.Lock()
	now := c.Now()
	wait := c.nextRequest.Sub(now)
	if launch {
		if gap := c.nextLaunch.Sub(now); gap > wait {
			wait = gap
		}
	}
	c.mu.Unlock()
	if wait > 0 {
		if err := c.Sleep(ctx, wait); err != nil {
			return err
		}
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	now = c.Now()
	c.nextRequest = now.Add(c.MinInterval)
	if launch {
		c.nextLaunch = now.Add(c.LaunchInterval)
	}
	return nil
}

func (c *Client) beginLaunch() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.launchActive {
		return false
	}
	c.launchActive = true
	return true
}

func (c *Client) endLaunch() {
	c.mu.Lock()
	c.launchActive = false
	c.mu.Unlock()
}

// SetLaunchActive is used by tests to simulate an in-flight launch.
func (c *Client) SetLaunchActive(active bool) {
	c.mu.Lock()
	c.launchActive = active
	c.mu.Unlock()
}

func ValidateLaunch(req LaunchRequest) error {
	if req.RegionName == "" {
		return errors.New("region_name is required")
	}
	if req.InstanceTypeName == "" {
		return errors.New("instance_type_name is required")
	}
	if req.SSHKeyName == "" {
		return errors.New("ssh_key_name is required")
	}
	if req.Name == "" || len(req.Name) > 64 {
		return errors.New("name must be 1 to 64 characters")
	}
	if req.Hostname != "" && !hostnamePattern.MatchString(req.Hostname) {
		return errors.New("hostname must match ^[a-z0-9][0-9a-z-]{0,62}$")
	}
	if req.ImageID != "" && req.ImageFamily != "" {
		return errors.New("set image_id or image_family, not both")
	}
	if len(req.UserData) > 1_000_000 {
		return errors.New("user_data exceeds 1MB")
	}
	for _, mount := range req.FileSystemMounts {
		if !mountPattern.MatchString(mount.MountPoint) {
			return fmt.Errorf("mount_point is not allowed by the Lambda API: %s", mount.MountPoint)
		}
		if mount.FileSystemID == "" {
			return errors.New("file_system_id is required for a filesystem mount")
		}
	}
	for key, value := range req.Tags {
		if strings.HasPrefix(key, "lambda-ai-") || !tagKeyPattern.MatchString(key) || len(key) > 55 {
			return fmt.Errorf("invalid tag key %q", key)
		}
		if len(value) > 128 {
			return fmt.Errorf("tag %q value exceeds 128 characters", key)
		}
	}
	_, err := ManagedTags(req.Name, req.Tags)
	return err
}

func ManagedTags(name string, user map[string]string) ([]Tag, error) {
	merged := map[string]string{}
	for key, value := range user {
		merged[key] = value
	}
	if value, ok := merged[ManagedByTag]; ok && value != ManagedByValue {
		return nil, fmt.Errorf("tags reserved by the provider cannot be overridden: %s", ManagedByTag)
	}
	if value, ok := merged[ResourceNameTag]; ok && value != name {
		return nil, fmt.Errorf("tags reserved by the provider cannot be overridden: %s", ResourceNameTag)
	}
	merged[ManagedByTag] = ManagedByValue
	merged[ResourceNameTag] = name
	keys := make([]string, 0, len(merged))
	for key := range merged {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	tags := make([]Tag, 0, len(keys))
	for _, key := range keys {
		tags = append(tags, Tag{Key: key, Value: merged[key]})
	}
	return tags, nil
}

func LaunchBody(req LaunchRequest) (map[string]any, error) {
	if err := ValidateLaunch(req); err != nil {
		return nil, err
	}
	tags, err := ManagedTags(req.Name, req.Tags)
	if err != nil {
		return nil, err
	}
	body := map[string]any{
		"region_name":        req.RegionName,
		"instance_type_name": req.InstanceTypeName,
		"ssh_key_names":      []string{req.SSHKeyName},
		"name":               req.Name,
		"tags":               tags,
	}
	if req.Hostname != "" {
		body["hostname"] = req.Hostname
	}
	if req.UserData != "" {
		body["user_data"] = req.UserData
	}
	if req.ImageID != "" {
		body["image"] = map[string]string{"id": req.ImageID}
	} else if req.ImageFamily != "" {
		body["image"] = map[string]string{"family": req.ImageFamily}
	}
	if len(req.FileSystemNames) > 0 {
		body["file_system_names"] = req.FileSystemNames
	}
	if len(req.FileSystemMounts) > 0 {
		body["file_system_mounts"] = req.FileSystemMounts
	}
	if len(req.FirewallRulesetIDs) > 0 {
		rules := make([]map[string]string, len(req.FirewallRulesetIDs))
		for i, id := range req.FirewallRulesetIDs {
			rules[i] = map[string]string{"id": id}
		}
		body["firewall_rulesets"] = rules
	}
	if req.WorkspaceID != "" {
		body["workspace_id"] = req.WorkspaceID
	}
	for key := range body {
		if !launchFields[key] {
			return nil, fmt.Errorf("refusing to send undocumented launch field %s", key)
		}
	}
	return body, nil
}

func parseInstance(item map[string]any) Instance {
	region, _ := item["region"].(map[string]any)
	instanceType, _ := item["instance_type"].(map[string]any)
	specs, _ := instanceType["specs"].(map[string]any)
	image, _ := item["image"].(map[string]any)
	var mounts []FilesystemMount
	for _, mount := range asSlice(item["file_system_mounts"]) {
		obj, ok := mount.(map[string]any)
		if !ok {
			continue
		}
		mounts = append(mounts, FilesystemMount{MountPoint: asString(obj["mount_point"]), FileSystemID: asString(obj["file_system_id"])})
	}
	var tags []Tag
	for _, tag := range asSlice(item["tags"]) {
		obj, ok := tag.(map[string]any)
		if !ok {
			continue
		}
		tags = append(tags, Tag{Key: asString(obj["key"]), Value: asString(obj["value"])})
	}
	var rules []string
	for _, ruleset := range asSlice(item["firewall_rulesets"]) {
		obj, ok := ruleset.(map[string]any)
		if !ok {
			continue
		}
		if id := asString(obj["id"]); id != "" {
			rules = append(rules, id)
		}
	}
	var sshKeys, filesystems []string
	for _, key := range asSlice(item["ssh_key_names"]) {
		sshKeys = append(sshKeys, asString(key))
	}
	for _, name := range asSlice(item["file_system_names"]) {
		filesystems = append(filesystems, asString(name))
	}
	return Instance{
		ID: asString(item["id"]), Name: asString(item["name"]), Status: asString(item["status"]),
		IP: asString(item["ip"]), PrivateIP: asString(item["private_ip"]),
		SSHKeyNames: sshKeys, FileSystemNames: filesystems, FileSystemMounts: mounts,
		RegionName: asString(region["name"]), InstanceTypeName: asString(instanceType["name"]),
		Hostname: asString(item["hostname"]), Tags: tags,
		PriceCentsPerHour: asInt(instanceType["price_cents_per_hour"]),
		GPUs:              asInt(specs["gpus"]), StorageGiB: asInt(specs["storage_gib"]),
		VCPUs: asInt(specs["vcpus"]), MemoryGiB: asInt(specs["memory_gib"]),
		ImageID: asString(image["id"]), ImageFamily: asString(image["family"]),
		FirewallRulesetIDs: rules,
	}
}

func parseAPIError(status int, raw []byte) error {
	code := "http-error"
	message := strings.TrimSpace(string(raw))
	if message == "" {
		message = "request failed"
	}
	suggestion := ""
	requestID := ""
	var payload map[string]any
	if json.Unmarshal(raw, &payload) == nil {
		if errObj, ok := payload["error"].(map[string]any); ok {
			if value := asString(errObj["code"]); value != "" {
				code = value
			}
			if value := asString(errObj["message"]); value != "" {
				message = value
			}
			suggestion = asString(errObj["suggestion"])
			requestID = asString(errObj["request_id"])
		}
	}
	apiErr := &APIError{Status: status, Code: code, Message: message, Suggestion: suggestion, RequestID: requestID}
	if status == http.StatusNotFound {
		return &notFoundError{APIError: apiErr}
	}
	return apiErr
}

type notFoundError struct {
	*APIError
}

func (e *notFoundError) Unwrap() []error {
	return []error{ErrNotFound, e.APIError}
}

func retryAfter(header http.Header, err error) time.Duration {
	if value := header.Get("Retry-After"); value != "" {
		if seconds, convErr := time.ParseDuration(value + "s"); convErr == nil {
			return seconds
		}
	}
	var apiErr *APIError
	if errors.As(err, &apiErr) {
		return retryDelay(apiErr, 12*time.Second)
	}
	return time.Second
}

func retryDelay(err *APIError, launchGap time.Duration) time.Duration {
	if err != nil && err.Code == "global/rate-limited" {
		if launchGap > 0 {
			return launchGap
		}
		return 12 * time.Second
	}
	return time.Second
}

func isTimeout(err error) bool {
	var netErr net.Error
	return errors.As(err, &netErr) && netErr.Timeout()
}

func sleepContext(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

func durationOr(value, fallback time.Duration) time.Duration {
	if value <= 0 {
		return fallback
	}
	return value
}

func asSlice(value any) []any {
	items, _ := value.([]any)
	return items
}

func asString(value any) string {
	text, _ := value.(string)
	return text
}

func asInt(value any) int {
	switch typed := value.(type) {
	case float64:
		return int(typed)
	case int:
		return typed
	default:
		return 0
	}
}
