package engine

import (
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"

	"agentflow/internal/domain"
)

// jenkinsTestBranch 是测试环境构建使用的分支。
const jenkinsTestBranch = "test"

// jenkinsTriggerTTL 防止同一运行在同一任务上重复触发。
const jenkinsTriggerTTL = 10 * time.Minute

var (
	jenkinsTriggeredMu sync.Mutex
	jenkinsTriggered   = map[string]time.Time{}
)

func jenkinsURL() string {
	return strings.TrimRight(strings.TrimSpace(os.Getenv("LOOPFORGE_JENKINS_URL")), "/")
}

func jenkinsDeduped(key string) bool {
	jenkinsTriggeredMu.Lock()
	defer jenkinsTriggeredMu.Unlock()
	now := time.Now()
	for k, at := range jenkinsTriggered {
		if now.Sub(at) > jenkinsTriggerTTL {
			delete(jenkinsTriggered, k)
		}
	}
	if at, ok := jenkinsTriggered[key]; ok && now.Sub(at) <= jenkinsTriggerTTL {
		_ = at
		return true
	}
	jenkinsTriggered[key] = now
	return false
}

// triggerJenkinsBuild 匿名触发 Jenkins 任务（带 CSRF crumb），返回构建页地址。
func triggerJenkinsBuild(base, job, param, branch string) (string, error) {
	base = strings.TrimRight(strings.TrimSpace(base), "/")
	job = strings.TrimSpace(job)
	if base == "" || job == "" {
		return "", fmt.Errorf("jenkins url or job is empty")
	}
	jar, _ := cookiejar.New(nil)
	client := &http.Client{Jar: jar, Timeout: 20 * time.Second}

	field, crumb := "", ""
	if resp, err := client.Get(base + "/crumbIssuer/api/json"); err == nil {
		var payload struct {
			Crumb             string `json:"crumb"`
			CrumbRequestField string `json:"crumbRequestField"`
		}
		if json.NewDecoder(resp.Body).Decode(&payload) == nil {
			field, crumb = payload.CrumbRequestField, payload.Crumb
		}
		resp.Body.Close()
	}

	// job 支持 "文件夹/任务" 形式：/job/<文件夹>/job/<任务>/
	segments := strings.Split(job, "/")
	parts := make([]string, 0, len(segments))
	for _, seg := range segments {
		if seg = strings.TrimSpace(seg); seg != "" {
			parts = append(parts, "job/"+url.PathEscape(seg))
		}
	}
	jobPath := strings.Join(parts, "/")
	target := fmt.Sprintf("%s/%s/buildWithParameters?%s", base, jobPath, url.Values{param: {branch}}.Encode())
	req, err := http.NewRequest(http.MethodPost, target, nil)
	if err != nil {
		return "", err
	}
	if field != "" && crumb != "" {
		req.Header.Set(field, crumb)
	}
	req.Header.Set("User-Agent", "LoopForge-Jenkins-Trigger/1.0")

	resp, err := client.Do(req)
	if err != nil {
		// 网络抖动：重试一次
		time.Sleep(2 * time.Second)
		resp, err = client.Do(req)
	}
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusCreated && resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("jenkins returned %s", resp.Status)
	}
	// 返回稳定的任务地址；队列项在构建开始后会消失，不作为链接。
	return fmt.Sprintf("%s/%s/", base, jobPath), nil
}

// isMergeToTestNode 判断节点是否是「合并到测试分支」：id 为 mr_test，
// 或名称同时提到 MR/合并 与 测试，避免流程编辑器改名后触发失效。
func isMergeToTestNode(node domain.WorkflowNode) bool {
	if strings.EqualFold(strings.TrimSpace(node.ID), "mr_test") {
		return true
	}
	name := strings.ToLower(node.Name + " " + node.ID)
	merge := strings.Contains(name, "mr") || strings.Contains(name, "merge") || strings.Contains(name, "合并")
	test := strings.Contains(name, "test") || strings.Contains(name, "测试")
	return merge && test
}

// triggerTestBuilds 在合并到 test 分支成功后，按仓库配置触发对应的测试环境构建。
func (e *Engine) triggerTestBuilds(run domain.Run) {
	globalBase := jenkinsURL()
	for _, rc := range run.RepositoryContexts() {
		def, ok := e.repo.Repository(rc.RepositoryID)
		if !ok {
			continue
		}
		job := strings.TrimSpace(def.JenkinsTestJob)
		if job == "" {
			continue
		}
		base := strings.TrimSpace(def.JenkinsBaseURL)
		if base == "" {
			base = globalBase
		}
		if base == "" {
			continue
		}
		param := strings.TrimSpace(def.JenkinsBranchParam)
		if param == "" {
			param = "mbranchs"
		}
		key := run.ID + "|" + job
		if jenkinsDeduped(key) {
			continue
		}
		go func(job, param, repoName string) {
			buildURL, err := triggerJenkinsBuild(base, job, param, jenkinsTestBranch)
			if err != nil {
				log.Printf("jenkins trigger run=%s repo=%s job=%s: %v", run.ID, repoName, job, err)
				e.observe(run.ID, "mr_test", domain.TelemetryEvent{
					Category: "delivery", Name: "jenkins.trigger.failed", Phase: "finish", Level: "warn",
					Message: fmt.Sprintf("测试环境构建触发失败：%s（%v）", job, err),
				})
				return
			}
			e.observe(run.ID, "mr_test", domain.TelemetryEvent{
				Category: "delivery", Name: "jenkins.triggered", Phase: "finish",
				Message:    fmt.Sprintf("已触发测试环境构建：%s", job),
				Attributes: map[string]any{"job": job, "branch": jenkinsTestBranch, "buildUrl": buildURL, "repository": repoName},
			})
		}(job, param, rc.Name)
	}
}
