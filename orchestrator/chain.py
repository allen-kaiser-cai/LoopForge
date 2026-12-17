#!/usr/bin/env python3
"""LoopForge 三段式自动衔接：澄清→开发→发布；发布失败→重派开发。"""
import json
import re, os, sys, time, urllib.request, urllib.error

BASE = os.environ.get("LF_BASE", "http://127.0.0.1:8090")
TOKEN = os.environ.get("LF_TOKEN", "")
STATE = "/opt/lf-orchestrator/chain-state.json"
SUFFIX = os.environ.get("LF_CHAIN_SUFFIX", "")  # 空=生产版，"-weekend"=周末自测版

CLARIFY = "ssp-bug-clarify" + SUFFIX
DEV = "ssp-bug-dev-v2"
RELEASE = "ssp-bug-release-v2" + SUFFIX
# 发布段按 bug 类型分流：前端 bug 走前端审批人，后端 bug 走项目组长
RELEASE_FE = {
    "ssp": "ssp-bug-release-fe",
    "erp": "erp-bug-release-fe",
}
PROJECT_FLOWS = {
    "ssp": {"clarify": "ssp-bug-clarify", "quick_fix": "ssp-bug-quick-fix", "dev": "ssp-bug-dev-v2",
            "release_test": "ssp-bug-release-test",
            "release": "ssp-bug-release-v2", "release_fe": "ssp-bug-release-fe"},
    "erp": {"clarify": "erp-bug-clarify", "quick_fix": "erp-bug-quick-fix", "dev": "erp-bug-dev-v2",
            "release_test": "erp-bug-release-test",
            "release": "erp-bug-release", "release_fe": "erp-bug-release-fe"},
    "platform": {"clarify": "platform-bug-clarify", "quick_fix": "platform-bug-quick-fix", "dev": "platform-bug-dev-v2",
            "release_test": "platform-bug-release-test",
                 "release": "platform-bug-release-v2", "release_fe": "platform-bug-release-fe"},
    "robot": {"clarify": "robot-bug-clarify", "quick_fix": "robot-bug-quick-fix", "dev": "robot-bug-dev-v2",
            "release_test": "robot-bug-release-test",
              "release": "robot-bug-release-v2", "release_fe": "robot-bug-release-fe"},
}

def flows_for(issue):
    pid = str(issue.get("projectId") or "ssp")
    return PROJECT_FLOWS.get(pid, PROJECT_FLOWS["ssp"])

FRONTEND_KEYWORDS = ("前端", "页面", "按钮", "样式", "显示", "白屏", "弹窗", "输入框", "小程序", "H5", "布局")
# 强后端信号：命中这些词时，标题/描述里的“页面”等词通常只是现象描述，不能据此判为前端流程。
BACKEND_KEYWORDS = ("xxljob", "jobinfo", "超时", "接口", "500", "502", "异常", "exception", "traceid",
                    "数据库", "sql", "日志", "服务", "调度", "mq", "redis", "事务", "定时任务", "后端")

def is_frontend_issue(issue):
    title = str(issue.get("title") or "")
    desc = str(issue.get("description") or "")
    text = title + " " + desc
    if "[前端bug]" in text or "改派:frontend" in text or "前端改派（自动）" in text:
        return True
    low = text.lower()
    if any(k.lower() in low for k in BACKEND_KEYWORDS):
        return False
    # 标题优先：标题没有前端特征时，不因描述里一句“页面提示”就判前端。
    if any(k.lower() in title.lower() for k in FRONTEND_KEYWORDS):
        return True
    if any(k.lower() in desc.lower() for k in FRONTEND_KEYWORDS):
        return True
    return False


PRODUCTION_MARKERS = ("线上bug", "线上BUG", "线上问题", "生产bug", "生产缺陷", "【线上", "「线上", "生产环境", "线上环境")


SSP_FRONTEND_REPOS = (
    (("商户管理", "商户后台", "商户", "商家"), "sspsatisfyadmin-front"),
    (("超级管理", "超级管理员", "运营后台"), "sspsuperadmin-front"),
    (("商城", "积分商城", "奈雪", "商品"), "sspmall-front"),
    (("定制", "客户定制"), "sspcustomized-front"),
)

def ssp_frontend_candidate_repos(text):
    names = ["sspadmin-front"]
    for words, repo in SSP_FRONTEND_REPOS:
        if any(w in (text or "") for w in words) and repo not in names:
            names.append(repo)
    return names

def delivery_scope(issue):
    """按禅道标识判断发布范围：线上问题=production，其余=test（仅测试环境）。"""
    text = (issue.get("title") or "") + " " + (issue.get("description") or "")
    if "[仅测试环境]" in text or "deliveryScope=test" in text:
        return "test"
    if "[生产上线]" in text or "deliveryScope=production" in text:
        return "production"
    for m in PRODUCTION_MARKERS:
        if m in text:
            return "production"
    return "test"

def release_workflow(issue):
    f = flows_for(issue)
    if delivery_scope(issue) == "test":
        return f.get("release_test") or f["release"]
    return f["release_fe"] if is_frontend_issue(issue) else f["release"]

def api(path, method="GET", body=None):
    req = urllib.request.Request(BASE + path, method=method,
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
        data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]


# ── 澄清段 confirm 节点「条件自动放行」（规则 v1，2026-12-09）────────────────
# 判据：clarify 判定 pass 且无 actionRequired，且不是返工轮。
# 返工轮（工作项描述里带「开发段打回」）一律保留人工：测试补完材料再点通过。
# 开关 LF_AUTOPASS：off（默认，不动作）| shadow（只记日志，不改流程）| on（真放行）
AUTOPASS = (os.environ.get("LF_AUTOPASS") or "off").strip().lower()
AUTOPASS_TOKEN = os.environ.get("LF_AUTOPASS_TOKEN") or ""
AUTOPASS_NOTE = ("AUTO 自动放行：澄清判定 pass 且无待补项（规则 v1；如需补材料请在开发段打回，"
                 "该轮会自动转人工由测试补充后点通过）")
_AP_LAST = {}


def api_as(token, path, method="GET", body=None):
    req = urllib.request.Request(BASE + path, method=method,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]


def autopass_verdict(run, issue):
    """纯判定：返回 (是否可自动放行, 原因)。不做任何写操作，便于影子模式与单测。"""
    if not (run.get("workflowId") or "").endswith("-bug-clarify"):
        return False, "非澄清段"
    nodes = run.get("nodes") or {}
    confirm = nodes.get("confirm") or {}
    if confirm.get("status") != "waiting_approval":
        return False, "confirm 不在待审批"
    if "开发段打回" in (issue.get("description") or ""):
        return False, "返工轮：开发已打回，需测试补材料"
    gate = (nodes.get("clarify") or {}).get("gateResult") or {}
    decision = (gate.get("decision") or "").strip().lower()
    if decision != "pass":
        return False, "clarify 判定=%s" % (decision or "空")
    if (gate.get("actionRequired") or "").strip():
        return False, "clarify 有待办项(actionRequired)"
    return True, "pass 且无待补项"


def autopass_tick(run_stub):
    """等待确认的澄清段运行：满足判据则用系统账号代点通过。"""
    if AUTOPASS not in ("on", "shadow"):
        return False
    rid = run_stub.get("id")
    if not (run_stub.get("workflowId") or "").endswith("-bug-clarify"):
        return False
    issue_id = (run_stub.get("executionContext") or {}).get("issueId") or ""
    if not issue_id:
        return False
    st_i, ires = api("/api/issues/" + issue_id)
    issue = (ires.get("issue") or ires) if st_i == 200 else {}
    st_r, full = api("/api/runs/" + rid)
    if st_r != 200:
        return False
    ok, why = autopass_verdict(full, issue)
    if not ok:
        if _AP_LAST.get(rid) != why:          # 同一原因只打一次，避免每分钟刷屏
            print("autopass skip", issue_id, rid, why)
            _AP_LAST[rid] = why
        return False
    _AP_LAST.pop(rid, None)
    if AUTOPASS == "shadow":
        print("autopass WOULD pass", issue_id, rid, why)
        return True
    if not AUTOPASS_TOKEN:
        print("autopass off: 缺少 LF_AUTOPASS_TOKEN", file=sys.stderr)
        return False
    st, res = api_as(AUTOPASS_TOKEN, "/api/runs/%s/approve" % rid, "POST",
                     {"nodeId": "confirm", "context": AUTOPASS_NOTE})
    if st == 200:
        print("autopass DONE", issue_id, rid, why)
        return True
    print("autopass FAILED", issue_id, rid, st, res, file=sys.stderr)
    return False


def load_state():
    try: return json.load(open(STATE))
    except Exception: return {}

def save_state(s):
    json.dump(s, open(STATE, "w"))


def inject_evidence_node(issue_id, issue_title, dev_workflow=None):
    """派发开发段前，把 bug 号写进 fetch-evidence 脚本，保证证据落到执行机工作区。"""
    import re
    m = re.search(r"禅道#(\d+)", issue_title or "")
    if not m:
        return
    bug = m.group(1)
    dev_workflow = dev_workflow or DEV
    st, res = api("/api/workflows/" + dev_workflow)
    if st != 200:
        return
    wf = json.loads(res) if isinstance(res, str) else res
    script = ('UHOME=$(eval echo ~$(id -un)); '
              'set -a; . "$UHOME/.lf-tools/zt.env"; set +a; '
              f'python3 "$UHOME/.lf-tools/zt_evidence.py" --bug {bug} --out .agentflow/inputs/evidence/{bug}')
    changed = False
    for n in wf.get("nodes") or []:
        if n.get("id") == "fetch-evidence" and n.get("script") != script:
            n["script"] = script
            changed = True
    if not changed:
        return
    for k in ["createdAt", "updatedAt", "owner", "tags", "publishedRevision"]:
        wf.pop(k, None)
    api("/api/workflows", "PUT", wf)
    st2, res2 = api("/api/workflows/" + DEV)
    if st2 == 200:
        rev = (json.loads(res2) if isinstance(res2, str) else res2).get("revision")
        if rev:
            api(f"/api/workflows/{dev_workflow}/publish", "POST", {"revision": rev})
    print("evidence injected for bug", bug)



ROBOT_BACKEND = ("robot-business-project", "robot-api-project")
ROBOT_FRONTEND = ("robotbusinessadmin-front", "robotadmin-front")
ROBOT_UI_HINTS = ("页面", "列表", "弹窗", "按钮", "样式", "布局", "显示", "图标", "排版", "对比度", "主题", "筛选", "标签", "输入框", "换行", "溢出", "地图")
ROBOT_BACKEND_HINTS = ("接口", "报错", "任务", "巡检", "报警", "远程维护", "调度", "设备", "无人机", "电量", "离线", "在线", "数据", "计划", "面积")

def robot_candidate_repos(text):
    """机器人项目候选仓库：按关键词给前后端常用仓库，设计阶段再按方案收敛。"""
    names = []
    if any(k in text for k in ROBOT_BACKEND_HINTS):
        names += list(ROBOT_BACKEND)
    if any(k in text for k in ROBOT_UI_HINTS):
        names += list(ROBOT_FRONTEND)
    if not names:
        names = list(ROBOT_BACKEND) + list(ROBOT_FRONTEND)
    out = []
    for n in names:
        if n not in out:
            out.append(n)
    return out

def apply_candidate_repos(issue_id, issue):
    """按 bug 内容选择候选仓库，避免所有 bug 都挂同一个默认仓库。"""
    try:
        import lf_orchestrator as orch
        # 手工（或已修复）绑定的仓库优先，不用关键词候选覆盖；候选只用于空绑定的新单。
        if issue.get("repositoryIds") or issue.get("repositoryId"):
            return
        text = " ".join([str(issue.get("title") or ""), str(issue.get("description") or "")])
        if (issue.get("projectId") or "") == "robot":
            names = robot_candidate_repos(text)
        else:
            names = orch.select_candidate_repos(text)
            if (issue.get("projectId") or "") == "ssp" and is_frontend_issue(issue):
                names = ssp_frontend_candidate_repos(text)
                names = [n for n in names if n not in names[:names.index(n)]]
        if not names:
            return
        st, rows = api("/api/repositories?projectId=" + str(issue.get("projectId") or "ssp"))
        if st != 200:
            return
        items = rows.get("items") if isinstance(rows, dict) else rows
        by_name = {r.get("name"): r.get("id") for r in (items or [])}
        ids = [by_name[n] for n in names if by_name.get(n)]
        if not ids:
            return
        body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
                "description": issue.get("description"), "status": "open",
                "priority": issue.get("priority") or "high", "workflowId": flows_for(issue)["dev"],
                "assigneeUserId": issue.get("assigneeUserId") or 1,
                "branchLine": issue.get("branchLine") or "standard", "repositoryIds": ids,
                "baseBranch": issue.get("baseBranch") or "",
                "repositoryBranches": issue.get("repositoryBranches") or {}}
        st2, _ = api("/api/issues", "PUT", body)
        print("repos applied", names, st2)
    except Exception as e:
        print("repo select skipped:", e)


def force_issue_open(issue_id, workflow=None):
    """审批完成或状态异常时，把工作项强制置为 open 并绑定目标流程，确保能派发下一段。"""
    st, res = api(f"/api/issues/{issue_id}")
    if st != 200:
        return False
    issue = (res.get("issue") or res)
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": issue.get("description"), "status": "open",
            "priority": issue.get("priority") or "high",
            "workflowId": workflow or issue.get("workflowId"),
            "assigneeUserId": issue.get("assigneeUserId") or 1,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {}}
    st2, _ = api("/api/issues", "PUT", body)
    return st2 == 200


def has_active_run(issue_id, workflow_id):
    """检查需求下是否已有该流程的运行，避免自动衔接与人工派发重复创建。"""
    st, res = api("/api/runs?limit=50")
    if st != 200:
        return False
    items = res.get("items", []) if isinstance(res, dict) else (res or [])
    for r in items:
        if (r.get("executionContext") or {}).get("issueId") != issue_id:
            continue
        if r.get("workflowId") != workflow_id:
            continue
        if r.get("status") in ("running", "waiting", "waiting_approval", "queued"):
            return True
    return False

def dispatch(issue_id, workflow, rerun=False):
    """首次派发不带 rerun；已跑过才带 rerun。自动兼容两种 400/409。"""
    attempts = []
    if rerun:
        attempts = [True, False]
    else:
        attempts = [False, True]
    last = None
    # 先把工作项置为 open 并绑定目标流程，避免审批完成后状态/流程绑定不一致导致 400/409
    force_issue_open(issue_id, workflow)
    for flag in attempts:
        body = {"workflowId": workflow}
        if flag: body["rerun"] = True
        st, res = api(f"/api/issues/{issue_id}/dispatch", "POST", body)
        if st == 201:
            return st, res
        last = (st, res)
        if st in (400, 409):
            try: api(f"/api/issues/{issue_id}/reopen", "POST", {})
            except Exception: pass
            force_issue_open(issue_id, workflow)
        else:
            break
    return last or (0, "")



DEV_RETRY_LIMIT = 3

def dev_failure_count(issue_id):
    st, res = api("/api/runs?limit=100")
    if st != 200:
        return 0
    items = res.get("items", []) if isinstance(res, dict) else (res or [])
    n = 0
    import datetime
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)
    for r in items:
        if (r.get("executionContext") or {}).get("issueId") != issue_id:
            continue
        if not r.get("workflowId", "").endswith("bug-dev-v2") or r.get("status") != "failed":
            continue
        ts = str(r.get("updatedAt") or "")
        try:
            dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except Exception:
            continue
        if dt >= cutoff:
            n += 1
    return n


FRONTEND_OWNERS = {"gaoyanfeng": 8, "liyongfeng": 9}

def frontend_owner_for(issue):
    text = ((issue.get("title") or "") + " " + (issue.get("description") or ""))
    h5_keys = ("h5", "小程序", "公众号", "移动端", "微信", "app", "手机端", "触屏")
    lowered = text.lower()
    if any(k in lowered for k in h5_keys):
        return "liyongfeng"
    return "gaoyanfeng"


def has_any_active_run(issue_id):
    """该工作项下是否有任意进行中的运行（不限工作流）。"""
    st, res = api("/api/runs?limit=100")
    if st != 200:
        return False
    items = res.get("items", []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
    for r in items:
        if (r.get("executionContext") or {}).get("issueId") != issue_id:
            continue
        if r.get("status") in ("running", "waiting", "waiting_approval", "queued"):
            return True
    return False


def dev_run_release_risk(run_id):
    """检查开发段是否可以进入发布段：门禁必须全部 pass，且推送节点不能是“未推送”。"""
    st, d = api(f"/api/runs/{run_id}")
    if st != 200:
        return "无法读取开发段运行状态"
    nodes = d.get("nodes") or {}
    for nid in ("design", "implement", "push_branch"):
        n = nodes.get(nid) or {}
        if not n:
            continue
        gate = n.get("gateResult") or {}
        decision = (gate.get("decision") or "").strip().lower()
        if decision and decision != "pass":
            return f"节点 {nid} 的门禁结论为 {decision}：{(gate.get('reason') or '')[:160]}"
    pb = nodes.get("push_branch") or {}
    text = (str(pb.get("output") or "") + " " + str(pb.get("error") or "")).lower()
    # 多仓场景下，未变更的仓库也会写“未推送”，不能据此判定整单没推送。
    # 只有「完全没有任何仓库推送成功」才算风险。
    pushed_any = ("已推送" in text) or ("pushed:" in text) or ("push ok" in text)
    if (not pushed_any) and ("not pushed" in text or "未推送" in text):
        return "推送节点报告未推送任何代码（NOT PUSHED）"
    err = str(pb.get("error") or "")
    if "无法执行推送" in err or "no commit" in text or "无 commit" in err:
        return "推送节点无代码可推：" + err[:160]
    return ""

def dev_reassign_target(run_id):
    """从开发段运行的节点产物/结果里识别改派目标。"""
    st, run = api(f"/api/runs/{run_id}")
    if st != 200:
        return ""
    for node in (run.get("nodes") or {}).values():
        if not isinstance(node, dict):
            continue
        blob = (str(node.get("output") or "") + " " + str(node.get("error") or "") + " " +
                str(node.get("feedback") or "") + " " + str(node.get("result") or ""))
        m = re.search(r"REASSIGN:user:([A-Za-z0-9_.-]+)", blob)
        if m:
            return "user:" + m.group(1)
        if "REASSIGN:backend" in blob or "改派:backend" in blob:
            return "backend"
        if "REASSIGN:frontend" in blob or "改派:frontend" in blob:
            return "frontend"
    return ""

def reassign_frontend(issue_id, run_id):
    """设计阶段判定为前端问题：改责任人、打前端标记、重派开发段。"""
    st, res = api(f"/api/issues/{issue_id}")
    if st != 200:
        return 0, "issue fetch failed"
    issue = (res.get("issue") or res)
    owner = frontend_owner_for(issue)
    user_id = FRONTEND_OWNERS.get(owner, 8)
    desc = issue.get("description") or ""
    note = "\n\n## 前端改派（自动）\n\n- 判定：设计阶段确认根因在前端\n- 来源运行：" + run_id + "\n- 改派给：" + owner + "\n"
    if "[前端bug]" not in desc:
        desc = "[前端bug]\n" + desc
    if "前端改派（自动）" not in desc:
        desc += note
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": desc, "status": "open", "priority": issue.get("priority") or "high",
            "workflowId": flows_for(issue)["dev"], "assigneeUserId": user_id,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {}}
    st2, _ = api("/api/issues", "PUT", body)
    if st2 != 200:
        return st2, "issue update failed"
    return dispatch(issue_id, flows_for(issue)["dev"], rerun=True)



def user_login_by_id(uid):
    try:
        uid = int(uid or 0)
    except Exception:
        return ""
    if uid <= 0:
        return ""
    st, res = api("/api/users")
    if st != 200:
        return ""
    items = res.get("items", []) if isinstance(res, dict) else (res or [])
    for u in items:
        if int(u.get("id") or 0) == uid:
            return (u.get("loginName") or "").strip()
    return ""


def issue_missing_work_branches(issue):
    """测试环境缺陷必须指定已有工作分支；返回缺失的仓库 ID。"""
    ids = issue.get("repositoryIds") or []
    if not ids:
        return []
    branches = issue.get("repositoryBranches") or {}
    base = (issue.get("baseBranch") or "").strip()
    missing = []
    for rid in ids:
        b = (branches.get(rid) or "").strip()
        if not b and len(ids) == 1:
            b = base
        if not b:
            missing.append(rid)
    return missing


def branch_fill_text(issue_id, issue):
    return ("### 测试环境缺陷需要补充修复分支\n\n"
            "工作项：" + issue_id + "\n\n"
            "请开发在平台工作项编辑页填写每个仓库的「工作分支」（原需求的开发分支），不要新建分支、不要从 master 重建。\n\n"
            "填写后链路会自动派发开发段。")

def user_id_by_login(login):
    st, res = api("/api/users")
    if st != 200:
        return 0
    items = res.get("items", []) if isinstance(res, dict) else (res or [])
    for u in items:
        if (u.get("loginName") or "").strip().lower() == login.strip().lower():
            return int(u.get("id") or 0)
    return 0


BACKEND_LEAD = {"ssp": "majunjie", "erp": "liuqiang", "platform": "liangzhuang", "robot": "liangzhuang"}

def reassign_backend(issue_id, run_id):
    """前端排查发现是后端问题时，改派给对应项目的后端负责人。"""
    st, res = api(f"/api/issues/{issue_id}")
    if st != 200:
        return st, "issue fetch failed"
    issue = (res.get("issue") or res)
    login = BACKEND_LEAD.get((issue.get("projectId") or "").strip(), "")
    if not login:
        return 0, "no backend lead"
    return reassign_to_user(issue_id, run_id, login)

def reassign_to_user(issue_id, run_id, login):
    """设计阶段指定改派账号：改责任人并重派开发段。"""
    user_id = user_id_by_login(login)
    if not user_id:
        return 0, "user not found"
    st, res = api(f"/api/issues/{issue_id}")
    if st != 200:
        return 0, "issue fetch failed"
    issue = (res.get("issue") or res)
    desc = issue.get("description") or ""
    note = "\n\n## 人工改派（自动）\n\n- 改派账号：" + login + "\n- 来源运行：" + run_id + "\n"
    if "人工改派（自动）" not in desc:
        desc += note
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": desc, "status": "open", "priority": issue.get("priority") or "high",
            "workflowId": flows_for(issue)["dev"], "assigneeUserId": user_id,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {}}
    st2, _ = api("/api/issues", "PUT", body)
    if st2 != 200:
        return st2, "issue update failed"
    return dispatch(issue_id, flows_for(issue)["dev"], rerun=True)


def _close_issue_after_test(issue_id):
    st, res = api(f"/api/issues/{issue_id}")
    if st != 200:
        return
    issue = (res.get("issue") or res)
    desc = issue.get("description") or ""
    note = "\n\n## 测试环境验证完成（自动）\n\n- 仅测试环境缺陷，测试验收通过后流程结束；\n- 不提交上线 MR。\n"
    if "测试环境验证完成（自动）" not in desc:
        desc += note
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": desc, "status": "closed", "priority": issue.get("priority") or "high",
            "workflowId": issue.get("workflowId"),
            "assigneeUserId": issue.get("assigneeUserId") or 1,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {}}
    api("/api/issues", "PUT", body)

def is_rework_failure(run_id):
    st, run = api(f"/api/runs/{run_id}")
    if st != 200:
        return False
    for node in (run.get("nodes") or {}).values():
        if not isinstance(node, dict):
            continue
        msg = ((node.get("error") or "") + " " + (node.get("feedback") or "")).lower()
        if "rework" in msg or "打回" in msg:
            return True
    return False



def ding_alert(text, logins=("caiyihua",)):
    """向指定责任人发钉钉告警（复用 lf-notify 的应用凭据）。"""
    try:
        import urllib.parse
        env = {}
        for line in open("/opt/lf-notify/env"):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k] = v
        appkey, secret = env.get("DING_APPKEY", ""), env.get("DING_APPSECRET", "")
        if not (appkey and secret):
            print("ding_alert skipped: no appkey"); return
        users = json.load(open("/opt/lf-notify/ding-users.json"))
        ids = ",".join(users[l] for l in logins if users.get(l))
        if not ids:
            print("ding_alert skipped: no ding user"); return
        tok = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"https://oapi.dingtalk.com/gettoken?appkey={appkey}&appsecret={secret}")).read())["access_token"]
        body = json.dumps({"agent_id": appkey,
                           "msg": {"msgtype": "markdown",
                                   "markdown": {"title": "LoopForge 流程需要人工处理", "text": text}},
                           "to_all_user": False, "userid_list": ids}).encode()
        urllib.request.urlopen(urllib.request.Request(
            f"https://oapi.dingtalk.com/topapi/message/corpconversation/asyncsend_v2?access_token={tok}",
            data=body, headers={"Content-Type": "application/json"}))
        print("ding_alert sent:", logins)
    except Exception as e:
        print("ding_alert error:", e)

def notify_alert(issue_id, rid, risk):
    """开发段完成但被安全闸门拦下时告警：发给责任人 + 平台管理员。"""
    logins = ["caiyihua"]
    try:
        st, res = api(f"/api/issues/{issue_id}")
        if st == 200:
            issue = res.get("issue") or res
            uid = issue.get("assigneeUserId")
            st2, users = api("/api/users")
            if st2 == 200:
                lst = users if isinstance(users, list) else users.get("items", [])
                for u in lst:
                    if u.get("id") == uid and u.get("loginName"):
                        logins.insert(0, u["loginName"])
                        break
    except Exception as e:
        print("notify_alert lookup error:", e)
    text = ("### 开发段完成但被安全闸门拦下\n\n"
            f"- 工作项：`{issue_id}`\n- 运行：`{rid}`\n- 风险：{risk}\n\n"
            "流程已停在开发段之后，请人工确认后决定是否进入发布段。")
    try:
        ding_alert(text, tuple(dict.fromkeys(logins)))
    except Exception as e:
        print("notify_alert error:", e)


def failed_node_of(run_id):
    st, run = api(f"/api/runs/{run_id}")
    if st != 200:
        return "", "", ""
    for nid, node in (run.get("nodes") or {}).items():
        if isinstance(node, dict) and node.get("status") == "failed":
            return nid, (node.get("error") or "")[:800], (node.get("output") or "")[:400]
    return "", "", ""

def _set_issue_workflow(issue_id, issue, workflow_id):
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": issue.get("description"), "status": "open",
            "priority": issue.get("priority") or "high", "workflowId": workflow_id,
            "assigneeUserId": issue.get("assigneeUserId") or 1,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {}}
    api("/api/issues", "PUT", body)

def rework_to_clarify(issue_id, run_id):
    """开发段被打回（设计发现需求不清）→ 把返工原因写回工作项并重跑澄清段。"""
    st, run = api(f"/api/runs/{run_id}")
    if st != 200:
        return 0, "run fetch failed"
    notes = []
    for nid, node in (run.get("nodes") or {}).items():
        if not isinstance(node, dict):
            continue
        msg = (node.get("feedback") or "") + " " + (node.get("error") or "")
        if any(k in msg for k in ("打回", "返工", "待确认", "rework")):
            notes.append(f"- {nid}: {msg.strip()[:1200]}")
    st, res = api(f"/api/issues/{issue_id}")
    issue = (res.get("issue") or res) if st == 200 else {}
    desc = issue.get("description") or ""
    if notes:
        block = "\n\n## 开发段打回：需澄清的问题\n\n" + "\n".join(notes) + "\n"
        if "开发段打回：需澄清的问题" not in desc:
            desc += block
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": desc, "status": "open", "priority": issue.get("priority") or "high",
            "workflowId": flows_for(issue)["clarify"], "assigneeUserId": issue.get("assigneeUserId") or 1,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {}}
    api("/api/issues", "PUT", body)
    return dispatch(issue_id, flows_for(issue)["clarify"])


def copy_run_branches_to_issue(issue_id, run_id):
    """发布段必须复用开发段已推送的工作分支，避免用管理员身份新开分支。"""
    st, res = api("/api/runs/" + run_id)
    if st != 200:
        return
    run = res
    repos = run.get("repositories") or []
    branches = {r.get("repositoryId"): r.get("workBranch") for r in repos if r.get("repositoryId") and r.get("workBranch")}
    if not branches:
        return
    st2, ires = api(f"/api/issues/{issue_id}")
    if st2 != 200:
        return
    issue = ires.get("issue") or ires
    body = {k: issue.get(k) for k in ("id", "projectId", "title", "description", "status", "priority", "workflowId", "assigneeUserId", "branchLine", "repositoryIds", "repositoryId", "repositoryBranches")}
    body["repositoryBranches"] = branches
    if len(branches) == 1:
        body["baseBranch"] = next(iter(branches.values()))
    api("/api/issues", "PUT", body)


import datetime as _dt

L1_MAX_FILES = 2
L1_MAX_LINES = 50
L1_LOCK_FILES = {"pom.xml", "package-lock.json", "pnpm-lock.yaml", "yarn.lock"}


def api_raw(path):
    """读取非 JSON 响应（例如产物原文）。"""
    req = urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""


def l1_patch_files(patch_text):
    """解析 git diff：返回 {路径: 变动行数}。"""
    files = {}
    cur = None
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            idx = line.rfind(" b/")
            cur = line[idx + 3:].strip() if idx != -1 else line.split()[-1]
            files.setdefault(cur, 0)
        elif cur is None:
            continue
        elif line.startswith(("+++ ", "--- ", "@@", "index ", "new file", "deleted file", "similarity", "rename ", "Binary files", "\\ No newline")):
            continue
        elif line.startswith("+") or line.startswith("-"):
            files[cur] = files.get(cur, 0) + 1
    return files


def l1_forbidden_reason(path):
    low = path.lower()
    base = low.rsplit("/", 1)[-1]
    if "/entity/" in "/" + low or "/mapper/" in "/" + low or low.endswith(".sql"):
        return "触碰受限路径（entity/mapper/sql）"
    if base.startswith("application") and base.endswith(".properties"):
        return "修改了 application*.properties"
    if "/auth/" in "/" + low or "/security/" in "/" + low or "permission" in low or "authz" in low:
        return "触碰权限相关路径"
    return ""


def l1_limit_violation(run_id, issue):
    """检查 L1 改动是否超出限制；返回空串表示合规。"""
    repos = issue.get("repositoryIds") or []
    if len(repos) > 1:
        return "改动仓库数 %d 超过上限 1" % len(repos)
    st, run = api("/api/runs/" + run_id)
    if st != 200:
        return "无法读取运行以校验改动范围"
    art = None
    for a in (run.get("artifacts") or []):
        if (a.get("name") or "") == "change-patch" or (a.get("path") or "").endswith("change.patch"):
            art = a
            break
    if not art:
        return "未找到 change.patch，无法校验改动范围"
    st2, patch = api_raw("/api/runs/%s/artifacts/%s" % (run_id, art.get("id")))
    if st2 != 200 or not patch.strip():
        return "change.patch 为空或读取失败，无法校验改动范围"
    files = l1_patch_files(patch)
    if not files:
        return "change.patch 中没有可识别的改动"
    counted = {p: n for p, n in files.items() if p.rsplit("/", 1)[-1].lower() not in L1_LOCK_FILES}
    if len(counted) > L1_MAX_FILES:
        return "改动文件数 %d 超过上限 %d" % (len(counted), L1_MAX_FILES)
    total = sum(files.values())
    if total > L1_MAX_LINES:
        return "改动行数 %d 超过上限 %d" % (total, L1_MAX_LINES)
    for p in files:
        why = l1_forbidden_reason(p)
        if why:
            return "文件 %s：%s" % (p, why)
    return ""


def user_login_by_id(uid):
    try:
        st, users = api("/api/users")
        if st != 200:
            return ""
        lst = users if isinstance(users, list) else users.get("items", [])
        for u in lst:
            if u.get("id") == uid:
                return u.get("loginName") or ""
    except Exception:
        pass
    return ""


def upgrade_l1_to_l2(issue_id, reason):
    """L1 超限或失败：记录原因、升级为 L2 并派发澄清段。"""
    st, res = api("/api/issues/" + issue_id)
    if st != 200:
        return False
    issue = res.get("issue") or res
    desc = issue.get("description") or ""
    note = "\n\n## L1 快修超限，已自动升级 L2\n\n" + reason + "\n"
    if "已自动升级 L2" not in desc:
        desc += note
    body = {"id": issue_id, "projectId": issue.get("projectId"), "title": issue.get("title"),
            "description": desc, "status": "open", "priority": issue.get("priority") or "high",
            "workflowId": flows_for(issue)["clarify"], "assigneeUserId": issue.get("assigneeUserId") or 1,
            "branchLine": issue.get("branchLine") or "standard",
            "repositoryIds": issue.get("repositoryIds") or [],
            "baseBranch": issue.get("baseBranch") or "",
            "repositoryBranches": issue.get("repositoryBranches") or {},
            "fixMode": "L2", "modeUpgraded": True}
    st2, _ = api("/api/issues", "PUT", body)
    st3, _ = dispatch(issue_id, flows_for(issue)["clarify"])
    login = user_login_by_id(issue.get("assigneeUserId") or 0)
    logins = ["caiyihua"] + ([login] if login else [])
    try:
        ding_alert("### L1 快修超限，已自动升级 L2\n\n- 工作项：`%s`\n- 原因：%s\n\n已自动派发澄清段（L2 标准流程）。" % (issue_id, reason), tuple(dict.fromkeys(logins)))
    except Exception as e:
        print("l1 upgrade notify error", e)
    print("l1 upgraded to L2", issue_id, "put", st2, "dispatch", st3, "reason", reason)
    return st3 == 201

def main():
    state = load_state()
    st, res = api("/api/runs?limit=100")
    runs = res.get("items", []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
    for r in runs:
        rid = r.get("id"); wf = r.get("workflowId"); status = r.get("status")
        if status == "waiting":
            autopass_tick(r)   # 澄清段确认节点：材料齐全自动放行（LF_AUTOPASS 控制）
            continue
        if status not in ("succeeded", "failed"): continue
        key = f"{rid}:{status}"
        if state.get(key): continue
        issue_id = (r.get("executionContext") or {}).get("issueId") or ""
        if not issue_id: continue
        st2, ires = api(f"/api/issues/{issue_id}")
        issue = (ires.get("issue") or ires) if st2 == 200 else {}
        cur_wf = issue.get("workflowId")
        flows = flows_for(issue)
        handled = True
        if status == "succeeded" and wf == flows["clarify"]:
            inject_evidence_node(issue_id, issue.get("title"), flows["dev"])
            apply_candidate_repos(issue_id, issue)
            if has_active_run(issue_id, flows["dev"]):
                print("chain clarify->dev skipped (active dev run exists)", issue_id)
                st3 = 201
            else:
                st3, _ = dispatch(issue_id, flows["dev"])
            handled = st3 == 201
            print("chain clarify->dev", issue_id, flows["dev"], st3, "" if handled else "FAILED")
        elif status == "succeeded" and wf == flows.get("release_test") and delivery_scope(issue) == "test":
            _close_issue_after_test(issue_id)
            handled = True
            print("chain release(test) done, issue closed", issue_id)
        elif status == "succeeded" and wf == flows["dev"]:
            # 安全闸门：开发段虽然 succeeded，但节点门禁不是 pass（如 human/rework）
            # 或推送节点明确报告“无改动/未推送”时，不能自动进入发布段。
            risk = dev_run_release_risk(rid)
            if risk:
                akey = "alert:" + rid
                if not state.get(akey):
                    notify_alert(issue_id, rid, risk)
                    state[akey] = int(time.time())
                    state[key] = int(time.time())
                    save_state(state)
                    print("chain dev done but blocked:", issue_id, risk)
                handled = True
                continue
            if has_any_active_run(issue_id):
                print("chain dev->release skipped (active run exists)", issue_id)
                state[key] = int(time.time())
                save_state(state)
                handled = True
                continue
            copy_run_branches_to_issue(issue_id, rid)
            st_i, ires_i = api(f"/api/issues/{issue_id}")
            if st_i == 200:
                issue = ires_i.get("issue") or ires_i
            rel = release_workflow(issue)
            _set_issue_workflow(issue_id, issue, rel)
            print("release workflow:", rel, "frontend=", is_frontend_issue(issue))
            st3, _ = dispatch(issue_id, rel)
            handled = st3 == 201
            print("chain dev->release", issue_id, st3, "" if handled else "FAILED")
        elif status == "succeeded" and wf == flows.get("quick_fix"):
            violation = l1_limit_violation(rid, issue)
            if violation:
                upgrade_l1_to_l2(issue_id, violation)
                handled = True
            else:
                if has_any_active_run(issue_id):
                    print("chain quick-fix->release skipped (active run exists)", issue_id)
                    state[key] = int(time.time())
                    save_state(state)
                    handled = True
                    continue
                copy_run_branches_to_issue(issue_id, rid)
                st_i, ires_i = api(f"/api/issues/{issue_id}")
                if st_i == 200:
                    issue = ires_i.get("issue") or ires_i
                rel = release_workflow(issue)
                _set_issue_workflow(issue_id, issue, rel)
                st3, _ = dispatch(issue_id, rel)
                handled = st3 == 201
                print("chain quick-fix->release", issue_id, st3, "" if handled else "FAILED")
        elif status == "failed" and wf == flows["dev"]:
            target = dev_reassign_target(rid)
            if target.startswith("user:"):
                st3, _ = reassign_to_user(issue_id, rid, target.split(":", 1)[1])
                handled = st3 == 201
                print("chain dev->user reassign", issue_id, target, st3)
            elif target == "backend":
                st3, _ = reassign_backend(issue_id, rid)
                handled = st3 == 201
                print("chain dev->backend reassign", issue_id, st3)
            elif target == "frontend":
                st3, _ = reassign_frontend(issue_id, rid)
                handled = st3 == 201
                print("chain dev->frontend reassign", issue_id, st3)
            elif is_rework_failure(rid):
                st3, _ = rework_to_clarify(issue_id, rid)
                handled = st3 == 201
                print("chain dev->clarify (rework)", issue_id, st3)
            else:
                fails = dev_failure_count(issue_id)
                if fails >= DEV_RETRY_LIMIT:
                    ding_alert("### 开发段连续失败，已停止自动重试\n\n工作项：" + issue_id +
                               "\n\n失败次数：" + str(fails) +
                               "\n\n请检查执行机凭据/环境后人工重派开发段。", logins=("caiyihua",))
                    handled = True
                    print("chain dev retry limit reached", issue_id, fails)
                else:
                    st3, _ = dispatch(issue_id, flows["dev"])
                    handled = st3 == 201
                    print("chain dev retry (non-rework failure)", issue_id, st3)
        elif status == "failed" and wf == flows.get("quick_fix"):
            node_id, node_err, _ = failed_node_of(rid)
            login = user_login_by_id(issue.get("assigneeUserId") or 0)
            logins = ["caiyihua"] + ([login] if login else [])
            try:
                ding_alert("### L1 快修失败\n\n- 工作项：`%s`\n- 运行：`%s`\n- 节点：%s\n- 错误：%s\n\n请重试，或让责任人/组长用 ide_triage_choose 升级为 L2。" % (issue_id, rid, node_id, node_err[:400]), tuple(dict.fromkeys(logins)))
            except Exception as e:
                print("l1 failed notify error", e)
            handled = True
            print("chain quick-fix failed alert", issue_id, node_id)
        elif status == "failed" and wf in (flows["release"], flows["release_fe"]):
            node_id, node_err, _ = failed_node_of(rid)
            low = node_err.lower()
            platform_issue = ("artifact contract" in low) or ("file does not exist" in low) or \
                ("could not read username" in low) or ("git clone" in low) or \
                ("repository checkout" in low) or ("exit status 128" in low) or ("authentication" in low)
            if node_id in ("mr_test", "deliver", "sonar") or platform_issue:
                if platform_issue and node_id not in ("mr_test", "deliver", "sonar"):
                    node_id = node_id + "(产物/脚本异常)"
                # 合并/MR/扫描失败属于环境或代码冲突，交给人工处理，不重跑开发
                text = (f"### LoopForge 流程需要人工处理\n\n工作项：{issue_id}\n\n运行：{rid}\n\n"
                        f"失败节点：{node_id}\n\n错误：{node_err[:500]}\n\n"
                        f"处理建议：请人工检查测试分支合并冲突/MR 状态，解决后在平台重试发布段。")
                ding_alert(text, logins=("caiyihua",))
                print("chain alert human (release node)", issue_id, node_id)
            else:
                st3, _ = dispatch(issue_id, flows["dev"])
                print("chain release->dev (rework)", issue_id, node_id, st3)
        if handled:
            state[key] = int(time.time())
            state.pop("retry:" + key, None)
        else:
            n = state.get("retry:" + key, 0) + 1
            state["retry:" + key] = n
            if n >= 5:
                state[key] = int(time.time())
            print("chain retry scheduled", key, "attempt", n)
        save_state(state)

if __name__ == "__main__":
    try: main()
    except Exception as e:
        print("chain error:", e)
