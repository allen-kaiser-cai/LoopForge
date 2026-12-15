package engine

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestTriggerJenkinsBuildSendsCrumbAndBranch(t *testing.T) {
	var gotPath, gotBranch, gotCrumb string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/crumbIssuer/api/json"):
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"crumb":"abc123","crumbRequestField":"Jenkins-Crumb"}`))
		case strings.HasSuffix(r.URL.Path, "/buildWithParameters"):
			gotPath = r.URL.Path
			gotBranch = r.URL.Query().Get("mbranchs")
			gotCrumb = r.Header.Get("Jenkins-Crumb")
			w.WriteHeader(http.StatusCreated)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	if _, err := triggerJenkinsBuild(srv.URL, "test-sspmarketingactivity-service-v2", "mbranchs", "test"); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if want := "/job/test-sspmarketingactivity-service-v2/buildWithParameters"; gotPath != want {
		t.Fatalf("path = %q, want %q", gotPath, want)
	}
	if gotBranch != "test" {
		t.Fatalf("branch = %q, want test", gotBranch)
	}
	if gotCrumb != "abc123" {
		t.Fatalf("crumb = %q, want abc123", gotCrumb)
	}
}

func TestTriggerJenkinsBuildReportsFailureStatus(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/crumbIssuer/api/json") {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.WriteHeader(http.StatusForbidden)
	}))
	defer srv.Close()
	if _, err := triggerJenkinsBuild(srv.URL, "some-job", "buildByBranch", "test"); err == nil {
		t.Fatal("expected error on 403")
	}
}

func TestTriggerJenkinsBuildRequiresJobAndBase(t *testing.T) {
	if _, err := triggerJenkinsBuild("", "job", "mbranchs", "test"); err == nil {
		t.Fatal("expected error for empty base")
	}
	if _, err := triggerJenkinsBuild("http://127.0.0.1:1", "", "mbranchs", "test"); err == nil {
		t.Fatal("expected error for empty job")
	}
}

func TestTriggerJenkinsBuildEncodesReservedCharacters(t *testing.T) {
	var gotRaw string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/crumbIssuer/api/json") {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		gotRaw = r.URL.RawQuery
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()
	if _, err := triggerJenkinsBuild(srv.URL, "job-with space", "buildByBranch", "test"); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if q, _ := url.ParseQuery(gotRaw); q.Get("buildByBranch") != "test" {
		t.Fatalf("query = %q", gotRaw)
	}
}
