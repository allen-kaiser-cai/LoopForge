#!/usr/bin/env python3
"""机器人项目（禅道产品 55）缺陷自动接入：新建工作项并派发澄清段。"""
import argparse, json, os, sys, time, urllib.request

def load_env(path):
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass

for f in ("/opt/lf-sync/env", "/opt/lf-orchestrator/env", "/opt/lf-notify/env"):
    load_env(f)

sys.path.insert(0, "/opt/lf-sync")
import zentao_sync as z  # noqa: E402

STATE = "/opt/lf-sync/robot-ingest-state.json"
PRODUCT = "55"
PROJECT = "robot"
CLARIFY = "robot-bug-clarify"
FALLBACK_LOGIN = "liangzhuang"

def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}

def save_state(s):
    json.dump(s, open(STATE, "w"))

def user_by_name(users, name):
    for login, u in users.items():
        if (u.get("chineseName") or "").strip() == name:
            return u
    return None

def notify(text):
    hook = os.environ.get("DING_WEBHOOK")
    if not hook:
        return
    body = {"msgtype": "markdown", "markdown": {"title": f"LoopForge {PROJECT} 缺陷已接入", "text": text}}
    try:
        urllib.request.urlopen(urllib.request.Request(hook, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}), timeout=10)
    except Exception as e:
        print("notify error:", e)


RESOLUTION_LABELS = {"fixed": "已修复", "bydesign": "设计如此（非缺陷）", "duplicate": "重复", "willnotfix": "不予修复", "notrepro": "无法复现", "external": "外部原因"}

def reconcile_closed_bugs(bugs):
    """禅道已解决/关闭的机器人 bug：关闭平台工作项并取消进行中的运行。"""
    existing = z.existing_markers(PROJECT)
    closed_states = {"resolved", "closed"}
    for b in bugs:
        bid = int(b.get("id") or 0)
        if str(bid) not in existing:
            continue
        if str(b.get("status") or "") not in closed_states:
            continue
        # 平台自动回写的「已解决」（操作账号为服务账号）不再反向关闭平台工作项，
        # 否则会在测试验收通过后误关生产发布流程。人工解决/关闭仍按原逻辑同步。
        if str(b.get("status") or "") == "resolved":
            resolved_by = ((b.get("resolvedBy") or {}).get("account") or "").strip()
            if resolved_by and resolved_by == getattr(z, "ZT_ACCOUNT", ""):
                continue
        issue_id = f"iss-zt-{bid}"
        st, res = z.lf("GET", f"/api/issues/{issue_id}")
        if st != 200:
            continue
        issue = json.loads(res)
        issue = issue.get("issue") or issue
        if (issue.get("status") or "") == "closed":
            continue
        # 取消该需求仍在跑的相关流程
        st2, rows = z.lf("GET", "/api/runs?limit=200")
        if st2 == 200:
            runs = json.loads(rows)
            runs = runs if isinstance(runs, list) else runs.get("items") or []
            for r in runs:
                if (r.get("executionContext") or {}).get("issueId") != issue_id:
                    continue
                if r.get("status") in ("running", "waiting", "queued"):
                    z.lf("POST", f"/api/runs/{r['id']}/cancel", {})
                    print(f"  cancel run {r['id']} for closed bug #{bid}")
        desc = issue.get("description") or ""
        note = f"\n\n## 禅道状态同步\n\n禅道 #{bid} 已标记为 {b.get('status')}，本工作项自动关闭。\n"
        if "禅道状态同步" not in desc:
            desc += note
        body = {k: issue.get(k) for k in ("id", "projectId", "title", "priority", "workflowId", "assigneeUserId", "branchLine", "repositoryIds", "baseBranch", "repositoryBranches")}
        body["description"] = desc
        body["status"] = "closed"
        resolution = (b.get("resolution") or "").strip()
        if resolution:
            body["resolution"] = resolution
            body["closeReason"] = RESOLUTION_LABELS.get(resolution, resolution)
        st3, _ = z.lf("PUT", "/api/issues", body)
        print(f"  closed issue {issue_id} (zenTao {b.get('status')}), put {st3}")
        notify(f"### 禅道 #{bid} 已解决/关闭\n\n平台工作项已自动关闭，相关运行已取消。")


def has_active_runs(issue_id):
    st, rows = z.lf("GET", "/api/runs?limit=200")
    if st != 200:
        return False
    runs = json.loads(rows)
    runs = runs if isinstance(runs, list) else runs.get("items") or []
    for r in runs:
        if (r.get("executionContext") or {}).get("issueId") != issue_id:
            continue
        if r.get("status") in ("running", "waiting", "queued"):
            return True
    return False


def reconcile_reopened_bugs(bugs):
    """禅道 bug 重新激活时，重开平台工作项并重新派发澄清段。"""
    existing = z.existing_markers(PROJECT)
    for b in bugs:
        bid = int(b.get("id") or 0)
        if str(bid) not in existing:
            continue
        if str(b.get("status") or "") != "active":
            continue
        issue_id = f"iss-zt-{bid}"
        st, res = z.lf("GET", f"/api/issues/{issue_id}")
        if st != 200:
            continue
        issue = json.loads(res)
        issue = issue.get("issue") or issue
        status = (issue.get("status") or "").strip()
        if status not in ("closed", "done", "cancelled", "blocked"):
            continue
        # 只重开“因禅道已解决而自动关闭”的工作项；历史手工关闭的不自动重开。
        if "禅道状态同步" not in (issue.get("description") or ""):
            continue
        if has_active_runs(issue_id):
            continue
        # 按最新禅道指派更新责任人
        assigned = b.get("assignedTo") or {}
        users = z.user_map()
        user = z.match_user(users, (assigned.get("account") or "").strip().lower())
        desc = issue.get("description") or ""
        note = f"\n\n## 禅道重新激活\n\n禅道 #{bid} 重新变为 active，平台自动重开并重新派发澄清段。\n"
        if "禅道重新激活" not in desc:
            desc += note
        body = {k: issue.get(k) for k in ("id", "projectId", "title", "priority", "assigneeUserId", "branchLine", "repositoryIds")}
        body["description"] = desc
        body["status"] = "open"
        body["workflowId"] = CLARIFY
        body["resolution"] = ""
        body["closeReason"] = ""
        if user:
            body["assigneeUserId"] = user["id"]
        st2, _ = z.lf("PUT", "/api/issues", body)
        st3, res3 = z.lf("POST", f"/api/issues/{issue_id}/dispatch", {"workflowId": CLARIFY, "rerun": True})
        print(f"  reopened issue {issue_id} (zenTao active), put {st2}, dispatch {st3}")
        notify(f"### 禅道 #{bid} 重新激活\n\n平台已自动重开工作项并重新派发澄清段。")


PROD_MARKERS = ("线上bug", "线上BUG", "线上问题", "生产环境", "线上环境")

def delivery_scope(bug):
    text = (bug.get("title") or "") + " " + (bug.get("steps") or "")
    return "production" if any(m in text for m in PROD_MARKERS) else "test"

def branch_note(bug):
    if delivery_scope(bug) == "test":
        return ("\n\n## 修复分支（测试环境）\n\n"
                "本缺陷为测试环境缺陷：请开发在平台工作项编辑页填写每个仓库的原需求开发分支（工作分支）；"
                "不要新建分支，不要从 master 重建。填写后链路会自动派发开发段。\n")
    return "\n\n## 修复分支（线上缺陷）\n\n由平台从基线分支新建 hotfix 分支，开发按任务给出的分支执行。\n"


def _issue_runs(issue_id):
    st, res = z.lf("GET", "/api/runs?limit=300")
    if st != 200:
        return []
    try:
        runs = json.loads(res)
    except Exception:
        return []
    runs = runs if isinstance(runs, list) else runs.get("items") or []
    return [r for r in runs if (r.get("executionContext") or {}).get("issueId") == issue_id]


def _design_submitted(run_id):
    st, res = z.lf("GET", f"/api/runs/{run_id}")
    if st != 200:
        return True
    try:
        d = json.loads(res)
    except Exception:
        return True
    for a in d.get("artifacts") or []:
        if (a.get("nodeId") or "") == "design" and (a.get("name") or "") in ("solution", "solution.md", "design", "design.md"):
            return True
    return False


def sync_assignee(bugs):
    """禅道改派后同步平台责任人：设计未提交则撤销旧运行并重派开发段；已提交只告警。"""
    existing = z.existing_markers(PROJECT)
    users = z.user_map()
    dev_workflow = PROJECT + "-bug-dev-v2"
    for b in bugs:
        if str(b.get("status") or "") != "active":
            continue
        bid = int(b.get("id") or 0)
        if str(bid) not in existing:
            continue
        assigned = b.get("assignedTo") or {}
        account = (assigned.get("account") or "").strip().lower()
        target = z.match_user(users, account)
        if not target:
            for login, u in users.items():
                if (u.get("chineseName") or "").strip() == (assigned.get("realname") or "").strip():
                    target = u
                    break
        if not target:
            continue
        issue_id = f"iss-zt-{bid}"
        st, res = z.lf("GET", f"/api/issues/{issue_id}")
        if st != 200:
            continue
        issue = json.loads(res)
        issue = issue.get("issue") or issue
        if int(issue.get("assigneeUserId") or 0) == int(target["id"]):
            continue
        runs = _issue_runs(issue_id)
        active = [r for r in runs if r.get("status") in ("running", "waiting", "queued")]
        dev_runs = [r for r in runs if "bug-dev" in str(r.get("workflowId") or "")]
        # 只同步进入过开发段的缺陷；历史/未进入流程的工作项不自动改责任人。
        if not dev_runs:
            continue
        if active:
            run = active[0]
            if "bug-dev" not in str(run.get("workflowId") or ""):
                continue
            if not _design_submitted(run["id"]):
                z.lf("POST", f"/api/runs/{run['id']}/cancel", {})
                body = {k: issue.get(k) for k in ("id", "projectId", "title", "description", "priority", "workflowId", "branchLine", "repositoryIds", "repositoryId", "baseBranch", "repositoryBranches")}
                body.update({"status": "open", "assigneeUserId": target["id"], "workflowId": dev_workflow})
                z.lf("PUT", "/api/issues", body)
                st2, _ = z.lf("POST", f"/api/issues/{issue_id}/dispatch", {"workflowId": dev_workflow, "rerun": True})
                notify(f"### 禅道 #{bid} 已改派\\n\\n平台已取消原设计任务并重新派发开发段，责任人：{target.get('chineseName') or target.get('loginName')}。")
                print(f"  reassigned #{bid} -> {target.get('loginName')}, cancel {run['id']}, dispatch {st2}")
            else:
                body = {k: issue.get(k) for k in ("id", "projectId", "title", "description", "priority", "workflowId", "branchLine", "repositoryIds", "repositoryId", "baseBranch", "repositoryBranches")}
                body.update({"assigneeUserId": target["id"]})
                z.lf("PUT", "/api/issues", body)
                notify(f"### 禅道 #{bid} 已改派\\n\\n设计已提交，平台未自动取消当前运行；请人工确认是否重派。责任人：{target.get('chineseName') or target.get('loginName')}")
                print(f"  assignee synced #{bid} (design already submitted)")
            continue
        status = (issue.get("status") or "").strip()
        if status in ("cancelled", "failed") and "bug-dev" in str(issue.get("workflowId") or ""):
            body = {k: issue.get(k) for k in ("id", "projectId", "title", "description", "priority", "workflowId", "branchLine", "repositoryIds", "repositoryId", "baseBranch", "repositoryBranches")}
            body.update({"status": "open", "assigneeUserId": target["id"], "workflowId": dev_workflow})
            z.lf("PUT", "/api/issues", body)
            st2, _ = z.lf("POST", f"/api/issues/{issue_id}/dispatch", {"workflowId": dev_workflow, "rerun": True})
            notify(f"### 禅道 #{bid} 已改派\\n\\n平台已重开工作项并重新派发开发段，责任人：{target.get('chineseName') or target.get('loginName')}。")
            print(f"  reopened #{bid} -> {target.get('loginName')}, dispatch {st2}")
        else:
            body = {k: issue.get(k) for k in ("id", "projectId", "title", "description", "priority", "workflowId", "branchLine", "repositoryIds", "repositoryId", "baseBranch", "repositoryBranches")}
            body.update({"assigneeUserId": target["id"]})
            z.lf("PUT", "/api/issues", body)
            print(f"  assignee synced #{bid} -> {target.get('loginName')} (no dev run)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0, help="强制接入指定禅道 bug ID")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=5)
    args = ap.parse_args()

    token = z.zt_token()
    bugs = z.fetch_items(token, "bug", PRODUCT, 0)
    if not args.dry_run:
        reconcile_closed_bugs(bugs)
        reconcile_reopened_bugs(bugs)
        sync_assignee(bugs)
    users = z.user_map()
    existing = z.existing_markers(PROJECT)
    state = load_state()
    if "last_id" not in state:
        state["last_id"] = max([int(b.get("id") or 0) for b in bugs] or [0])
        if not args.dry_run:
            save_state(state)
        print("initialized last_id", state["last_id"])

    created = 0
    for b in sorted(bugs, key=lambda x: int(x.get("id") or 0)):
        bid = int(b.get("id") or 0)
        status = str(b.get("status") or "")
        if status != "active":
            continue
        backfill = bid == args.backfill
        if not backfill and bid <= state["last_id"]:
            continue
        if str(bid) in existing:
            state["last_id"] = max(state["last_id"], bid)
            continue
        assigned = b.get("assignedTo") or {}
        account = (assigned.get("account") or "").strip().lower()
        user = z.match_user(users, account)
        if not user:
            user = user_by_name(users, assigned.get("realname") or "")
        if not user:
            user = users.get(FALLBACK_LOGIN)
        if not user:
            print(f"#{bid} 无可用责任人，跳过")
            continue
        opened = b.get("openedBy") or {}
        reporter = z.match_user(users, (opened.get("account") or "").strip().lower())
        if not reporter:
            reporter = user_by_name(users, opened.get("realname") or "")
        if not reporter:
            reporter = users.get("qiurongrong")
        issue = {
            "id": f"iss-zt-{bid}",
            "number": bid,
            "reporterUserId": reporter["id"] if reporter else 0,
            "projectId": PROJECT,
            "kind": "bug",
            "title": f"[禅道#{bid}] {b.get('title')}",
            "description": z.description(b, "bug") + branch_note(b),
            "status": "open",
            "priority": "high",
            "workflowId": CLARIFY,
            "assigneeUserId": user["id"],
            "branchLine": "standard",
            "repositoryIds": [],
        }
        print(f"#{bid} {b.get('title')[:40]} -> {user.get('loginName')}")
        if args.dry_run:
            created += 1
            continue
        st, res = z.lf("PUT", "/api/issues", issue)
        print("  create:", st, res[:120])
        if st == 200:
            st2, res2 = z.lf("POST", f"/api/issues/iss-zt-{bid}/dispatch", {"workflowId": CLARIFY})
            print("  dispatch:", st2, res2[:120])
            after = z.existing_markers(PROJECT)
            if str(bid) in after:
                notify(f"### 禅道 #{bid} 已进入缺陷修复流程\n\n- 标题：{b.get('title')}\n- 责任人：{user.get('chineseName') or user.get('loginName')}\n\n流程：澄清 → 开发 → 发布")
            created += 1
        state["last_id"] = max(state["last_id"], bid)
        if created >= args.limit:
            break
    if not args.dry_run:
        save_state(state)
    print("done, created", created)

if __name__ == "__main__":
    main()
