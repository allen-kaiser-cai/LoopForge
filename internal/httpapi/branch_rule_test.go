package httpapi

import "testing"

func TestBranchRuleDefaultAndOverride(t *testing.T) {
	t.Setenv("LOOPFORGE_BRANCH_NAMING_RULE", "")
	if got := branchRule(); got != defaultBranchRule {
		t.Fatalf("expected default rule, got %q", got)
	}
	t.Setenv("LOOPFORGE_BRANCH_NAMING_RULE", "自定义分支口径")
	if got := branchRule(); got != "自定义分支口径" {
		t.Fatalf("expected override, got %q", got)
	}
}
