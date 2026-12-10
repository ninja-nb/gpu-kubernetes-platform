package client

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

type fakeClock struct {
	mu  sync.Mutex
	now time.Time
}

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

func (c *fakeClock) Sleep(_ context.Context, d time.Duration) error {
	c.mu.Lock()
	c.now = c.now.Add(d)
	c.mu.Unlock()
	return nil
}

type fakeLambda struct {
	mu            sync.Mutex
	instances     map[string]map[string]any
	launches      int
	terminations  [][]string
	launchBodies  []map[string]any
	auth          []string
	getScript     map[string][]string
	launchStatus  int
	launchFails   int
	launchTimeout bool
}

func newFake() *fakeLambda {
	return &fakeLambda{instances: map[string]map[string]any{}, getScript: map[string][]string{}, launchStatus: http.StatusOK}
}

func (f *fakeLambda) handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		f.auth = append(f.auth, r.Header.Get("Authorization"))
		switch {
		case r.URL.Path == "/instance-operations/launch":
			f.handleLaunch(w, r)
		case r.URL.Path == "/instance-operations/terminate":
			f.handleTerminate(w, r)
		case r.Method == http.MethodGet && r.URL.Path == "/instances":
			items := make([]any, 0, len(f.instances))
			for _, item := range f.instances {
				items = append(items, item)
			}
			writeJSON(w, http.StatusOK, map[string]any{"data": items, "page_token": nil})
		case r.Method == http.MethodGet && len(r.URL.Path) > len("/instances/"):
			f.handleGet(w, r.URL.Path[len("/instances/"):])
		default:
			http.NotFound(w, r)
		}
	})
}

func (f *fakeLambda) handleLaunch(w http.ResponseWriter, r *http.Request) {
	body := map[string]any{}
	raw, _ := io.ReadAll(r.Body)
	_ = json.Unmarshal(raw, &body)
	f.launches++
	f.launchBodies = append(f.launchBodies, body)
	if f.launchTimeout {
		f.launchTimeout = false
		id := "abc123"
		f.instances[id] = instanceDoc(id, body, "active")
		f.instances[id]["ip"] = "198.51.100.10"
		w.WriteHeader(http.StatusGatewayTimeout)
		return
	}
	if f.launchFails > 0 {
		f.launchFails--
		writeJSON(w, f.launchStatus, map[string]any{"error": map[string]any{"code": "global/rate-limited", "message": "slow down"}})
		return
	}
	id := "abc123"
	f.instances[id] = instanceDoc(id, body, "booting")
	if _, ok := f.getScript[id]; !ok {
		f.getScript[id] = []string{"booting", "active"}
	}
	writeJSON(w, http.StatusOK, map[string]any{"data": map[string]any{"instance_ids": []string{id}}})
}

func (f *fakeLambda) handleGet(w http.ResponseWriter, id string) {
	item, ok := f.instances[id]
	if !ok {
		writeJSON(w, http.StatusNotFound, map[string]any{"error": map[string]any{"code": "global/object-does-not-exist", "message": "missing"}})
		return
	}
	if script := f.getScript[id]; len(script) > 0 {
		status := script[0]
		f.getScript[id] = script[1:]
		item["status"] = status
		if status == "active" {
			item["ip"] = "198.51.100.10"
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"data": item})
}

func (f *fakeLambda) handleTerminate(w http.ResponseWriter, r *http.Request) {
	var body struct {
		InstanceIDs []string `json:"instance_ids"`
	}
	raw, _ := io.ReadAll(r.Body)
	_ = json.Unmarshal(raw, &body)
	f.terminations = append(f.terminations, body.InstanceIDs)
	var terminated []any
	for _, id := range body.InstanceIDs {
		if item, ok := f.instances[id]; ok {
			item["status"] = "terminating"
			f.getScript[id] = []string{"terminated"}
			terminated = append(terminated, item)
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"data": map[string]any{"terminated_instances": terminated}})
}

func instanceDoc(id string, body map[string]any, status string) map[string]any {
	return map[string]any{
		"id": id, "name": body["name"], "status": status, "ip": "", "private_ip": "10.0.0.5",
		"ssh_key_names": body["ssh_key_names"], "file_system_names": body["file_system_names"],
		"region": map[string]any{"name": body["region_name"], "description": "region"},
		"instance_type": map[string]any{
			"name": body["instance_type_name"], "description": "type", "gpu_description": "gpu",
			"price_cents_per_hour": 75,
			"specs":                map[string]any{"vcpus": 30, "memory_gib": 200, "storage_gib": 512, "gpus": 1},
			"architecture":         "x86_64",
		},
		"tags":          body["tags"],
		"jupyter_token": "secret-token-should-not-leak",
	}
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func testClient(t *testing.T, fake *fakeLambda) *Client {
	t.Helper()
	server := httptest.NewServer(fake.handler())
	t.Cleanup(server.Close)
	clk := &fakeClock{now: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)}
	subject, err := New(server.URL, "test-key")
	if err != nil {
		t.Fatal(err)
	}
	subject.HTTP = server.Client()
	subject.MinInterval = 0
	subject.LaunchInterval = 0
	subject.Now = clk.Now
	subject.Sleep = clk.Sleep
	return subject
}

func sampleRequest() LaunchRequest {
	return LaunchRequest{
		RegionName: "us-west-1", InstanceTypeName: "gpu_1x_a10", SSHKeyName: "laptop",
		Name: "demo", WaitTimeout: 30 * time.Second, PollInterval: time.Millisecond,
	}
}

func TestLaunchUsesBearerAuthAndDocumentedFields(t *testing.T) {
	fake := newFake()
	subject := testClient(t, fake)
	req := sampleRequest()
	req.Hostname = "node-1"
	req.UserData = "#cloud-config\n"
	req.ImageFamily = "ubuntu-lts"
	req.Tags = map[string]string{"team": "platform"}
	created, err := subject.CreateInstance(context.Background(), req)
	if err != nil {
		t.Fatal(err)
	}
	if created.ID != "abc123" || created.IP != "198.51.100.10" || created.Status != "active" {
		t.Fatalf("instance = %+v", created)
	}
	if fake.launches != 1 {
		t.Fatalf("launches = %d", fake.launches)
	}
	body := fake.launchBodies[0]
	keys, _ := body["ssh_key_names"].([]any)
	if len(keys) != 1 || keys[0] != "laptop" {
		t.Fatalf("ssh keys = %#v", body["ssh_key_names"])
	}
	for key := range body {
		if !launchFields[key] {
			t.Fatalf("undocumented field %s", key)
		}
	}
	if _, ok := body["jupyter_token"]; ok {
		t.Fatal("launch body contained jupyter_token")
	}
	for _, header := range fake.auth {
		if header != "Bearer test-key" {
			t.Fatalf("auth = %s", header)
		}
	}
}

func TestRetryAdoptsManagedInstance(t *testing.T) {
	fake := newFake()
	fake.instances["abc123"] = instanceDoc("abc123", map[string]any{
		"name": "demo", "region_name": "us-west-1", "instance_type_name": "gpu_1x_a10",
		"ssh_key_names": []any{"laptop"},
		"tags": []any{
			map[string]any{"key": "managed-by", "value": "gpu-kubernetes-platform"},
			map[string]any{"key": "resource-name", "value": "demo"},
		},
	}, "booting")
	fake.getScript["abc123"] = []string{"active"}
	created, err := testClient(t, fake).CreateInstance(context.Background(), sampleRequest())
	if err != nil {
		t.Fatal(err)
	}
	if created.ID != "abc123" || fake.launches != 0 {
		t.Fatalf("created=%s launches=%d", created.ID, fake.launches)
	}
}

func TestLaunchInProgressDoesNotLaunchAgain(t *testing.T) {
	fake := newFake()
	subject := testClient(t, fake)
	subject.SetLaunchActive(true)
	_, err := subject.CreateInstance(context.Background(), sampleRequest())
	if !errors.Is(err, ErrLaunchInProgress) {
		t.Fatalf("err = %v", err)
	}
	if fake.launches != 0 {
		t.Fatalf("launches = %d", fake.launches)
	}
}

func TestRateLimitedLaunchRetriesAndDoesNotLeaveADuplicate(t *testing.T) {
	fake := newFake()
	fake.launchStatus = http.StatusTooManyRequests
	fake.launchFails = 1
	subject := testClient(t, fake)
	subject.LaunchInterval = 12 * time.Second
	created, err := subject.CreateInstance(context.Background(), sampleRequest())
	if err != nil {
		t.Fatal(err)
	}
	if created.ID != "abc123" || fake.launches != 2 {
		t.Fatalf("id=%s launches=%d", created.ID, fake.launches)
	}
}

func TestAmbiguousLaunchAdoptsTheCreatedInstance(t *testing.T) {
	fake := newFake()
	fake.launchTimeout = true
	created, err := testClient(t, fake).CreateInstance(context.Background(), sampleRequest())
	if err != nil {
		t.Fatal(err)
	}
	if created.ID != "abc123" || fake.launches != 1 {
		t.Fatalf("id=%s launches=%d", created.ID, fake.launches)
	}
}

func TestUnhealthyInstanceIsTerminated(t *testing.T) {
	fake := newFake()
	fake.getScript["abc123"] = []string{"unhealthy"}
	_, err := testClient(t, fake).CreateInstance(context.Background(), sampleRequest())
	var provision *ProvisionError
	if !errors.As(err, &provision) || provision.InstanceID != "abc123" {
		t.Fatalf("err = %#v", err)
	}
	if len(fake.terminations) != 1 || len(fake.terminations[0]) != 1 || fake.terminations[0][0] != "abc123" {
		t.Fatalf("terminations = %#v", fake.terminations)
	}
}

func TestSameNameWithoutTagRefusesLaunch(t *testing.T) {
	fake := newFake()
	fake.instances["other"] = instanceDoc("other", map[string]any{
		"name": "demo", "ssh_key_names": []any{"laptop"}, "tags": []any{},
	}, "active")
	_, err := testClient(t, fake).CreateInstance(context.Background(), sampleRequest())
	if err == nil || fake.launches != 0 {
		t.Fatalf("err=%v launches=%d", err, fake.launches)
	}
}

func TestDestroyTerminatesExactInstance(t *testing.T) {
	fake := newFake()
	fake.instances["abc123"] = instanceDoc("abc123", map[string]any{"name": "demo", "tags": []any{}}, "active")
	if err := testClient(t, fake).DestroyInstance(context.Background(), "abc123", 10*time.Second, time.Millisecond); err != nil {
		t.Fatal(err)
	}
	if len(fake.terminations) != 1 || fake.terminations[0][0] != "abc123" {
		t.Fatalf("terminations = %#v", fake.terminations)
	}
	if fake.instances["abc123"]["status"] != "terminated" {
		t.Fatalf("status = %v", fake.instances["abc123"]["status"])
	}
}

func TestGetNotFound(t *testing.T) {
	fake := newFake()
	_, err := testClient(t, fake).GetInstance(context.Background(), "missing")
	if !errors.Is(err, ErrNotFound) {
		t.Fatal(err)
	}
	var apiErr *APIError
	if !errors.As(err, &apiErr) || apiErr.Code != "global/object-does-not-exist" {
		t.Fatalf("err = %v", err)
	}
}

func TestInvalidHostnameDoesNotCallAPI(t *testing.T) {
	fake := newFake()
	req := sampleRequest()
	req.Hostname = "NOT_VALID"
	_, err := testClient(t, fake).CreateInstance(context.Background(), req)
	if err == nil || fake.launches != 0 || len(fake.auth) != 0 {
		t.Fatalf("err=%v launches=%d calls=%d", err, fake.launches, len(fake.auth))
	}
}

func TestLaunchSpacing(t *testing.T) {
	clk := &fakeClock{now: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)}
	subject, err := New("https://example.invalid", "test-key")
	if err != nil {
		t.Fatal(err)
	}
	subject.Now = clk.Now
	subject.Sleep = clk.Sleep
	subject.MinInterval = time.Second
	subject.LaunchInterval = 12 * time.Second
	if err := subject.acquire(context.Background(), true); err != nil {
		t.Fatal(err)
	}
	if err := subject.acquire(context.Background(), true); err != nil {
		t.Fatal(err)
	}
	if got := clk.Now().Sub(time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)); got != 12*time.Second {
		t.Fatalf("clock advanced %s", got)
	}
}
