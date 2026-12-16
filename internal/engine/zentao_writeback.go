package engine

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"agentflow/internal/domain"
)

const (
	zentaoActionConfirm = "confirm"
	zentaoActionResolve = "resolve"
)

var zentaoBugIDPattern = regexp.MustCompile(`^iss-zt-(\d+)$`)

// 禅道产品与平台项目对应关系（与 /opt/lf-sync/*_ingest.py 保持一致）。
var zentaoProjectProducts = map[string]int{
	"ssp":   15,
	"erp":   16,
	"robot": 55,
}

type zentaoBug struct {
	ID         int    `json:"id"`
	Product    int    `json:"product"`
	Status     string `json:"status"`
	Confirmed  int    `json:"confirmed"`
	Resolution string `json:"resolution"`
	OpenedBy   struct {
		Account  string `json:"account"`
		Realname string `json:"realname"`
	} `json:"openedBy"`
	AssignedTo struct {
		Account  string `json:"account"`
		Realname string `json:"realname"`
	} `json:"assignedTo"`
}

func zentaoBaseURL() string {
	return strings.TrimRight(strings.TrimSpace(os.Getenv("LOOPFORGE_ZENTAO_URL")), "/")
}

func zentaoCredentials() (base, account, password string) {
	base = zentaoBaseURL()
	account = strings.TrimSpace(os.Getenv("LOOPFORGE_ZENTAO_ACCOUNT"))
	password = strings.TrimSpace(os.Getenv("LOOPFORGE_ZENTAO_PASSWORD"))
	return
}

func zentaoDo(client *http.Client, method, target, token string, body any) ([]byte, int, error) {
	var reader io.Reader
	if body != nil {
		payload, err := json.Marshal(body)
		if err != nil {
			return nil, 0, err
		}
		reader = bytes.NewReader(payload)
	}
	req, err := http.NewRequest(method, target, reader)
	if err != nil {
		return nil, 0, err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if token != "" {
		req.Header.Set("token", token)
	}
	req.Header.Set("User-Agent", "LoopForge-ZenTao-Sync/1.0")
	resp, err := client.Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	return data, resp.StatusCode, err
}

func zentaoLogin(client *http.Client, base, account, password string) (string, error) {
	data, code, err := zentaoDo(client, http.MethodPost, base+"/api.php/v1/tokens", "", map[string]string{
		"account": account, "password": password,
	})
	if err != nil {
		return "", err
	}
	if code != http.StatusOK && code != http.StatusCreated {
		return "", fmt.Errorf("禅道登录失败（HTTP %d）: %s", code, strings.TrimSpace(string(data)))
	}
	var payload struct {
		Token string `json:"token"`
	}
	if err := json.Unmarshal(data, &payload); err != nil {
		return "", err
	}
	if strings.TrimSpace(payload.Token) == "" {
		return "", fmt.Errorf("禅道登录未返回 token")
	}
	return payload.Token, nil
}

func zentaoGetBug(client *http.Client, base, token string, bugID int) (zentaoBug, error) {
	var bug zentaoBug
	data, code, err := zentaoDo(client, http.MethodGet, fmt.Sprintf("%s/api.php/v1/bugs/%d", base, bugID), token, nil)
	if err != nil {
		return bug, err
	}
	if code != http.StatusOK {
		return bug, fmt.Errorf("读取禅道 Bug #%d 失败（HTTP %d）: %s", bugID, code, strings.TrimSpace(string(data)))
	}
	if err := json.Unmarshal(data, &bug); err != nil {
		return bug, err
	}
	return bug, nil
}

// zentaoWriteBack 对单个禅道 Bug 做一次状态推进：
//   - confirm：active 且尚未确认 → 确认（禅道用 confirmed=1 表示「已确认」）；
//   - resolve：尚未解决 → 解决（resolution=fixed，指派回创建人/测试，与禅道当前人工用法一致）。
//
// 只做幂等的前进，不覆盖人工已推进的状态。
func zentaoWriteBack(base, account, password, projectID, issueID, action, runID string) (bool, string, error) {
	match := zentaoBugIDPattern.FindStringSubmatch(strings.TrimSpace(issueID))
	if match == nil {
		return false, "", nil
	}
	bugID, err := strconv.Atoi(match[1])
	if err != nil {
		return false, "", nil
	}
	expectedProduct, ok := zentaoProjectProducts[strings.TrimSpace(projectID)]
	if !ok {
		return false, fmt.Sprintf("项目 %s 无对应禅道产品，跳过", projectID), nil
	}
	client := &http.Client{Timeout: 15 * time.Second}
	token, err := zentaoLogin(client, base, account, password)
	if err != nil {
		return false, "", err
	}
	bug, err := zentaoGetBug(client, base, token, bugID)
	if err != nil {
		return false, "", err
	}
	if bug.Product != expectedProduct {
		return false, fmt.Sprintf("禅道 Bug #%d 属于产品 %d，与项目 %s（产品 %d）不一致，跳过", bugID, bug.Product, projectID, expectedProduct), nil
	}
	note := "LoopForge 自动流转："
	switch action {
	case zentaoActionConfirm:
		if bug.Status != "active" {
			return false, fmt.Sprintf("禅道 Bug #%d 当前状态 %s，无需确认", bugID, bug.Status), nil
		}
		if bug.Confirmed != 0 {
			return false, fmt.Sprintf("禅道 Bug #%d 已确认，跳过", bugID), nil
		}
		body := map[string]any{
			"comment": note + "修复代码已合并到 test 分支，标记为已确认（运行 " + runID + "）。",
		}
		if assignee := strings.TrimSpace(bug.AssignedTo.Account); assignee != "" {
			body["assignedTo"] = assignee
		}
		data, code, err := zentaoDo(client, http.MethodPost, fmt.Sprintf("%s/api.php/v1/bugs/%d/confirm", base, bugID), token, body)
		if err != nil {
			return false, "", err
		}
		if code < 200 || code >= 300 {
			return false, "", fmt.Errorf("禅道确认 Bug #%d 失败（HTTP %d）: %s", bugID, code, strings.TrimSpace(string(data)))
		}
		return true, fmt.Sprintf("禅道 Bug #%d 已确认", bugID), nil
	case zentaoActionResolve:
		if bug.Status == "resolved" || bug.Status == "closed" {
			return false, fmt.Sprintf("禅道 Bug #%d 已是 %s，跳过", bugID, bug.Status), nil
		}
		body := map[string]any{
			"resolution":    "fixed",
			"resolvedBuild": "trunk",
			"comment":       note + "测试验收通过，标记为已解决（运行 " + runID + "）。",
		}
		// 解决后指派给创建人（测试），与禅道当前人工用法一致（历史已解决 bug 统计）。
		if opener := strings.TrimSpace(bug.OpenedBy.Account); opener != "" {
			body["assignedTo"] = opener
		}
		data, code, err := zentaoDo(client, http.MethodPost, fmt.Sprintf("%s/api.php/v1/bugs/%d/resolve", base, bugID), token, body)
		if err != nil {
			return false, "", err
		}
		if code < 200 || code >= 300 {
			return false, "", fmt.Errorf("禅道解决 Bug #%d 失败（HTTP %d）: %s", bugID, code, strings.TrimSpace(string(data)))
		}
		return true, fmt.Sprintf("禅道 Bug #%d 已解决", bugID), nil
	default:
		return false, "", fmt.Errorf("不支持的禅道动作 %q", action)
	}
}

// isTestVerificationNode 判断节点是否为「测试验收 / 测试验证」门口。
func isTestVerificationNode(wf domain.WorkflowDefinition, nodeID string) bool {
	id := strings.TrimSpace(nodeID)
	if strings.EqualFold(id, "gate_test") {
		return true
	}
	for _, n := range wf.Nodes {
		if n.ID != nodeID {
			continue
		}
		name := strings.ToLower(strings.TrimSpace(n.Name + " " + n.ID))
		test := strings.Contains(name, "test") || strings.Contains(name, "测试")
		verify := strings.Contains(name, "验收") || strings.Contains(name, "验证") || strings.Contains(name, "verify")
		return test && verify
	}
	return false
}

// triggerZenTaoWriteBack 在节点成功后异步回写禅道状态；未配置或非禅道缺陷时跳过。
func (e *Engine) triggerZenTaoWriteBack(run domain.Run, nodeID, action string) {
	base, account, password := zentaoCredentials()
	if base == "" || account == "" || password == "" {
		return
	}
	issueID := strings.TrimSpace(run.ExecutionContext.IssueID)
	if !strings.HasPrefix(issueID, "iss-zt-") {
		return
	}
	issue, ok := e.repo.Issue(issueID)
	if !ok {
		return
	}
	projectID := strings.TrimSpace(issue.ProjectID)
	runID := run.ID
	go func() {
		acted, message, err := zentaoWriteBack(base, account, password, projectID, issueID, action, runID)
		if err != nil {
			log.Printf("zentao %s run=%s issue=%s: %v", action, runID, issueID, err)
			e.observe(runID, nodeID, domain.TelemetryEvent{
				Category: "delivery", Name: "zentao." + action + ".failed", Phase: "finish", Level: "warn",
				Message: fmt.Sprintf("禅道状态回写失败：%v", err),
			})
			return
		}
		if !acted {
			log.Printf("zentao %s run=%s issue=%s skipped: %s", action, runID, issueID, message)
			return
		}
		log.Printf("zentao %s run=%s issue=%s: %s", action, runID, issueID, message)
		e.observe(runID, nodeID, domain.TelemetryEvent{
			Category: "delivery", Name: "zentao." + action + ".sent", Phase: "finish", Message: message,
		})
	}()
}
