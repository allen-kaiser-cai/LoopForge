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

	target := fmt.Sprintf("%s/job/%s/buildWithParameters?%s", base, url.PathEscape(job), url.Values{param: {branch}}.Encode())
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
	buildURL := strings.TrimSuffix(target, "/buildWithParameters?"+url.Values{param: {branch}}.Encode())
	if loc := resp.Header.Get("Location"); loc != "" {
		return base + "/queue/item/" + strings.TrimPrefix(loc, "/queue/item/"), nil
	}
	return buildURL, nil
}

// triggerTestBuilds 在合并到 test 分支成功后，按仓库配置触发对应的测试环境构建。
func (e *Engine) triggerTestBuilds(run domain.Run) {
	base := jenkinsURL()
	if base == "" {
		return
	}
	for _, rc := range run.RepositoryContexts() {
		def, ok := e.repo.Repository(rc.RepositoryID)
		if !ok {
			continue
		}
		job := strings.TrimSpace(def.JenkinsTestJob)
		if job == "" {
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
