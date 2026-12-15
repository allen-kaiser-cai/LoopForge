package engine

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestTriggerJenkinsBuildSupportsFolderJob(t *testing.T) {
	var gotPath string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/crumbIssuer/api/json") {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		gotPath = r.URL.EscapedPath()
		w.WriteHeader(http.StatusCreated)
	}))
	defer srv.Close()
	job := "公司内部环境-前端项目/test-sspadmin-front"
	if _, err := triggerJenkinsBuild(srv.URL, job, "GIT_BRANCH", "test"); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !strings.Contains(gotPath, "/job/") || !strings.Contains(gotPath, "test-sspadmin-front/buildWithParameters") {
		t.Fatalf("path = %q", gotPath)
	}
	if strings.Count(gotPath, "/job/") != 2 {
		t.Fatalf("expected folder + job segments, got %q", gotPath)
	}
}
