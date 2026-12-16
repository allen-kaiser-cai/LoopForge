package engine

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"agentflow/internal/domain"
)

func zentaoTestServer(t *testing.T, bugJSON string, onAction func(action string, body map[string]any)) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/api.php/v1/tokens"):
			w.WriteHeader(http.StatusCreated)
			_, _ = w.Write([]byte(`{"token":"test-token"}`))
		case strings.Contains(r.URL.Path, "/bugs/") && r.Method == http.MethodGet:
			_, _ = w.Write([]byte(bugJSON))
		case strings.Contains(r.URL.Path, "/confirm") || strings.Contains(r.URL.Path, "/resolve"):
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			if onAction != nil {
				onAction(r.URL.Path, body)
			}
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"id":1}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	t.Cleanup(srv.Close)
	return srv
}

func TestZentaoConfirmOnlyForUnconfirmedActiveBug(t *testing.T) {
	var gotPath string
	var gotBody map[string]any
	srv := zentaoTestServer(t, `{"id":7951,"product":15,"status":"active","confirmed":0,"openedBy":{"account":"wugengchuan"},"assignedTo":{"account":"wangpanpan"}}`,
		func(path string, body map[string]any) { gotPath = path; gotBody = body })
	acted, _, err := zentaoWriteBack(srv.URL, "R_DAI", "pw", "ssp", "iss-zt-7951", zentaoActionConfirm, "run-1")
	if err != nil || !acted {
		t.Fatalf("acted=%v err=%v", acted, err)
	}
	if !strings.HasSuffix(gotPath, "/api.php/v1/bugs/7951/confirm") {
		t.Fatalf("path = %q", gotPath)
	}
	if gotBody["assignedTo"] != "wangpanpan" {
		t.Fatalf("assignedTo = %v", gotBody["assignedTo"])
	}
	if !strings.Contains(gotBody["comment"].(string), "run-1") {
		t.Fatalf("comment = %v", gotBody["comment"])
	}
}

func TestZentaoConfirmSkipsAlreadyConfirmed(t *testing.T) {
	called := false
	srv := zentaoTestServer(t, `{"id":1,"product":15,"status":"active","confirmed":1}`, func(string, map[string]any) { called = true })
	acted, _, err := zentaoWriteBack(srv.URL, "R_DAI", "pw", "ssp", "iss-zt-1", zentaoActionConfirm, "run-1")
	if err != nil || acted || called {
		t.Fatalf("acted=%v called=%v err=%v", acted, called, err)
	}
}

func TestZentaoResolveAssignsCreatorAndFixed(t *testing.T) {
	var gotPath string
	var gotBody map[string]any
	srv := zentaoTestServer(t, `{"id":7951,"product":15,"status":"active","confirmed":1,"openedBy":{"account":"wugengchuan"},"assignedTo":{"account":"wangpanpan"}}`,
		func(path string, body map[string]any) { gotPath = path; gotBody = body })
	acted, _, err := zentaoWriteBack(srv.URL, "R_DAI", "pw", "ssp", "iss-zt-7951", zentaoActionResolve, "run-2")
	if err != nil || !acted {
		t.Fatalf("acted=%v err=%v", acted, err)
	}
	if !strings.HasSuffix(gotPath, "/api.php/v1/bugs/7951/resolve") {
		t.Fatalf("path = %q", gotPath)
	}
	if gotBody["resolution"] != "fixed" || gotBody["resolvedBuild"] != "trunk" {
		t.Fatalf("body = %v", gotBody)
	}
	if gotBody["assignedTo"] != "wugengchuan" {
		t.Fatalf("assignedTo = %v", gotBody["assignedTo"])
	}
}

func TestZentaoResolveSkipsResolvedOrClosed(t *testing.T) {
	for _, status := range []string{"resolved", "closed"} {
		called := false
		srv := zentaoTestServer(t, `{"id":1,"product":15,"status":"`+status+`","confirmed":1}`, func(string, map[string]any) { called = true })
		acted, _, err := zentaoWriteBack(srv.URL, "R_DAI", "pw", "ssp", "iss-zt-1", zentaoActionResolve, "run-1")
		if err != nil || acted || called {
			t.Fatalf("status=%s acted=%v called=%v err=%v", status, acted, called, err)
		}
	}
}

func TestZentaoSkipsWrongProductAndNonZentaoIssues(t *testing.T) {
	called := false
	srv := zentaoTestServer(t, `{"id":7,"product":1,"status":"active"}`, func(string, map[string]any) { called = true })
	acted, _, err := zentaoWriteBack(srv.URL, "R_DAI", "pw", "ssp", "iss-zt-7", zentaoActionConfirm, "run-1")
	if err != nil || acted || called {
		t.Fatalf("wrong product: acted=%v called=%v err=%v", acted, called, err)
	}
	acted, _, err = zentaoWriteBack(srv.URL, "R_DAI", "pw", "ssp", "iss-stage-1", zentaoActionConfirm, "run-1")
	if err != nil || acted {
		t.Fatalf("non-zentao issue: acted=%v err=%v", acted, err)
	}
}

func TestIsTestVerificationNode(t *testing.T) {
	wf := domain.WorkflowDefinition{Nodes: []domain.WorkflowNode{{ID: "gate_test", Name: "测试验收"}, {ID: "approve_mr", Name: "合并上线 MR"}, {ID: "my_gate", Name: "测试验证"}}}
	if !isTestVerificationNode(wf, "gate_test") || !isTestVerificationNode(wf, "my_gate") {
		t.Fatal("expected test verification nodes")
	}
	if isTestVerificationNode(wf, "approve_mr") {
		t.Fatal("approve_mr should not be treated as test verification")
	}
}
