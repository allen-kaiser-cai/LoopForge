package engine

import (
	"os"
	"strings"

	"agentflow/internal/domain"
)

// frontendBrowserKeywords 是判定「前端/UI 类缺陷」的关键词。
// 命中这些词的缺陷，即使 LOOP 没有全局开启浏览器校验，也在澄清段与开发段提供内置浏览器，
// 让 Agent 能真正打开页面看问题（其余类型缺陷不启用，避免无谓地起 sidecar 容器）。
var defaultFrontendBrowserKeywords = []string{
	"前端", "页面", "按钮", "样式", "显示", "弹窗", "输入框", "小程序",
	"h5", "布局", "图标", "文案", "错位", "重叠", "白屏", "界面",
	"筛选", "入口", "重置", "表单", "下拉",
}

// frontendBrowserKeywords 读取 LOOPFORGE_BROWSER_KEYWORDS（逗号分隔），
// 未配置时使用内置默认值。运维可据此调整「哪些缺陷算前端问题」。
func frontendBrowserKeywords() []string {
	raw := strings.TrimSpace(os.Getenv("LOOPFORGE_BROWSER_KEYWORDS"))
	if raw == "" {
		return defaultFrontendBrowserKeywords
	}
	var out []string
	for _, part := range strings.Split(raw, ",") {
		if kw := strings.ToLower(strings.TrimSpace(part)); kw != "" {
			out = append(out, kw)
		}
	}
	if len(out) == 0 {
		return defaultFrontendBrowserKeywords
	}
	return out
}

// browserEnabledFor 判断当前节点的 Agent 是否应准备内置浏览器。
func (e *Engine) browserEnabledFor(run domain.Run, wf domain.WorkflowDefinition, node domain.WorkflowNode) bool {
	if wf.BrowserVerification {
		return true
	}
	switch strings.ToLower(strings.TrimSpace(node.ID)) {
	case "clarify", "design", "implement":
	default:
		return false
	}
	issue, ok := e.repo.Issue(run.ExecutionContext.IssueID)
	if !ok {
		return false
	}
	return looksFrontendText(issue.Title + "\n" + issue.Description)
}

// looksFrontendText 判断缺陷标题/描述是否属于前端或界面类问题。
func looksFrontendText(text string) bool {
	text = strings.ToLower(text)
	for _, kw := range frontendBrowserKeywords() {
		if strings.Contains(text, kw) {
			return true
		}
	}
	return false
}
