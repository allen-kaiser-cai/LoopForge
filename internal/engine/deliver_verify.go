package engine

import (
	"fmt"
	"log"
	"os"
	"strings"

	"agentflow/internal/domain"
)

// verifyDeliverMR 在发布段 deliver 节点成功后，独立向托管平台确认每个仓库的上线 MR 确实存在。
// 背景：deliver 脚本曾出现「接口半途失败但仍 exit 0」，节点被判成功却没有任何 MR（#7926）。
// 这里不依赖脚本自述，直接按分支查 MR；查不到即判失败，避免再次出现「假成功」。
func (e *Engine) verifyDeliverMR(run domain.Run) error {
	if e.FindBranchMR == nil {
		return nil
	}
	repos := run.RepositoryContexts()
	if len(repos) == 0 {
		return nil
	}
	// 交付产物里的「无需上线」标记用于跳过没有改动的仓库。
	skip := map[string]bool{}
	for _, a := range run.Artifacts {
		if !strings.Contains(strings.ToLower(a.Name+" "+a.Path), "deliver") {
			continue
		}
		content := a.Content
		if content == "" {
			if stored, ok := e.repo.Artifact(run.ID, a.ID); ok {
				content = stored.Content
			}
		}
		for _, rc := range repos {
			name := strings.TrimSpace(rc.Name)
			if name == "" {
				continue
			}
			if strings.Contains(content, name+"：无代码变更") || strings.Contains(content, name+"：开发分支已在基线中") {
				skip[name] = true
			}
		}
	}
	var problems []string
	checked := 0
	for _, rc := range repos {
		work := writableWorkBranch(rc)
		if work == "" {
			continue
		}
		name := strings.TrimSpace(rc.Name)
		if name == "" {
			name = rc.RepositoryID
		}
		if skip[name] {
			continue
		}
		checked++
		mr, ok, err := e.FindBranchMR(rc.GongfengProjectID, work)
		if err != nil {
			log.Printf("verify deliver MR run=%s repo=%s branch=%s: %v", run.ID, name, work, err)
			problems = append(problems, fmt.Sprintf("%s：无法查询 MR（%v）", name, err))
			continue
		}
		if !ok || strings.TrimSpace(mr.URL) == "" {
			problems = append(problems, fmt.Sprintf("%s：分支 %s 没有对应的上线 MR", name, work))
		}
	}
	if checked == 0 {
		return nil
	}
	if len(problems) > 0 {
		return fmt.Errorf("上线 MR 校验未通过：%s", strings.Join(problems, "；"))
	}
	return nil
}

// deliverMRVerifyEnabled 控制交付后是否向托管平台核实上线 MR。
// LOOPFORGE_DELIVER_MR_VERIFY=off 可临时关闭（默认开启）。
func deliverMRVerifyEnabled() bool {
	v := strings.ToLower(strings.TrimSpace(os.Getenv("LOOPFORGE_DELIVER_MR_VERIFY")))
	return v != "off" && v != "false" && v != "0"
}
