package engine

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"agentflow/internal/domain"
	"agentflow/internal/gitwork"
)

var productionIssueMarkers = []string{"线上bug", "线上问题", "生产bug", "生产缺陷", "生产环境", "线上环境"}

// issueIsTestScope 判断缺陷是否属于测试环境缺陷（非线上）。
func issueIsTestScope(issue domain.Issue) bool {
	if strings.EqualFold(strings.TrimSpace(issue.Kind), "requirement") {
		return false
	}
	text := strings.ToLower(issue.Title + "\n" + issue.Description)
	// 显式标记优先，与 chain.py 的 delivery_scope 保持一致。
	for _, m := range []string{"[仅测试环境]", "deliveryscope=test"} {
		if strings.Contains(text, m) {
			return true
		}
	}
	for _, m := range []string{"[生产上线]", "deliveryscope=production", "【线上", "「线上"} {
		if strings.Contains(text, strings.ToLower(m)) {
			return false
		}
	}
	for _, m := range productionIssueMarkers {
		if strings.Contains(text, strings.ToLower(m)) {
			return false
		}
	}
	return true
}

type repairBranchChoice struct {
	Repository   string `json:"repository"`
	RepositoryID string `json:"repositoryId,omitempty"`
	Branch       string `json:"branch"`
}

// readRepairBranchChoices 从设计工作区读取开发填写的修复分支。
// 支持 IDE 产物与终端模板写入的多种路径/格式。
func readRepairBranchChoices(workspace string) map[string]string {
	out := map[string]string{}
	candidates := []string{
		filepath.Join(workspace, "repair-branches"),
		filepath.Join(workspace, "repair-branches.json"),
		filepath.Join(workspace, ".agentflow", "inputs", "repair-branches.json"),
		filepath.Join(workspace, ".agentflow", "interactive", "repair-branches.json"),
	}
	for _, path := range candidates {
		raw, err := os.ReadFile(path)
		if err != nil || len(strings.TrimSpace(string(raw))) == 0 {
			continue
		}
		var direct map[string]string
		if json.Unmarshal(raw, &direct) == nil && len(direct) > 0 {
			for k, v := range direct {
				if strings.TrimSpace(v) != "" {
					out[strings.TrimSpace(k)] = strings.TrimSpace(v)
				}
			}
			continue
		}
		var choices []repairBranchChoice
		if json.Unmarshal(raw, &choices) == nil {
			for _, c := range choices {
				key := strings.TrimSpace(c.RepositoryID)
				if key == "" {
					key = strings.TrimSpace(c.Repository)
				}
				if key != "" && strings.TrimSpace(c.Branch) != "" {
					out[key] = strings.TrimSpace(c.Branch)
				}
			}
		}
	}
	return out
}

// applyDesignRepairBranches 把设计阶段填写的修复分支写入工作项与运行快照。
func (e *Engine) applyDesignRepairBranches(runID string, workspace string, output string) error {
	run, ok := e.repo.RunState(runID)
	if !ok {
		return nil
	}
	issueID := strings.TrimSpace(run.ExecutionContext.IssueID)
	if issueID == "" {
		return nil
	}
	issue, ok := e.repo.Issue(issueID)
	if !ok || !issueIsTestScope(issue) {
		return nil
	}
	if len(run.RepositoryContexts()) == 0 {
		return nil
	}
	choices := readRepairBranchChoices(workspace)
	if len(choices) == 0 {
		if i := strings.Index(output, "BRANCHES_JSON:"); i >= 0 {
			raw := strings.TrimSpace(strings.SplitN(output[i+len("BRANCHES_JSON:"):], "\n", 2)[0])
			parsed := map[string]string{}
			if json.Unmarshal([]byte(raw), &parsed) == nil && parsed != nil {
				for k, v := range parsed {
					if strings.TrimSpace(k) != "" && strings.TrimSpace(v) != "" {
						choices[strings.TrimSpace(k)] = strings.TrimSpace(v)
					}
				}
			}
		}
	}
	if choices == nil {
		choices = map[string]string{}
	}
	// 仓库名 → ID（项目 ID 为空时不过滤，避免名称无法解析）
	byName := map[string]string{}
	projectID := strings.TrimSpace(run.ExecutionContext.ProjectID)
	if projectID == "" {
		if issueProject := strings.TrimSpace(issue.ProjectID); issueProject != "" {
			projectID = issueProject
		}
	}
	for _, r := range e.repo.Repositories() {
		if projectID != "" && r.ProjectID != "" && r.ProjectID != projectID {
			continue
		}
		byName[strings.ToLower(strings.TrimSpace(r.Name))] = r.ID
	}
	// 先把名称键统一成仓库 ID，显式输入优先于已存分支。
	explicit := map[string]string{}
	for key, branch := range choices {
		id := key
		if mapped, found := byName[strings.ToLower(key)]; found {
			id = mapped
		}
		explicit[id] = branch
	}
	for _, rc := range run.RepositoryContexts() {
		if strings.TrimSpace(explicit[rc.RepositoryID]) == "" {
			if b := strings.TrimSpace(issue.WorkBranchForRepository(rc.RepositoryID)); b != "" {
				explicit[rc.RepositoryID] = b
			}
		}
	}
	branches := explicit
	// 校验运行涉及的仓库都补齐
	repos := run.RepositoryContexts()
	missing := []string{}
	for _, rc := range repos {
		if strings.TrimSpace(branches[rc.RepositoryID]) == "" {
			missing = append(missing, rc.RepositoryID)
		}
	}
	if len(missing) > 0 {
		return fmt.Errorf("以下仓库还未填写修复分支：%s", strings.Join(missing, ", "))
	}
	allowed := map[string]bool{}
	for _, rc := range run.RepositoryContexts() {
		allowed[rc.RepositoryID] = true
	}
	filtered := map[string]string{}
	for id, branch := range branches {
		if allowed[id] {
			filtered[id] = branch
		}
	}
	branches = filtered
	if err := e.validateRepairBranches(context.Background(), run, branches); err != nil {
		return err
	}
	// 写工作项
	if _, err := e.repo.PatchIssue(issueID, func(cur *domain.Issue) error {
		if cur.RepositoryBranches == nil {
			cur.RepositoryBranches = map[string]string{}
		}
		for id, branch := range branches {
			cur.RepositoryBranches[id] = branch
		}
		if len(repos) == 1 {
			cur.BaseBranch = branches[repos[0].RepositoryID]
		}
		return nil
	}); err != nil {
		return err
	}
	// 写运行快照
	for i := range run.Repositories {
		if branch := strings.TrimSpace(branches[run.Repositories[i].RepositoryID]); branch != "" {
			run.Repositories[i].WorkBranch = branch
			run.Repositories[i].ReadOnly = false
			run.Repositories[i].CreateNewWorkBranch = false
			run.Repositories[i].RequireExistingWorkBranch = true
		}
	}
	if run.Repository.RepositoryID != "" {
		if branch := strings.TrimSpace(branches[run.Repository.RepositoryID]); branch != "" {
			run.Repository.WorkBranch = branch
			run.Repository.ReadOnly = false
			run.Repository.CreateNewWorkBranch = false
			run.Repository.RequireExistingWorkBranch = true
		}
	}
	return e.repo.PutRun(run)
}

func (e *Engine) designRepairBranchInstruction() string {
	return "\n\n# 测试环境修复分支（必填）\n\n" +
		"本缺陷为测试环境缺陷，必须使用原需求的已有开发分支，不允许新建分支或从 master 重建。\n\n" +
		"提交设计前请先填写修复分支（每个仓库一条）：\n\n" +
		"IDE 模式：调用 MCP 工具 `ide_branch_set`，参数 `{\"path\":{\"id\":\"<taskId>\"},\"body\":{\"branches\":{\"<仓库名>\":\"<分支名>\"}}}`。\n\n" +
		"终端模式：执行 `lf-session branch --repo <仓库名> --branch <分支名>`，可多次执行。\n\n" +
		"未填写分支时设计提交会被拒绝。\n"
}

// validateRepairBranches 校验开发填写的分支在远端真实存在。
func (e *Engine) validateRepairBranches(ctx context.Context, run domain.Run, branches map[string]string) error {
	userID := run.ExecutionContext.ResponsibleUserID
	for _, rc := range run.RepositoryContexts() {
		branch := strings.TrimSpace(branches[rc.RepositoryID])
		if branch == "" {
			continue
		}
		remote := repositoryCheckoutRemote(rc)
		if remote == "" {
			return fmt.Errorf("仓库 %s 未配置远端地址，无法校验分支 %s", rc.RepositoryID, branch)
		}
		if !domain.ValidNewWorkBranchName(branch) {
			return fmt.Errorf("分支名 %s 格式不合法", branch)
		}
		definition, _ := e.repo.Repository(rc.RepositoryID)
		for _, shared := range []string{definition.DefaultBranch, definition.IntegrateBranch, rc.DefaultBranch, rc.IntegrateBranch, "master", "main"} {
			if strings.TrimSpace(shared) != "" && strings.EqualFold(branch, strings.TrimSpace(shared)) {
				return fmt.Errorf("分支 %s 是共享/默认分支，不能直接用于缺陷修复，请填写已有功能分支", branch)
			}
		}
		exists, err := e.repairBranchExists(ctx, userID, rc, remote, branch)
		if err != nil {
			// 无法确认（网络/凭证）时不误拦截，交给执行机 checkout 强校验；仅明确“不存在”时报错。
			continue
		}
		if !exists {
			return fmt.Errorf("分支 %s 在仓库 %s 不存在，请确认分支名后重新填写", branch, rc.RepositoryID)
		}
	}
	return nil
}

func (e *Engine) repairBranchExists(ctx context.Context, userID int64, rc domain.RepositoryContext, remote, branch string) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	ctx = withRepositoryGit(ctx, rc)
	if gitwork.UsesSSH(ctx) {
		ctx = gitwork.WithSSHKeys(e.withSSHKnownHosts(ctx), e.repo.GitSSHKeysForRemotes(userID, []string{remote}))
	} else if endpoint, ok := gitwork.GitHTTPRemoteEndpoint(remote); ok {
		if endpoint.Scheme == "http" {
			if allowed, err := e.repo.PlatformGitHTTPHostAuthorized(ctx, endpoint.Authority); err != nil || !allowed {
				return false, fmt.Errorf("内部 Git 主机未授权")
			}
		}
		if credential, ok := e.repo.GitHTTPCredentialForHost(ctx, userID, endpoint.Scope()); ok {
			ctx = gitwork.WithHTTPCredentials(ctx, map[string]gitwork.HTTPCredential{
				endpoint.Scope(): {Username: credential.GitUsername(), Token: credential.Token},
			})
		}
	}
	return gitwork.RemoteBranchExists(ctx, remote, branch)
}
