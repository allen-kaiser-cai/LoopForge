package engine

import (
	"strings"

	"agentflow/internal/domain"
)

// resolvedApprovers 展开审批人名单中的动态占位符。
// "$submitter" 表示缺陷提交人（工作项 ReporterUserID 对应的登录名）。
func (e *Engine) resolvedApprovers(run domain.Run, node domain.WorkflowNode) []string {
	out := make([]string, 0, len(node.Approvers))
	var submitter string
	for _, want := range node.Approvers {
		if strings.EqualFold(strings.TrimSpace(want), "$submitter") {
			if submitter == "" {
				submitter = e.issueReporterLogin(run.ExecutionContext.IssueID)
			}
			if submitter != "" {
				out = append(out, submitter)
			} else {
				out = append(out, "$submitter-unresolved")
			}
			continue
		}
		out = append(out, want)
	}
	return out
}

func (e *Engine) issueReporterLogin(issueID string) string {
	issueID = strings.TrimSpace(issueID)
	if issueID == "" {
		return ""
	}
	issue, ok := e.repo.Issue(issueID)
	if !ok || issue.ReporterUserID <= 0 {
		return ""
	}
	if user, ok := e.repo.User(issue.ReporterUserID); ok {
		return user.LoginName
	}
	return ""
}
