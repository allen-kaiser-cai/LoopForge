package engine

import (
	"errors"
	"strings"
	"testing"

	"agentflow/internal/domain"
)

func TestVerifyDeliverMRAcceptsExistingMR(t *testing.T) {
	t.Parallel()
	e := &Engine{FindBranchMR: func(project, branch string) (domain.DeliveryMR, bool, error) {
		return domain.DeliveryMR{IID: 105, URL: "https://git/-/merge_requests/105"}, true, nil
	}}
	run := domain.Run{
		ID: "run-ok",
		Repositories: []domain.RepositoryContext{
			{RepositoryID: "a", Name: "repo-a", GongfengProjectID: "g/a", WorkBranch: "feature/x"},
		},
	}
	if err := e.verifyDeliverMR(run); err != nil {
		t.Fatalf("expected nil, got %v", err)
	}
}

func TestVerifyDeliverMRRejectsMissingMR(t *testing.T) {
	t.Parallel()
	e := &Engine{FindBranchMR: func(project, branch string) (domain.DeliveryMR, bool, error) {
		return domain.DeliveryMR{}, false, nil
	}}
	run := domain.Run{
		ID: "run-missing",
		Repositories: []domain.RepositoryContext{
			{RepositoryID: "a", Name: "repo-a", GongfengProjectID: "g/a", WorkBranch: "feature/x"},
		},
	}
	err := e.verifyDeliverMR(run)
	if err == nil || !strings.Contains(err.Error(), "没有对应的上线 MR") {
		t.Fatalf("expected missing-MR error, got %v", err)
	}
	if !strings.Contains(err.Error(), "repo-a") {
		t.Fatalf("error should name the repository, got %v", err)
	}
}

func TestVerifyDeliverMRReportsLookupFailure(t *testing.T) {
	t.Parallel()
	e := &Engine{FindBranchMR: func(project, branch string) (domain.DeliveryMR, bool, error) {
		return domain.DeliveryMR{}, false, errors.New("gongfeng unavailable")
	}}
	run := domain.Run{
		ID: "run-error",
		Repositories: []domain.RepositoryContext{
			{RepositoryID: "a", Name: "repo-a", GongfengProjectID: "g/a", WorkBranch: "feature/x"},
		},
	}
	err := e.verifyDeliverMR(run)
	if err == nil || !strings.Contains(err.Error(), "无法查询 MR") {
		t.Fatalf("expected lookup error, got %v", err)
	}
}

func TestVerifyDeliverMRSkipsRepositoriesWithoutChanges(t *testing.T) {
	t.Parallel()
	called := 0
	e := &Engine{FindBranchMR: func(project, branch string) (domain.DeliveryMR, bool, error) {
		called++
		return domain.DeliveryMR{}, false, nil
	}}
	run := domain.Run{
		ID: "run-skip",
		Repositories: []domain.RepositoryContext{
			{RepositoryID: "a", Name: "repo-a", GongfengProjectID: "g/a", WorkBranch: "feature/x"},
		},
		Artifacts: []domain.Artifact{{Name: "delivery", Content: "repo-a：无代码变更\n"}},
	}
	if err := e.verifyDeliverMR(run); err != nil {
		t.Fatalf("expected skip to pass, got %v", err)
	}
	if called != 0 {
		t.Fatalf("expected no MR lookup for unchanged repo, got %d", called)
	}
}

func TestVerifyDeliverMRWithoutRepositoryPasses(t *testing.T) {
	t.Parallel()
	e := &Engine{FindBranchMR: func(project, branch string) (domain.DeliveryMR, bool, error) {
		t.Fatalf("should not be called")
		return domain.DeliveryMR{}, false, nil
	}}
	if err := e.verifyDeliverMR(domain.Run{ID: "run-empty"}); err != nil {
		t.Fatalf("expected nil for repository-less run, got %v", err)
	}
}
