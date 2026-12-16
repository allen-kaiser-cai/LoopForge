package httpapi

import (
	"fmt"
	"net/http"
	"strings"
	"time"

	"github.com/gin-gonic/gin"

	"agentflow/internal/domain"
	"agentflow/internal/locale"
)

// 项目组长（与 chain.py / notify.py 中口径保持一致）：可代责任人选择分诊档位。
var triageProjectLeads = map[string]string{
	"ssp":      "majunjie",
	"erp":      "liuqiang",
	"platform": "liangzhuang",
	"robot":    "liangzhuang",
}

type triageRequest struct {
	Mode         string `json:"mode"`
	Note         string `json:"note"`
	RepositoryID string `json:"repositoryId"`
}

func quickFixWorkflowID(projectID string) string {
	return strings.TrimSpace(projectID) + "-bug-quick-fix"
}
func clarifyWorkflowID(projectID string) string { return strings.TrimSpace(projectID) + "-bug-clarify" }

func triageTerminalStatus(status string) bool {
	switch strings.ToLower(strings.TrimSpace(status)) {
	case "closed", "cancelled", "done":
		return true
	}
	return false
}

// canTriageIssue 判定调用者是否有权为该缺陷选择修复档位：
// 工作项责任人本人、项目组长、项目负责人/维护者、平台管理员。
func (h issuesHandlers) canTriageIssue(userID int64, login string, issue domain.Issue, project domain.Project) bool {
	if userID <= 0 {
		return false
	}
	if issue.AssigneeUserID > 0 && issue.AssigneeUserID == userID {
		return true
	}
	if h.repo.IsPlatformAdmin(login) {
		return true
	}
	if project.OwnerID == userID {
		return true
	}
	for _, m := range project.Members {
		if m.UserID == userID && strings.EqualFold(strings.TrimSpace(m.Role), domain.ProjectRoleMaintainer) {
			return true
		}
	}
	if lead, ok := triageProjectLeads[strings.ToLower(strings.TrimSpace(issue.ProjectID))]; ok && strings.EqualFold(lead, strings.TrimSpace(login)) {
		return true
	}
	return false
}

// resolveTriageRepository 接受仓库 ID 或仓库名，限定在当前项目内。
func (h issuesHandlers) resolveTriageRepository(projectID, ref string) (string, bool) {
	ref = strings.TrimSpace(ref)
	if ref == "" {
		return "", false
	}
	if r, ok := h.repo.Repository(ref); ok && r.ProjectID == projectID {
		return r.ID, true
	}
	for _, r := range h.repo.Repositories() {
		if r.ProjectID == projectID && strings.EqualFold(strings.TrimSpace(r.Name), ref) {
			return r.ID, true
		}
	}
	return "", false
}

// dispatchTriage 派发分诊选定的流程：首次不带 rerun；遇到并发取消尚未收尾时短暂重试；
// 仅当流程已跑过时才切换为 rerun。
func (h issuesHandlers) dispatchTriage(issueID, workflowID, language string, userID int64) (domain.Task, error) {
	req := dispatchRequest{Language: language, IssueID: issueID, WorkflowID: workflowID, TriggerUserID: userID}
	var task domain.Task
	var err error
	for attempt := 0; attempt < 8; attempt++ {
		task, err = dispatchIssue(h.deps, req)
		if err == nil {
			return task, nil
		}
		msg := err.Error()
		if strings.Contains(msg, "已有运行中的流程") {
			time.Sleep(750 * time.Millisecond)
			continue
		}
		if strings.Contains(msg, "已经跑过") && !req.Rerun {
			req.Rerun = true
			continue
		}
		if req.Rerun && strings.Contains(msg, "尚未运行") {
			req.Rerun = false
			continue
		}
		break
	}
	return task, err
}

// POST /api/issues/:id/triage —— MCP 工具 ide_triage_choose 的后端。
// 责任人/项目组长选择 L1 快修或 L2 标准流程；选择后立即派发对应流程。
func (h issuesHandlers) triage(c *gin.Context) {
	user, ok := h.requestUser(c.Request, true)
	if !ok || user == nil || user.ID <= 0 {
		c.JSON(http.StatusUnauthorized, gin.H{"error": "请先登录或提供访问令牌"})
		return
	}
	issueID := strings.TrimSpace(c.Param("id"))
	issue, found := h.repo.Issue(issueID)
	if !found {
		c.JSON(http.StatusNotFound, gin.H{"error": "issue not found"})
		return
	}
	project, ok := h.repo.Project(issue.ProjectID)
	if !ok {
		c.JSON(http.StatusBadRequest, gin.H{"error": "工作项所属项目不存在"})
		return
	}
	var req triageRequest
	if !decode(c, &req) {
		return
	}
	mode := strings.ToUpper(strings.TrimSpace(req.Mode))
	if mode != "L1" && mode != "L2" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "mode 只能是 L1（快修）或 L2（标准）"})
		return
	}
	if issue.Kind != "" && !strings.EqualFold(strings.TrimSpace(issue.Kind), "bug") {
		c.JSON(http.StatusBadRequest, gin.H{"error": "只有缺陷（bug）工作项需要分诊"})
		return
	}
	if !h.canTriageIssue(user.ID, user.LoginName, issue, project) {
		c.JSON(http.StatusForbidden, gin.H{"error": "只有该缺陷的责任人、项目组长或平台管理员可以分诊"})
		return
	}
	upgrade := false
	if issue.FixMode != "" {
		if strings.EqualFold(issue.FixMode, "L2") {
			c.JSON(http.StatusConflict, gin.H{"error": "该缺陷已按 L2 标准流程派发，不能修改档位"})
			return
		}
		if strings.EqualFold(issue.FixMode, "L1") {
			if mode == "L1" {
				c.JSON(http.StatusConflict, gin.H{"error": "该缺陷已选择 L1 快修，无需重复分诊"})
				return
			}
			upgrade = true
		}
	}
	// L1 升级 L2 时，取消 L1 运行可能把工作项置为 cancelled，这种情况允许升级重开。
	if strings.EqualFold(strings.TrimSpace(issue.Status), "closed") || strings.EqualFold(strings.TrimSpace(issue.Status), "done") {
		c.JSON(http.StatusConflict, gin.H{"error": "工作项已结束，不能分诊"})
		return
	}
	if !upgrade && strings.EqualFold(strings.TrimSpace(issue.Status), "cancelled") {
		c.JSON(http.StatusConflict, gin.H{"error": "工作项已取消，不能分诊"})
		return
	}

	repositoryID := ""
	if mode == "L1" {
		repositoryID = strings.TrimSpace(req.RepositoryID)
		if repositoryID == "" {
			if ids := issue.EffectiveRepositoryIDs(); len(ids) == 1 {
				repositoryID = ids[0]
			}
		}
		if repositoryID == "" {
			c.JSON(http.StatusBadRequest, gin.H{"error": "L1 快修只支持单个仓库：请在调用时传 repositoryId（仓库 ID 或名称）；涉及多个仓库请改选 L2"})
			return
		}
		resolved, ok := h.resolveTriageRepository(issue.ProjectID, repositoryID)
		if !ok {
			c.JSON(http.StatusBadRequest, gin.H{"error": fmt.Sprintf("在当前项目（%s）中找不到仓库 %q", issue.ProjectID, repositoryID)})
			return
		}
		repositoryID = resolved
	}

	workflowID := clarifyWorkflowID(issue.ProjectID)
	if mode == "L1" {
		workflowID = quickFixWorkflowID(issue.ProjectID)
	}
	if _, exists := h.repo.Workflow(workflowID); !exists {
		c.JSON(http.StatusBadRequest, gin.H{"error": fmt.Sprintf("流程 %s 尚未配置，请联系管理员", workflowID)})
		return
	}

	if upgrade {
		if activeID, _, active := h.repo.ActiveRunForIssue(issue.ID); active {
			if err := h.engine.Cancel(activeID); err != nil {
				c.JSON(http.StatusConflict, gin.H{"error": "取消当前 L1 快修运行失败：" + err.Error()})
				return
			}
		}
	}

	now := time.Now().UTC()
	before := issue
	_, err := h.repo.PatchIssue(issue.ID, func(cur *domain.Issue) error {
		if upgrade {
			cur.ModeUpgraded = true
		}
		cur.FixMode = mode
		cur.TriageBy = user.ID
		cur.TriageAt = now
		cur.Status = "open"
		cur.WorkflowID = workflowID
		if mode == "L1" {
			cur.RepositoryID = repositoryID
			cur.RepositoryIDs = []string{repositoryID}
		}
		return nil
	})
	if err != nil {
		respond(c, err)
		return
	}

	task, dispatchErr := h.dispatchTriage(issue.ID, workflowID, string(locale.Request(c.Request)), user.ID)
	if dispatchErr != nil {
		// 派发失败则回退分诊字段，便于用户重试。
		_, _ = h.repo.PatchIssue(issue.ID, func(cur *domain.Issue) error {
			cur.FixMode = before.FixMode
			cur.TriageBy = before.TriageBy
			cur.TriageAt = before.TriageAt
			cur.ModeUpgraded = before.ModeUpgraded
			cur.Status = before.Status
			cur.WorkflowID = before.WorkflowID
			cur.RepositoryID = before.RepositoryID
			cur.RepositoryIDs = before.RepositoryIDs
			return nil
		})
		respond(c, dispatchErr)
		return
	}

	detail := fmt.Sprintf("分诊选择 %s", mode)
	if upgrade {
		detail = "分诊升级 L1 → L2"
	}
	if note := strings.TrimSpace(req.Note); note != "" {
		detail += "：" + note
	}
	if _, opErr := h.appendStoredOperation(c, issue.ID, "triage", detail); opErr != nil {
		// 记录审计失败不影响已派发的运行
		_ = opErr
	}
	c.JSON(http.StatusOK, gin.H{"ok": true, "mode": mode, "workflowId": workflowID, "runId": task.RunID, "upgraded": upgrade})
}
