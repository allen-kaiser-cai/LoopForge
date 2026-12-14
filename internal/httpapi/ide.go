package httpapi

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strings"

	"github.com/gin-gonic/gin"
)

type ideHandlers struct{ *deps }

func (h *ideHandlers) current(c *gin.Context) (int64, bool) {
	u, ok := h.deps.requestUser(c.Request, true)
	if !ok || u == nil || u.ID <= 0 {
		c.JSON(http.StatusUnauthorized, map[string]string{"error": "请先登录或提供访问令牌"})
		return 0, false
	}
	return u.ID, true
}

// GET /api/ide/tasks
func (h *ideHandlers) tasks(c *gin.Context) {
	uid, ok := h.current(c)
	if !ok {
		return
	}
	items := h.repo.IDETasksForUser(uid)
	c.JSON(http.StatusOK, gin.H{"items": items})
}

// GET /api/ide/tasks/:id
func (h *ideHandlers) task(c *gin.Context) {
	uid, ok := h.current(c)
	if !ok {
		return
	}
	t, found := h.repo.IDETask(c.Param("id"))
	if !found {
		c.JSON(http.StatusNotFound, map[string]string{"error": "任务不存在"})
		return
	}
	if t.UserID != uid {
		c.JSON(http.StatusForbidden, map[string]string{"error": "只能查看本人的交互任务"})
		return
	}
	issue, _ := h.repo.Issue(t.IssueID)
	repos := []map[string]string{}
	for _, rid := range issue.RepositoryIDs {
		if rc, ok := h.repo.Repository(rid); ok {
			repos = append(repos, map[string]string{
				"name": rc.Name, "baseBranch": rc.DefaultBranch, "cloneUrl": rc.CloneURL, "workspaceDir": rc.Name,
			})
		}
	}
	payload := gin.H{
		"id": t.ID, "runId": t.RunID, "nodeId": t.NodeID, "status": t.Status,
		"branchName": t.BranchName, "decision": t.Decision, "note": t.Note,
		"issueTitle": issue.Title, "issueDescription": issue.Description,
		"repositories": repos, "artifacts": t.ArtifactList(),
	}
	requiredArtifacts := []map[string]string{}
	if view, ok := h.repo.RunView(t.RunID); ok {
		for _, n := range view.WorkflowSnapshot.Nodes {
			if n.ID != t.NodeID {
				continue
			}
			for _, c := range n.ArtifactOutputs {
				requiredArtifacts = append(requiredArtifacts, map[string]string{"name": c.Name, "path": c.Path})
			}
		}
	}
	payload["requiredArtifacts"] = requiredArtifacts
	if t.NodeID == "design" {
		payload["designInstructions"] = "上传产物时 name 使用 requiredArtifacts 里的 name（如 solution），文件内容写入对应 path（如 solution.md）。" +
			"solution.md 必须包含「## 仓库与分支建议」一节，逐行给出：仓库名 / 建议分支 / 判断依据。" +
			branchRule() +
			"平台按此绑定后续编码与发布仓库；分支请用 ide_branch_set 确认或修改，最终以开发设置为准。"
	}
	c.JSON(http.StatusOK, payload)
}

// POST /api/ide/tasks/:id/artifacts  {name, content}
func (h *ideHandlers) artifact(c *gin.Context) {
	uid, ok := h.current(c)
	if !ok {
		return
	}
	t, found := h.repo.IDETask(c.Param("id"))
	if !found || t.UserID != uid {
		c.JSON(http.StatusForbidden, map[string]string{"error": "任务不存在或无权操作"})
		return
	}
	var body struct {
		Name    string `json:"name"`
		Content string `json:"content"`
	}
	if !decode(c, &body) {
		return
	}
	name := strings.TrimSpace(body.Name)
	if name == "" {
		c.JSON(http.StatusBadRequest, map[string]string{"error": "name 不能为空"})
		return
	}
	// 兼容文档/工具里把“产物文件名”（如 solution.md）当 name 传的情况：
	// 节点契约的 name 是 solution、path 是 solution.md，这里统一映射到契约 name。
	if view, ok := h.repo.RunView(t.RunID); ok {
		for _, n := range view.WorkflowSnapshot.Nodes {
			if n.ID != t.NodeID {
				continue
			}
			for _, c := range n.ArtifactOutputs {
				if name == c.Name || name == c.Path || name == filepath.Base(c.Path) {
					name = c.Name
					break
				}
			}
		}
	}
	if err := h.repo.PutIDETaskArtifact(t.ID, name, body.Content); err != nil {
		c.JSON(http.StatusInternalServerError, map[string]string{"error": err.Error()})
		return
	}
	c.JSON(http.StatusOK, map[string]any{"ok": true, "artifacts": len(t.ArtifactList()) + 1})
}

// POST /api/ide/tasks/:id/request-submit  {decision, note}
func (h *ideHandlers) requestSubmit(c *gin.Context) {
	uid, ok := h.current(c)
	if !ok {
		return
	}
	t, found := h.repo.IDETask(c.Param("id"))
	if !found || t.UserID != uid {
		c.JSON(http.StatusForbidden, map[string]string{"error": "任务不存在或无权操作"})
		return
	}
	var body struct {
		Decision string `json:"decision"`
		Note     string `json:"note"`
	}
	if !decode(c, &body) {
		return
	}
	decision := strings.ToLower(strings.TrimSpace(body.Decision))
	if decision != "pass" && decision != "rework" {
		c.JSON(http.StatusBadRequest, map[string]string{"error": "decision 只能是 pass 或 rework"})
		return
	}
	buf := make([]byte, 16)
	_, _ = rand.Read(buf)
	token := hex.EncodeToString(buf)
	if err := h.repo.RequestIDETaskSubmit(t.ID, decision, body.Note, token); err != nil {
		c.JSON(http.StatusInternalServerError, map[string]string{"error": err.Error()})
		return
	}
	c.JSON(http.StatusOK, map[string]any{
		"ok": true, "status": "requested",
		"confirmUrl": fmt.Sprintf("/api/ide/tasks/%s/confirm?token=%s", t.ID, token),
		"message":    "已申请提交，请让责任人在钉钉/浏览器中确认后生效",
	})
}

// GET/POST /api/ide/tasks/:id/confirm?token=...
func (h *ideHandlers) confirm(c *gin.Context) {
	token := strings.TrimSpace(c.Query("token"))
	if c.Request.Method == http.MethodPost {
		var body struct {
			Token string `json:"token"`
		}
		if decode(c, &body) {
			token = strings.TrimSpace(body.Token)
		}
	}
	if token == "" {
		c.JSON(http.StatusBadRequest, map[string]string{"error": "缺少确认 token"})
		return
	}
	err := h.repo.ConfirmIDETask(c.Param("id"), token)
	if c.Request.Method == http.MethodGet && !strings.Contains(c.GetHeader("Accept"), "application/json") {
		h.renderConfirmPage(c, err)
		return
	}
	if err != nil {
		c.JSON(http.StatusBadRequest, map[string]string{"error": "确认失败：" + err.Error()})
		return
	}
	c.JSON(http.StatusOK, map[string]any{"ok": true, "status": "confirmed"})
}

// renderConfirmPage 给钉钉里点开的确认链接返回一个简单的结果页。
func (h *ideHandlers) renderConfirmPage(c *gin.Context, err error) {
	ok := err == nil
	title := "确认成功"
	message := "已确认提交，流程会自动继续，可以关闭本页面。"
	color := "#059669"
	icon := "✓"
	if !ok {
		title = "确认失败"
		message = err.Error()
		color = "#DC2626"
		icon = "!"
	}
	c.Header("Content-Type", "text/html; charset=utf-8")
	c.String(http.StatusOK, `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>`+title+` · LoopForge</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#f2f6fc;font-family:-apple-system,"Microsoft YaHei",sans-serif;color:#0f172a}
.card{background:#fff;border:1px solid #dbe6f3;border-radius:16px;padding:40px 36px;max-width:480px;width:88%;box-shadow:0 12px 32px rgba(15,23,42,.08);text-align:center}
.icon{width:64px;height:64px;border-radius:50%;background:`+color+`14;color:`+color+`;font-size:34px;font-weight:700;display:flex;align-items:center;justify-content:center;margin:0 auto 18px}
h1{font-size:22px;margin:0 0 10px}p{color:#475569;line-height:1.7;margin:0;font-size:14px}
.brand{margin-top:24px;font-size:12px;color:#94a3b8}
</style></head><body><div class="card"><div class="icon">`+icon+`</div><h1>`+title+`</h1><p>`+message+`</p>
<div class="brand">LoopForge · IDE + MCP 交互任务</div></div></body></html>`)
}

// GET/PUT /api/users/:id/interactive-mode
func (h *ideHandlers) interactiveMode(c *gin.Context) {
	u, ok := h.deps.requestUser(c.Request, true)
	if !ok || u == nil {
		c.JSON(http.StatusUnauthorized, map[string]string{"error": "请先登录"})
		return
	}
	if c.Param("id") != fmt.Sprintf("%d", u.ID) {
		c.JSON(http.StatusForbidden, map[string]string{"error": "只能修改本人的交互方式"})
		return
	}
	if c.Request.Method == http.MethodGet {
		c.JSON(http.StatusOK, map[string]string{"mode": h.repo.InteractiveMode(u.ID)})
		return
	}
	var body struct {
		Mode string `json:"mode"`
	}
	if !decode(c, &body) {
		return
	}
	if err := h.repo.SetInteractiveMode(u.ID, body.Mode); err != nil {
		c.JSON(http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	c.JSON(http.StatusOK, map[string]string{"mode": strings.ToLower(strings.TrimSpace(body.Mode))})
}

// POST /api/ide/tasks/:id/branch  {branches: {仓库名或ID: 分支名}}
func (h *ideHandlers) branch(c *gin.Context) {
	uid, ok := h.current(c)
	if !ok {
		return
	}
	t, found := h.repo.IDETask(c.Param("id"))
	if !found || t.UserID != uid {
		c.JSON(http.StatusForbidden, map[string]string{"error": "任务不存在或无权操作"})
		return
	}
	if t.NodeID != "design" || (t.Status != "waiting" && t.Status != "requested") {
		c.JSON(http.StatusConflict, map[string]string{"error": "只有设计任务在提交前可以设置修复分支"})
		return
	}
	var body struct {
		Branches map[string]string `json:"branches"`
	}
	if !decode(c, &body) {
		return
	}
	if len(body.Branches) == 0 {
		c.JSON(http.StatusBadRequest, map[string]string{"error": "branches 不能为空"})
		return
	}
	issue, _ := h.repo.Issue(t.IssueID)
	allowed := map[string]string{}
	for _, rid := range issue.EffectiveRepositoryIDs() {
		if rc, ok := h.repo.Repository(rid); ok {
			allowed[strings.ToLower(rc.Name)] = rid
			allowed[strings.ToLower(rid)] = rid
		}
	}
	cleaned := map[string]string{}
	if priorRaw := t.ArtifactList()["repair-branches"]; priorRaw != "" {
		var prior map[string]string
		if json.Unmarshal([]byte(priorRaw), &prior) == nil {
			for id, branch := range prior {
				if _, ok := allowed[strings.ToLower(id)]; ok {
					cleaned[id] = branch
				}
			}
		}
	}
	for key, branch := range body.Branches {
		key = strings.TrimSpace(key)
		branch = strings.TrimSpace(branch)
		if branch == "" {
			continue
		}
		id, ok := allowed[strings.ToLower(key)]
		if !ok {
			c.JSON(http.StatusBadRequest, map[string]string{"error": "仓库不在本任务范围内：" + key})
			return
		}
		cleaned[id] = branch
	}
	if len(cleaned) == 0 {
		c.JSON(http.StatusBadRequest, map[string]string{"error": "请提供至少一个仓库的分支"})
		return
	}
	data, _ := json.Marshal(cleaned)
	if err := h.repo.PutIDETaskArtifact(t.ID, "repair-branches", string(data)); err != nil {
		c.JSON(http.StatusInternalServerError, map[string]string{"error": err.Error()})
		return
	}
	c.JSON(http.StatusOK, map[string]any{"ok": true, "branches": cleaned})
}

// defaultBranchRule 是分支命名与来源的默认口径；
// 可用 LOOPFORGE_BRANCH_NAMING_RULE 覆盖（例如公司规范调整时无需改代码）。
const defaultBranchRule = "分支口径分两种：生产缺陷（线上问题、master 上已有代码）从 master 拉自己的修复分支，命名 hotfix-YYYYMMDD-姓名拼音-禅道号-中文短语；" +
	"测试环境缺陷或需求开发中的缺陷，用该需求已有的开发分支、不要从 master 重建（否则会丢掉该需求还没上线的改动）。"

func branchRule() string {
	if v := strings.TrimSpace(os.Getenv("LOOPFORGE_BRANCH_NAMING_RULE")); v != "" {
		return v
	}
	return defaultBranchRule
}
