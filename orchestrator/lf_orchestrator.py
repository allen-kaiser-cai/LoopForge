#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LoopForge 分段链路编排助手（半自动）。

用法：
  python3 lf_orchestrator.py dev    --issue iss-zt-7904 --user 5
  python3 lf_orchestrator.py release --issue iss-zt-7904 --branch feature/xxx --user 1
"""
import argparse, json, urllib.request, urllib.error, os, re

BASE = os.environ.get("LF_BASE", "http://127.0.0.1:8090")
TOKEN = os.environ.get("LF_TOKEN", "")

def call(path, method="GET", body=None):
    req = urllib.request.Request(BASE + path, method=method,
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
        data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400]


# 环境线配置（来自《SSP环境分支说明》+ 明公补充：惠企添利测试分支为 uat-惠企添利）

# 服务仓选择：接口路径优先，其次按关键词映射；命中不到就只预置 0 个，由员工自行 clone。
SERVICE_REPOS = {
    "sspinteractactivity": "sspinteractactivity-project",
    "ssporder": "ssporder-project",
    "sspuser": "sspuser-project",
    "sspchannel": "sspchannel-project",
    "sspmerchant": "sspmerchant-project",
    "sspmall": "sspmall-project",
    "sspcustomized": "sspcustomized-project",
    "sspgoods": "sspgoods-project",
    "sspdatareport": "sspdatareport-project",
    "sspstoredcard": "sspstoredcard-project",
    "ssppopular": "ssppopular-project",
    "sspwidget": "sspwidget-project",
    "sspmarketingactivity": "sspmarketingactivity-project",
    "ssperp": "ssp-erp",
    "ssp-third-api-sdk": "sspthirdapisdk-project",
    "sspschedule": "ssp-ag-schedule-project",
}
KEYWORDS = [
    (["订单", "下单", "支付", "退款"], "ssporder-project"),
    (["用户", "登录", "实名", "账号", "会员"], "sspuser-project"),
    (["库存", "盘点", "出入库", "券码", "卡券", "批销", "福利", "发放", "核销", "权益"], "sspinteractactivity-project"),
    (["商户", "门店", "供应商"], "sspmerchant-project"),
    (["商城", "商品", "sku", "spu"], "sspmall-project"),
    (["渠道", "开户", "渠道商"], "sspchannel-project"),
    (["营销", "活动", "优惠券", "满减", "抽奖"], "sspmarketingactivity-project"),
    (["报表", "统计", "对账", "结算"], "sspdatareport-project"),
    (["储值", "余额", "钱包"], "sspstoredcard-project"),
    (["热门", "排行", "积分"], "ssppopular-project"),
    (["组件", "页面配置", "装修"], "sspwidget-project"),
    (["定制", "客户定制"], "sspcustomized-project"),
    (["erp", "进销存", "采购", "财务"], "ssp-erp"),
    (["三方", "第三方", "开放平台"], "sspthirdapisdk-project"),
    (["定时", "调度", "任务"], "ssp-ag-schedule-project"),
]

def _select(text):
    picked = []
    for m in re.finditer(r"/?(ssp[a-z0-9-]*?)-service", text):
        repo = SERVICE_REPOS.get(m.group(1))
        if repo and repo not in picked:
            picked.append(repo)
    for words, repo in KEYWORDS:
        if any(w.lower() in text.lower() for w in words) and repo not in picked:
            picked.append(repo)
    return picked

def select_candidate_repos(text, override=None, title=""):
    # title-first：标题命中优先，避免描述里的旁支词汇干扰
    if override:
        return [x.strip() for x in override.split(",") if x.strip()]
    picked = _select(title or "")
    if not picked:
        picked = _select(text or "")
    return picked[:3]

LINES = {
    "standard":    {"base": "master", "test": "test"},
    "hecheng":     {"base": "master-禾城农商行", "test": "test-禾城农商行"},
    "tongxiang":   {"base": "master-桐乡信创", "test": ""},
    "huiqitianli": {"base": "master-惠企添利", "test": "uat-惠企添利"},
    "alumni":      {"base": "master-202601-alumniPlatform", "test": ""},
    "zyzx":        {"base": "dev_zyzx", "test": "dev_test_zyzx"},
    "sanwang":     {"base": "dev_zyzx", "test": "dev_test_zyzx"},  # 三网 = 资源中心
    "veteran":     {"base": "dev_veteran", "test": ""},
    # 奥吉通代码已迁移到云效 Codeup，本平台不处理该客户的 bug
    "aojitong":    {"disabled": True, "note": "奥吉通代码已迁移云效，本平台不处理"},
}

def line_footer(line):
    cfg = LINES.get(line or "standard")
    if not cfg:
        return "", ""
    if cfg.get("disabled"):
        raise SystemExit(f"环境线 {line} 已停用：{cfg.get('note','')}")
    base, test = cfg["base"], cfg["test"]
    return (f"\n\n## 环境线\n\nLINE={line or 'standard'}\nBASE_BRANCH={base}\nTEST_BRANCH={test}\n"), line or "standard"

def issue(issue_id):
    st, res = call("/api/issues?limit=500")
    items = json.loads(res) if st == 200 else []
    if isinstance(items, dict):
        items = items.get("items") or []
    for i in items:
        if i.get("id") == issue_id:
            return i
    return {}

def artifact_text(run_id, name):
    st, res = call(f"/api/runs/{run_id}")
    if st != 200:
        return ""
    run = json.loads(res)
    for a in run.get("artifacts") or []:
        if a.get("name") == name:
            st2, txt = call(f"/api/runs/{run_id}/artifacts/{a['id']}")
            if st2 == 200:
                return txt
    return ""

def latest_success_run(issue_id, workflow_prefix):
    st, res = call("/api/runs?limit=200")
    runs = json.loads(res) if st == 200 else []
    if isinstance(runs, dict):
        runs = runs.get("items") or []
    cands = [r for r in runs if r.get("issueId") == issue_id
             and (r.get("workflowId") or "").startswith(workflow_prefix)
             and r.get("status") == "succeeded"]
    cands.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    return cands[0] if cands else {}


def dispatch(issue_id, workflow_id):
    st, res = call(f"/api/issues/{issue_id}/dispatch", "POST", {"workflowId": workflow_id})
    if st == 409 and "已经跑过" in (res or ""):
        st, res = call(f"/api/issues/{issue_id}/dispatch", "POST", {"workflowId": workflow_id, "rerun": True})
    return st, res


def previous_feedback(issue_id, workflow_prefix):
    """取同一工作项最近一次运行里节点留下的反馈/错误，供重跑时继承。"""
    st, res = call("/api/runs?limit=200")
    runs = json.loads(res) if st == 200 else []
    if isinstance(runs, dict):
        runs = runs.get("items") or []
    cands = [r for r in runs if (r.get("workflowId") or "").startswith(workflow_prefix)
             and r.get("status") in ("failed", "cancelled")]
    cands.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    for item in cands[:10]:
        st2, res2 = call(f"/api/runs/{item['id']}")
        if st2 != 200:
            continue
        full = json.loads(res2)
        if ((full.get("executionContext") or {}).get("issueId")) != issue_id:
            continue
        notes = []
        for nid, node in (full.get("nodes") or {}).items():
            if not isinstance(node, dict):
                continue
            fb = (node.get("feedback") or "").strip()
            err = (node.get("error") or "").strip()
            if fb:
                notes.append(f"- 节点 {nid} 反馈：{fb[:1500]}")
            elif err:
                notes.append(f"- 节点 {nid} 错误：{err[:600]}")
        if notes:
            return "\n\n## 上一轮运行反馈（重跑需一并处理）\n\n" + "\n".join(notes[:5])
    return ""

def cmd_design(args):
    it = issue(args.issue)
    text = " ".join([str(it.get("title") or ""), str(it.get("description") or "")])
    repos = select_candidate_repos(text, args.repos)
    print("候选仓库:", repos or "（无命中，工作区不预置仓库，由员工自行 clone）")
    # 按名称查仓库 id
    st, res = call("/api/repositories?projectId=" + str(it.get("projectId")))
    rows = json.loads(res) if st == 200 else []
    if isinstance(rows, dict):
        rows = rows.get("items") or []
    by_name = {r.get("name"): r.get("id") for r in rows if r.get("name")}
    repo_ids = [by_name[r] for r in repos if by_name.get(r)]
    footer, line = line_footer(args.line)
    desc = (it.get("description") or "") + footer
    body = {"id": args.issue, "projectId": it.get("projectId"), "title": it.get("title"),
            "description": desc, "status": "open", "priority": it.get("priority") or "high",
            "workflowId": args.workflow, "assigneeUserId": args.user,
            "branchLine": line, "repositoryIds": repo_ids}
    print("update issue:", call("/api/issues", "PUT", body)[0], "repos:", len(repo_ids))
    st, res = dispatch(args.issue, args.workflow)
    print("dispatch design:", st, res[:160])
    return 0 if st == 201 else 1

def cmd_dev(args):
    it = issue(args.issue)
    if not it:
        print("issue not found"); return 2
    prev = latest_success_run(args.issue, "ssp-bug-clarify")
    upstream = ""
    if prev:
        req = artifact_text(prev["id"], "requirement")
        idx = artifact_text(prev["id"], "evidence-index")
        upstream = (f"\n\n## 上游澄清产物（运行 {prev['id']}）\n\n"
                    + (idx.strip()[:4000] + "\n\n" if idx.strip() else "")
                    + req.strip()[:20000])
        print(f"使用上游澄清运行 {prev['id']}：requirement {len(req)} 字节，evidence {len(idx)} 字节")
    footer, line = line_footer(args.line)
    inherited = previous_feedback(args.issue, "ssp-bug-dev")
    if inherited:
        print("已继承上一轮反馈")
    desc = (it.get("description") or "") + upstream + inherited + footer
    body = {"id": args.issue, "projectId": it.get("projectId"), "title": it.get("title"),
            "description": desc, "status": "open", "priority": it.get("priority") or "high",
            "workflowId": "ssp-bug-dev", "assigneeUserId": args.user,
            "branchLine": line, "repositoryIds": it.get("repositoryIds")}
    st, res = call("/api/issues", "PUT", body)
    print("update issue:", st, res[:120])
    st, res = dispatch(args.issue, "ssp-bug-dev")
    print("dispatch dev:", st, res[:200])
    return 0 if st == 201 else 1


def run_work_branch(issue_id):
    """取最近一次成功的开发段运行所登记的 workBranch（与平台记录一致）。

    运行列表的摘要不带 issueId，所以先按 workflow 过滤，再读详情核对归属。
    """
    st, res = call("/api/runs?limit=200")
    runs = json.loads(res) if st == 200 else []
    if isinstance(runs, dict):
        runs = runs.get("items") or []
    cands = [r for r in runs if (r.get("workflowId") or "").startswith("ssp-bug-dev")
             and r.get("status") == "succeeded"]
    cands.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    for item in cands[:20]:
        st2, res2 = call(f"/api/runs/{item['id']}")
        if st2 != 200:
            continue
        full = json.loads(res2)
        owned = ((full.get("executionContext") or {}).get("issueId")) == issue_id
        if not owned:
            continue
        for repo in full.get("repositories") or []:
            branch = (repo.get("workBranch") or "").strip()
            if branch:
                return branch, item["id"]
    return "", ""

def cmd_release(args):
    branch = args.branch
    if not branch:
        branch, run_id = run_work_branch(args.issue)
        if branch:
            print(f"自动使用平台登记的工作分支：{branch}（来自运行 {run_id}）")
        else:
            print("未找到已登记的工作分支，请用 --branch 显式指定"); return 2
    it = issue(args.issue)
    footer, line = line_footer(args.line)
    inherited = previous_feedback(args.issue, "ssp-bug-release")
    if inherited:
        print("已继承上一轮发布反馈")
    desc = (it.get("description") or "") + f"\n\n## 来源分支\n\nBRANCH={branch}\n" + inherited + footer
    body = {"id": args.issue, "projectId": it.get("projectId"), "title": it.get("title"),
            "description": desc, "status": "open", "priority": it.get("priority") or "high",
            "workflowId": "ssp-bug-release", "assigneeUserId": args.user,
            "branchLine": line, "repositoryIds": it.get("repositoryIds")}
    st, res = call("/api/issues", "PUT", body)
    print("update issue:", st, res[:120])
    st, res = dispatch(args.issue, "ssp-bug-release")
    print("dispatch release:", st, res[:200])
    return 0 if st == 201 else 1

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["dev", "release", "design"])
    ap.add_argument("--issue", required=True)
    ap.add_argument("--user", type=int, required=True, help="责任人用户 ID（5=马俊杰）")
    ap.add_argument("--branch", default="", help="release 模式的来源分支")
    ap.add_argument("--line", default="standard", help="环境线：standard/hecheng/aojitong/tongxiang/huiqitianli/alumni/zyzx/veteran")
    ap.add_argument("--workflow", default="ssp-design-interactive", help="design 模式使用的流程")
    ap.add_argument("--repos", default="", help="design 模式手工指定仓库（逗号分隔）")
    args = ap.parse_args()
    if args.mode == "design":
        return cmd_design(args)
    return cmd_dev(args) if args.mode == "dev" else cmd_release(args)

if __name__ == "__main__":
    raise SystemExit(main())
