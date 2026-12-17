#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轮询 LoopForge 待审批运行，按节点审批人一对一推送钉钉工作通知。"""
import json
import pathlib, os, sys, time, urllib.request, urllib.error

BASE = os.environ.get("LF_BASE", "http://127.0.0.1:8090")
TEST_PROJECTS = {p.strip() for p in os.environ.get("LF_TEST_PROJECTS", "monitor-verify").split(",") if p.strip()}
TOKEN = os.environ.get("LF_TOKEN", "")
STATE = os.environ.get("LF_STATE", "/opt/lf-notify/state.json")
PAGE = os.environ.get("LF_PAGE", "http://192.168.105.18:8090")
APPKEY = os.environ.get("DING_APPKEY", "")
APPSECRET = os.environ.get("DING_APPSECRET", "")
USERS_FILE = os.environ.get("DING_USERS", "/opt/lf-notify/ding-users.json")
FALLBACK_WEBHOOK = os.environ.get("DING_WEBHOOK", "")
# 未完成审批的催办间隔（秒）：首次立即发，之后每天一次。
REMIND_INTERVAL_SECONDS = int(os.environ.get("LF_REMIND_INTERVAL", "86400"))
PRIORITY = ["approval-brief", "summary", "test-report", "change", "design", "requirement"]

def api(path):
    req = urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + TOKEN})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())

def artifact_text(run_id, aid):
    try:
        req = urllib.request.Request(BASE + f"/api/runs/{run_id}/artifacts/{aid}",
                                     headers={"Authorization": "Bearer " + TOKEN})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "ignore")
    except Exception as e:
        print("artifact error", run_id, aid, e, file=sys.stderr)
        return ""

def pick_content(run):
    arts = run.get("artifacts") or []
    by_name = {}
    for a in arts:
        by_name.setdefault(a.get("name"), a)
    for name in PRIORITY:
        a = by_name.get(name)
        if a:
            txt = artifact_text(run["id"], a["id"])
            if txt.strip():
                return a.get("nodeId", ""), txt
    for a in reversed(arts):
        txt = artifact_text(run["id"], a["id"])
        if txt.strip():
            return a.get("nodeId", ""), txt
    return "", ""

def waiting_node(run):
    nodes = run.get("nodes") or {}
    for nid, st in nodes.items():
        if isinstance(st, dict) and st.get("status") == "waiting_approval":
            return nid
    return ""

def waiting_since(full, node_id):
    """返回节点进入等待的时间（ISO 字符串），用于计算已等待时长。"""
    nodes = full.get("nodes") or {}
    n = nodes.get(node_id) or {}
    return n.get("waitingSince") or n.get("startedAt") or ""


def node_config(run, node_id):
    wf = run.get("workflowSnapshot") or {}
    for n in wf.get("nodes") or []:
        if n.get("id") == node_id:
            return n
    return {}

def ding_token():
    body = json.dumps({"appKey": APPKEY, "appSecret": APPSECRET}).encode()
    req = urllib.request.Request("https://api.dingtalk.com/v1.0/oauth2/accessToken",
                                 data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    if not d.get("accessToken"):
        raise RuntimeError(d)
    return d["accessToken"]

def ding_direct(token, user_ids, text):
    # 新版机器人单聊接口：消息直接进入个人「工作通知」，不进群。
    body = json.dumps({"robotCode": APPKEY, "userIds": user_ids,
                       "msgKey": "sampleMarkdown",
                       "msgParam": json.dumps({"title": "LoopForge 待审批", "text": text},
                                              ensure_ascii=False)}).encode()
    req = urllib.request.Request("https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend",
                                 data=body, headers={"Content-Type": "application/json",
                                                     "x-acs-dingtalk-access-token": token})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    if d.get("invalidStaffIdList"):
        raise RuntimeError(d)
    return d

def group_notify(text):
    if not FALLBACK_WEBHOOK:
        return
    body = json.dumps({"msgtype": "markdown", "markdown": {"title": "LoopForge 待审批", "text": text}},
                      ensure_ascii=False).encode()
    req = urllib.request.Request(FALLBACK_WEBHOOK, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        r.read()


def user_login_map():
    """平台用户 ID → 登录名，用于失败通知找责任人。"""
    try:
        req = urllib.request.Request(BASE + "/api/users", headers={"Authorization": "Bearer " + TOKEN})
        with urllib.request.urlopen(req, timeout=20) as r:
            rows = json.loads(r.read().decode())
        return {str(u.get("id")): (u.get("loginName") or "") for u in rows}
    except Exception as e:
        print("users error", e, file=sys.stderr)
        return {}

def failed_run_text(full, rid):
    nodes = full.get("nodes") or {}
    failed = [(nid, n) for nid, n in nodes.items() if isinstance(n, dict) and n.get("status") == "failed"]
    detail = ""
    if failed:
        nid, node = failed[-1]
        err = str(node.get("error") or "").strip()
        detail = f"\n\n**失败节点**：{nid}\n\n**原因**：{err[:500] or '（未记录原因）'}"
    return (f"### LoopForge 运行失败\n\n**运行**：`{rid}`\n\n**输入**：{(full.get('input') or '')[:200]}{detail}"
            f"\n\n[打开运行页]({PAGE}/#/runs/{rid})")


import subprocess

LF_ENV = os.environ.get("LF_ENV_FILE", "/opt/LoopForge/.env")
STALE_SECONDS = int(os.environ.get("LF_STALE_TASK_SECONDS", "120"))

def db_root_password():
    try:
        for line in open(LF_ENV, encoding="utf-8", errors="ignore"):
            if line.startswith("LOOPFORGE_DB_ROOT_PASSWORD="):
                return line.split("=", 1)[1].strip()
    except Exception as e:
        print("read env error", e, file=sys.stderr)
    return ""

def mysql_rows(sql):
    pw = db_root_password()
    if not pw:
        return []
    try:
        out = subprocess.run(
            ["docker", "exec", "-i", "loopforge-mysql-1", "mysql", "-uroot", "-p" + pw,
             "--default-character-set=utf8mb4", "-N", "--raw", "-e", sql],
            capture_output=True, text=True, timeout=25)
        if out.returncode != 0:
            print("mysql error", (out.stderr or "")[-200:], file=sys.stderr)
            return []
        return [line.split("\t") for line in out.stdout.splitlines() if line.strip()]
    except Exception as e:
        print("mysql call error", e, file=sys.stderr)
        return []

def stalled_queued_tasks():
    """排队超过阈值仍未被执行机器领取的任务：说明 runner 侧领取链路有问题。"""
    rows = mysql_rows(
        "select rt.id, coalesce(rt.provider,''), coalesce(rt.runner_id,''), "
        "timestampdiff(second, rt.created_at, now()), "
        "coalesce(json_unquote(json_extract(rt.payload,'$.runId')),''), "
        "coalesce(json_unquote(json_extract(r.execution_context,'$.responsibleUserId')),'') "
        "from loopforge.runner_tasks rt "
        "left join loopforge.runs r on r.id = json_unquote(json_extract(rt.payload,'$.runId')) "
        "where rt.status='queued' and rt.created_at < now() - interval %d second "
        "order by rt.created_at limit 20" % STALE_SECONDS)
    return rows


def user_login(user_id):
    raw = "" if user_id is None else str(user_id).strip()
    if not raw or raw.lower() in ("null", "none"):
        return ""
    try:
        uid = int(raw)
    except Exception:
        return ""
    if uid <= 0:
        return ""
    rows = mysql_rows("select login_name from loopforge.users where id = %d" % uid)
    return rows[0][0] if rows and rows[0] else ""


def interactive_sessions(run):
    """返回处于交互等待状态的节点列表。"""
    out = []
    wf = run.get("workflowSnapshot") or {}
    nodes_cfg = {n.get("id"): n for n in (wf.get("nodes") or [])}
    for nid, state in (run.get("nodes") or {}).items():
        if not isinstance(state, dict):
            continue
        if state.get("status") != "running":
            continue
        cfg = nodes_cfg.get(nid) or {}
        if cfg.get("interactive"):
            out.append(nid)
    return out


def ide_submit_requests():
    """等待责任人确认的 IDE 交互提交。"""
    return mysql_rows(
        "select id, coalesce(run_id,''), coalesce(node_id,''), coalesce(user_id,0), "
        "coalesce(decision,''), coalesce(note,''), coalesce(confirm_token,'') "
        "from loopforge.ide_interactive_tasks "
        "where status='requested' and confirm_token<>'' order by updated_at desc limit 20")


def ide_task_for_node(rid, nid):
    safe_rid = "".join(ch for ch in str(rid) if ch.isalnum() or ch in "-_")
    safe_nid = "".join(ch for ch in str(nid) if ch.isalnum() or ch in "-_")
    if not safe_rid or not safe_nid:
        return ""
    rows = mysql_rows(
        "select id from loopforge.ide_interactive_tasks where run_id='" + safe_rid +
        "' and node_id='" + safe_nid + "' and status in ('waiting','requested') limit 1")
    return rows[0][0] if rows else ""



def _issue_design_link(issue_id):
    try:
        res = api("/api/runs?limit=100")
        runs = res.get("items", []) if isinstance(res, dict) else res
        for r in runs:
            if (r.get("executionContext") or {}).get("issueId") != issue_id:
                continue
            if "bug-dev" not in str(r.get("workflowId") or ""):
                continue
            if r.get("status") not in ("succeeded", "waiting", "running"):
                continue
            full = api("/api/runs/" + r.get("id"))
            for a in full.get("artifacts") or []:
                if (a.get("nodeId") or "") == "design" and (a.get("name") or "") in ("solution", "solution.md"):
                    return f"{PAGE}/#/runs/{r.get('id')}（产物：{a.get('name')}）"
    except Exception:
        pass
    return ""

def _issue_of_run(full):
    iid = str((full.get("executionContext") or {}).get("issueId") or "")
    if not iid:
        return {}
    try:
        data = api("/api/issues/" + iid)
        return data.get("issue") or data
    except Exception:
        return {}


def _desc_field(desc, label):
    import re
    m = re.search(r"\[" + re.escape(label) + r"\]([^\n]*)", desc or "")
    return (m.group(1).strip() if m else "")


def _run_patch_info(full):
    import re
    files, adds, dels = [], 0, 0
    for a in reversed(full.get("artifacts") or []):
        if (a.get("name") or "") != "repository-patch":
            continue
        txt = artifact_text(full.get("id"), a.get("id"))
        if not txt.strip():
            continue
        for line in txt.splitlines():
            m = re.match(r"diff --git a/(\S+) b/(\S+)", line)
            if m:
                files.append(m.group(2))
            elif line.startswith("+") and not line.startswith("+++"):
                adds += 1
            elif line.startswith("-") and not line.startswith("---"):
                dels += 1
        if files:
            break
    return files, adds, dels


def _node_status(full, node_id):
    n = (full.get("nodes") or {}).get(node_id) or {}
    return "通过" if n.get("status") == "succeeded" else (n.get("status") or "未执行")



def _issue_number(issue):
    import re
    m = re.search(r"#(\d+)", str(issue.get("title") or ""))
    return ("#" + m.group(1)) if m else ""


def _issue_dev_run(issue_id):
    try:
        runs = api("/api/runs?limit=100")
        runs = runs.get("items", []) if isinstance(runs, dict) else runs
        for r in runs:
            if (r.get("executionContext") or {}).get("issueId") == issue_id and "bug-dev" in str(r.get("workflowId") or "") and r.get("status") in ("succeeded", "running", "waiting"):
                return api("/api/runs/" + r.get("id"))
    except Exception:
        pass
    return {}


GITLAB_BASE = "http://gitlabnew.inter.wcansoft.com"
PROJECT_BACKEND_LEAD = {"ssp": "马俊杰", "erp": "刘倩", "platform": "梁壮", "robot": "梁壮"}

def _env_value(key):
    for line in pathlib.Path("/opt/LoopForge/.env").read_text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    return ""

def _gitlab_patch_info(full):
    import urllib.parse
    repos = full.get("repositories") or []
    if not repos:
        return [], 0, 0
    r = repos[0]
    path = r.get("gongfengProjectId") or ""
    if not path:
        m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", r.get("cloneUrl") or "")
        path = m.group(1) if m else ""
    base = r.get("baseBranch") or r.get("defaultBranch") or "master"
    work = r.get("workBranch") or ""
    token = _env_value("AGENTFLOW_PLATFORM_GIT_TOKEN")
    if not path or not work or not token:
        return [], 0, 0
    try:
        url = f"{GITLAB_BASE}/api/v4/projects/{urllib.parse.quote(path, safe='')}/repository/compare?from={urllib.parse.quote(base, safe='')}&to={urllib.parse.quote(work, safe='')}&straight=true"
        req = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
        files, adds, dels = [], 0, 0
        for d in data.get("diffs") or []:
            files.append(d.get("new_path") or d.get("old_path") or "")
            adds += sum(1 for line in (d.get("diff") or "").splitlines() if line.startswith("+") and not line.startswith("+++"))
            dels += sum(1 for line in (d.get("diff") or "").splitlines() if line.startswith("-") and not line.startswith("---"))
        return [f for f in files if f], adds, dels
    except Exception as e:
        print("gitlab diff error", full.get("id"), e, file=sys.stderr)
        return [], 0, 0

def _project_env(project):
    try:
        cfg = json.loads(pathlib.Path("/opt/lf-notify/project-env.json").read_text())
        if project in cfg and cfg[project].strip():
            return cfg[project]
    except Exception:
        pass
    return (project.upper() if project else "项目") + " 测试环境"

def _mr_changes(full, mr):
    """返回 MR 变更文件列表（分支删除后仍可用）。"""
    import urllib.parse
    repo = (full.get("repositories") or [{}])[0]
    web = str(repo.get("webUrl") or "")
    proj = str(repo.get("gongfengProjectId") or "")
    if not (web and proj and mr and mr.get("iid")):
        return []
    server = "/".join(web.split("/")[:3])
    tok = _gitlab_token_of(_issue_of_run(full))
    try:
        d = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"{server}/api/v4/projects/{urllib.parse.quote(proj, safe='')}/merge_requests/{mr.get('iid')}/changes",
            headers={"PRIVATE-TOKEN": tok}), timeout=20).read())
        return [c.get("new_path", "") for c in (d.get("changes") or [])]
    except Exception as e:
        print("mr changes error", e, file=sys.stderr)
        return []


def _mr_commits(full, mr):
    import urllib.parse
    repo = (full.get("repositories") or [{}])[0]
    web = str(repo.get("webUrl") or "")
    proj = str(repo.get("gongfengProjectId") or "")
    if not (web and proj and mr and mr.get("iid")):
        return []
    server = "/".join(web.split("/")[:3])
    tok = _gitlab_token_of(_issue_of_run(full))
    try:
        d = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"{server}/api/v4/projects/{urllib.parse.quote(proj, safe='')}/merge_requests/{mr.get('iid')}/commits",
            headers={"PRIVATE-TOKEN": tok}), timeout=20).read())
        return [c.get("title", "") for c in d][:20]
    except Exception as e:
        print("mr commits error", e, file=sys.stderr)
        return []


def _mr_config_keys(full, mr):
    """从 MR diff 里挑出 .properties/.yml 中新增或修改的配置键。"""
    import urllib.parse
    repo = (full.get("repositories") or [{}])[0]
    web = str(repo.get("webUrl") or "")
    proj = str(repo.get("gongfengProjectId") or "")
    if not (web and proj and mr and mr.get("iid")):
        return []
    server = "/".join(web.split("/")[:3])
    tok = _gitlab_token_of(_issue_of_run(full))
    try:
        d = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"{server}/api/v4/projects/{urllib.parse.quote(proj, safe='')}/merge_requests/{mr.get('iid')}/changes",
            headers={"PRIVATE-TOKEN": tok}), timeout=20).read())
    except Exception as e:
        print("mr config diff error", e, file=sys.stderr)
        return []
    out = []
    for c in d.get("changes") or []:
        path = c.get("new_path", "")
        if not path.endswith((".properties", ".yml", ".yaml")):
            continue
        for line in (c.get("diff") or "").splitlines():
            if not line.startswith("+") or line.startswith("+++"):
                continue
            body = line[1:].strip()
            if not body or body.startswith("#") or body.startswith("!"):
                continue
            if "=" in body or ":" in body:
                out.append(f"{path} → `{body}`")
    return out


def release_submission_text(rid, full, mr=None):
    """按钉钉「上线发布申请（新）」表单顺序，生成可直接复制填写的内容。"""
    issue = _issue_of_run(full)
    title = (issue.get("title") or "").strip()
    iid_issue = (full.get("executionContext") or {}).get("issueId") or ""
    project = (issue.get("projectId") or "").strip()
    repo = (full.get("repositories") or [{}])[0]
    repo_name = str(repo.get("name") or "")
    base = str(repo.get("baseBranch") or "master")
    work = str(repo.get("workBranch") or "")
    revision = _repo_revision(full)
    dev = (issue.get("assigneeUserId") and user_login(issue.get("assigneeUserId"))) or ""
    dev_cn = dev
    try:
        rows = mysql_rows("select chinese_name from loopforge.users where login_name='" + dev + "'")
        if rows and rows[0] and rows[0][0]:
            dev_cn = rows[0][0]
    except Exception:
        pass
    commits = _mr_commits(full, mr)
    files = _mr_changes(full, mr)
    n_files = len(files) or _mr_file_count(full, mr)
    cfg = [f for f in files if f.endswith(".properties") or f.endswith(".yml") or f.endswith(".yaml")]
    sql_like = [f for f in files if f.endswith(".sql") or "/mapper/" in f or "/entity/" in f or f.endswith("DO.java")]
    # 上线内容只列业务改动：过滤合并/构建/杂务提交，避免把版本号、merge 记录当成升级内容
    def _is_business(t):
        low = t.strip().lower()
        return not (low.startswith("merge") or low.startswith("build(") or low.startswith("chore(")
                    or low.startswith("test(") or low.startswith("style(") or low.startswith("docs(")
                    or "revision" in low)
    biz = [c for c in commits if _is_business(c)]
    picked = (biz or commits)[:8]
    content_lines = "\n".join(f"{i+1}. {c}" for i, c in enumerate(picked)) or "1. （按实际改动填写）"
    expect = _desc_field(issue.get("description") or "", "预期结果") or "按缺陷描述与测试验收结果验证"
    mr_url = (mr or {}).get("web_url") or ""
    sql_hint = "否（本次未新增 DDL/DML 脚本）" if not sql_like else "待确认：变更涉及实体/Mapper，请确认是否需在 Archery 提交：" + "、".join(sql_like[:3])
    cfg_hint = "、".join(cfg[:5]) if cfg else "无"
    keys = _mr_config_keys(full, mr)
    if keys:
        cfg_lines = "\n".join("- " + k for k in keys)
        cfg_lines += ("\n- 说明：以上为本次新增/修改项，代码中均带默认值；"
                      "该服务已接入 Nacos Config（spring.application.name=sspmarketingactivity-service），"
                      "生产可直接在 Nacos 覆盖取值，无需改代码")
    else:
        cfg_lines = "无（本次未改动配置文件）"
    if keys:
        nacos_lines = ("需在 Nacos 同步以下取值（服务 sspmarketingactivity-service，"
                       "namespace fa02adbf-a77c-48d2-b1fc-4c951e1c8018，dataId 通常为 "
                       "sspmarketingactivity-service.properties）：\n"
                       + "\n".join("- `" + k.split("→ `")[-1].rstrip("`") + "`" for k in keys)
                       + "\n- 若 Nacos 不做配置，则使用代码内默认值（2000/8000），行为一致")
    else:
        nacos_lines = "无"
    return f"""### 上线发布申请（新）— 可直接复制填写

**需求名称**
{title}

**禅道需求id**
{iid_issue.replace('iss-zt-', '')}

**上线内容**（要求 1、2、3 列表说明）
{content_lines}
（涉及 {repo_name}，变更文件 {n_files} 个，合并 MR !{(mr or {}).get('iid') or '-'}）

**参与开发人员**
{dev_cn or '（待填）'}

**关联提测单**
（待填：本次提测单号/链接）

**环境选择**
生产

**待发布项目**（按发布顺序，一行一个）
| 项目类型 | 微服务名称 | 分支名称 | 版本号 |
| --- | --- | --- | --- |
| ssp-v2 | {repo_name}（按表单下拉选择对应微服务） | **{base}** | **{revision or '（待填）'}** |

**附件**
- 合并 MR：{mr_url or '（见 GitLab）'}

**最早发布时间**：（待填）　**最晚发布时间**：（待填，必填）

**生产访问地址**
（待填：平台暂无该仓库的生产地址映射）

**兼容性**
兼容（本次为后端逻辑修复，接口与数据结构未变）

**影响范围**
营销 → 抽奖管理：抽奖活动的新增/编辑/上下架，以及「定时失效抽奖机会」任务的创建、停止与复用。

**是否有新增权限**
否

**是否需要执行SQL**
{sql_hint}

**新增或变更的配置项**
{cfg_lines}

**第三方依赖**
无

**Nacos配置项**
{nacos_lines}

**应急策略**
- 代码回滚：回滚到上线前的上一发布版本重新部署
- 数据回滚：本次无数据变更，无需回滚数据
- 任务状态：若 xxl-job 任务状态异常，可在控制台手工 stop/start 恢复

**其他注意事项**
- 上线后验证：{expect}
- 上线分支为 {base}；修复分支 {work or '（已合并删除）'} 仅开发使用，不作为上线分支

运行页：{PAGE}/#/runs/{rid}
"""


def _gitlab_token_of(issue):
    """用工作项责任人（开发）的 Git Token 查 GitLab。"""
    login = user_login(issue.get("assigneeUserId"))
    if not login:
        return ""
    rows = mysql_rows("select ifnull(c.git_token,'') from loopforge.user_configs c "
                      "join loopforge.users u on u.id=c.user_id where u.login_name='" + login + "'")
    return rows[0][0] if rows and rows[0] else ""


def _mr_state(full):
    """返回 (state, mr) —— state 为 merged/opened/空。查不到返回 ('', None)。"""
    import urllib.parse
    repo = (full.get("repositories") or [{}])[0]
    proj = str(repo.get("gongfengProjectId") or "")
    work = str(repo.get("workBranch") or "")
    web = str(repo.get("webUrl") or "")
    if not (proj and work and web):
        return "", None
    server = "/".join(web.split("/")[:3])
    tok = _gitlab_token_of(_issue_of_run(full))
    if not tok:
        return "", None
    url = (server + "/api/v4/projects/" + urllib.parse.quote(proj, safe="")
           + "/merge_requests?state=all&per_page=10&source_branch=" + urllib.parse.quote(work, safe=""))
    try:
        data = json.loads(urllib.request.urlopen(
            urllib.request.Request(url, headers={"PRIVATE-TOKEN": tok}), timeout=15).read())
    except Exception as e:
        print("mr state error", e, file=sys.stderr)
        return "", None
    for m in data:
        if m.get("state") == "merged":
            return "merged", m
    for m in data:
        if m.get("state") == "opened":
            return "opened", m
    return "", None


def _repo_revision(full):
    """取仓库 revision：优先工作分支，分支已删除则退回基线分支。"""
    import re as _re, urllib.parse
    repo = (full.get("repositories") or [{}])[0]
    web = str(repo.get("webUrl") or "")
    proj = str(repo.get("gongfengProjectId") or "")
    if not (web and proj):
        return ""
    server = "/".join(web.split("/")[:3])
    tok = _gitlab_token_of(_issue_of_run(full))
    if not tok:
        return ""
    q = urllib.parse.quote(proj, safe="")
    for ref in (str(repo.get("workBranch") or ""), str(repo.get("baseBranch") or "master")):
        if not ref:
            continue
        try:
            raw = urllib.request.urlopen(urllib.request.Request(
                f"{server}/api/v4/projects/{q}/repository/files/pom.xml/raw?ref={urllib.parse.quote(ref, safe='')}",
                headers={"PRIVATE-TOKEN": tok}), timeout=15).read().decode("utf-8", "replace")
        except Exception:
            continue
        m = _re.search(r"<revision>([^<]+)</revision>", raw)
        if m:
            return m.group(1).strip()
    return ""


def _mr_file_count(full, mr):
    """分支合并后被删除时，用 MR 的变更统计兜底（列表接口没有该字段，需查详情）。"""
    if not mr:
        return 0
    n = mr.get("changes_count")
    if n is None and mr.get("iid") and mr.get("web_url"):
        import urllib.parse
        server = "/".join(str(mr.get("web_url")).split("/")[:3])
        repo = (full.get("repositories") or [{}])[0]
        proj = urllib.parse.quote(str(repo.get("gongfengProjectId") or ""), safe="")
        tok = _gitlab_token_of(_issue_of_run(full))
        try:
            detail = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"{server}/api/v4/projects/{proj}/merge_requests/{mr.get('iid')}",
                headers={"PRIVATE-TOKEN": tok}), timeout=15).read())
            n = detail.get("changes_count")
        except Exception as e:
            print("mr detail error", e, file=sys.stderr)
    try:
        return int(n) if n is not None else 0
    except (TypeError, ValueError):
        return 0


def test_submission_text(rid, full):
    issue = _issue_of_run(full)
    desc = issue.get("description") or ""
    title = issue.get("title") or ""
    iid = (full.get("executionContext") or {}).get("issueId") or ""
    branch_lines = []
    for r in full.get("repositories") or []:
        if r.get("workBranch"):
            branch_lines.append(f"- `{r.get('name')}`：`{r.get('workBranch')}`")
    files, adds, dels = _run_patch_info(full)
    if not files:
        dev = _issue_dev_run(iid)
        if dev:
            files, adds, dels = _run_patch_info(dev)
    if not files:
        files, adds, dels = _gitlab_patch_info(full)
    changed = "\n".join("- `" + f + "`" for f in files[:10])
    if len(files) > 10:
        changed += f"\n- 其余 {len(files)-10} 个文件"
    if not files:
        changed = "- 见修复分支提交 diff"
    test_focus = _desc_field(desc, "预期结果") or "按缺陷描述中的预期结果与复现步骤回归"
    page = _desc_field(desc, "页面地址")
    api_url = _desc_field(desc, "接口地址")
    project = (issue.get("projectId") or "").upper() or (full.get("executionContext") or {}).get("projectId", "")
    assignee = issue.get("assigneeUserId")
    login = user_login(assignee)
    nodes = full.get("nodes") or {}
    design_link = _issue_design_link(iid)
    return f"""### 可以提交提测单了（可直接复制填写）

**1. 禅道号 / 工作项**
`{_issue_number(issue) or issue.get('number') or ''}` / `{iid}`

**2. 修复分支**
{chr(10).join(branch_lines) or '- 见运行页'}

**3. 缺陷描述**
{title}

**4. 设计方案**
{('- 设计产物：' + design_link) if design_link else '- 未找到设计产物，请联系开发确认'}

**5. 改动范围**
{len(files)} 个文件，+{adds}/-{dels}
{changed}

**6. 自测结果**
- 编译检查：{_node_status(full,'compile_check')}
- 启动检查：{_node_status(full,'startup_check')}
- OCR：{_node_status(full,'ocr')}
- Sonar：{_node_status(full,'sonar')}
- 合并 test：{_node_status(full,'mr_test')}

**7. 影响模块**
仓库：{', '.join(r.get('name','') for r in full.get('repositories') or []) or '-'}
业务：见缺陷页面/接口地址

**8. 测试环境与入口**
- 环境：{_project_env(project)}（部署上述分支）
- 页面：{page or '见缺陷描述'}
- 接口：{api_url or '见缺陷描述'}

**9. 测试重点**
- 预期结果：{test_focus}
- 回归：按缺陷复现路径验证，重点检查状态变更、失败重试与回滚。

**10. 提测人 / 时间**
- 提测人：{login or '责任人'}
- 时间：{time.strftime('%Y-%m-%d %H:%M')}

运行页：{PAGE}/#/runs/{rid}
"""

def main():
    if not TOKEN or not APPKEY or not APPSECRET:
        print("缺少 LF_TOKEN / DING_APPKEY / DING_APPSECRET", file=sys.stderr); return 2
    users = {}
    if os.path.exists(USERS_FILE):
        try: users = json.load(open(USERS_FILE))
        except Exception: users = {}
    state = {}
    if os.path.exists(STATE):
        try: state = json.load(open(STATE))
        except Exception: state = {}
    runs = api("/api/runs")
    items = runs if isinstance(runs, list) else runs.get("items", [])
    test_run_ids = set()
    for it in items:
        if ((it.get("executionContext") or {}).get("projectId") or "") in TEST_PROJECTS:
            test_run_ids.add(it.get("id"))
    sent = 0
    token_cache = {"value": None, "exp": 0}
    for r in items:
        if r.get("status") != "waiting":
            continue
        rid = r["id"]
        try:
            full = api(f"/api/runs/{rid}")
        except Exception as e:
            print("run fetch error", rid, e, file=sys.stderr); continue
        if ((full.get("executionContext") or {}).get("projectId") or "") in TEST_PROJECTS:
            continue
        node_id = waiting_node(full)
        # autopass-defer：澄清段 confirm 先留给 chain 的自动放行（每分钟一次），
        # 超过 180 秒仍未处理才推送，避免「通知刚发出就被系统账号代批」的空提醒。
        if node_id == "confirm" and (full.get("workflowId") or "").endswith("-bug-clarify"):
            started = ((full.get("nodes") or {}).get(node_id) or {}).get("startedAt") or ""
            if started:
                try:
                    import datetime as _dt
                    t0 = _dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
                    if (time.time() - t0.timestamp()) < 180:
                        continue
                except Exception:
                    pass
        # 去重键用「运行 + 待审节点」。首次立即提醒，之后每 24 小时再催一次，
        # 避免审批人漏看后整条链路静默卡死。
        key = rid + ":" + (node_id or "?")
        last = state.get(key) or 0
        if last and (time.time() - int(last)) < REMIND_INTERVAL_SECONDS:
            continue
        node = node_config(full, node_id)
        approvers = node.get("approvers") or []
        label = node.get("approverLabel") or ""
        src_node, content = pick_content(full)
        excerpt = content.strip()
        if len(excerpt) > 1200:
            excerpt = excerpt[:1200] + "\n\n…（完整内容见运行页）"
        waited = ""
        try:
            import datetime as _dt2
            since = (waiting_since(full, node_id) or "").replace("Z", "+00:00")
            if since:
                hours = (time.time() - _dt2.datetime.fromisoformat(since).timestamp()) / 3600
                if hours >= 1:
                    waited = f"\n\n**已等待**：{hours:.1f} 小时" + ("（催办）" if last else "")
        except Exception:
            pass
        head = (f"### LoopForge 待审批" + ("（催办）" if last else "") + f"\n\n**门槛**：{node.get('name') or node_id}"
                f"{('（' + label + '）') if label else ''}\n\n**运行**：`{rid}`\n\n")
        body = (f"**内容来源**：{src_node or '本节点'} 产物\n\n{excerpt}") if excerpt else "（该门槛没有可读产物，请打开运行页查看）"
        body += waited
        text = head + body + f"\n\n[打开运行页]({PAGE}/#/runs/{rid})"
        resolved = []
        iid = (full.get("executionContext") or {}).get("issueId") or ""
        for a in approvers:
            if a == "$submitter":
                if not iid:
                    continue
                safe = "".join(ch for ch in str(iid) if ch.isalnum() or ch in "-_")
                rows = mysql_rows("select json_unquote(json_extract(payload,'$.reporterUserId')) from loopforge.issues where id='" + safe + "'")
                if rows and rows[0] and rows[0][0]:
                    login = user_login(rows[0][0])
                    if login and users.get(login):
                        resolved.append(users.get(login))
                continue
            if users.get(a):
                resolved.append(users.get(a))
        targets = resolved
        # 审批人解析不到时，退回运行责任人，避免静默。
        if not targets:
            if logins is None:
                logins = user_login_map()
            resp_login = logins.get(str((full.get("executionContext") or {}).get("responsibleUserId")), "")
            if resp_login and users.get(resp_login):
                targets.append(users.get(resp_login))
        # 仍然为空时退回工作项提交人（测试负责人）。
        if not targets and iid:
            safe = "".join(ch for ch in str(iid) if ch.isalnum() or ch in "-_")
            rows = mysql_rows("select json_unquote(json_extract(payload,'$.reporterUserId')) from loopforge.issues where id='" + safe + "'")
            if rows and rows[0] and rows[0][0]:
                login = user_login(rows[0][0])
                if login and users.get(login):
                    targets.append(users.get(login))
        if not targets:
            group_notify(text)
            print("fallback group", rid, approvers)
        else:
            if token_cache["value"] is None or token_cache["exp"] < time.time():
                token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
            try:
                ding_direct(token_cache["value"], targets, text)
                print("sent direct", rid, targets)
            except Exception as e:
                print("direct send error", rid, e, file=sys.stderr)
                group_notify(text)
        state[key] = int(time.time()); sent += 1
    # 交互会话就绪通知：告诉责任人进入 tmux 会话。
    if True:
        logins = None
        for r in items:
            rid = r.get("id")
            if r.get("status") not in ("running", "waiting"):
                continue
            try:
                full = api(f"/api/runs/{rid}")
            except Exception:
                continue
            if ((full.get("executionContext") or {}).get("projectId") or "") in TEST_PROJECTS:
                continue
            nodes = interactive_sessions(full)
            if not nodes:
                continue
            if logins is None:
                logins = user_login_map()
            login = logins.get(str((full.get("executionContext") or {}).get("responsibleUserId")), "")
            for nid in nodes:
                ide_id = ide_task_for_node(rid, nid)
                mode = "ide" if ide_id else "terminal"
                key = f"{rid}:{nid}:interactive:{mode}"
                if state.get(key):
                    continue
                if ide_id:
                    text = (f"### IDE 交互任务已就绪\n\n**运行**：`{rid}`\n\n**节点**：{nid}\n\n"
                            f"在 Qoder / Cursor 等 IDE 中通过 MCP 拉取任务（`ide_tasks_list`），"
                            f"完成后上传产物并申请提交，再点钉钉确认。\n\n"
                            f"任务 ID：`{ide_id}`\n\n"
                            f"[打开运行页]({PAGE}/#/runs/{rid})")
                else:
                    cmd = f"tmux attach -t lf-{rid}-{nid}"
                    text = (f"### LoopForge 交互任务已就绪\n\n**运行**：`{rid}`\n\n**节点**：{nid}\n\n"
                            f"进入会话：\n\n```\n{cmd}\n```\n\n"
                            f"完成后在终端执行：`lf-session submit --decision pass --note \"备注\"`\n\n"
                            f"[打开运行页]({PAGE}/#/runs/{rid})")
                targets = [users.get(login)] if users.get(login) else []
                if not targets:
                    group_notify(text)
                    print("interactive fallback group", rid, login)
                else:
                    if token_cache["value"] is None or token_cache["exp"] < time.time():
                        token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
                    try:
                        ding_direct(token_cache["value"], targets, text)
                        print("sent interactive", rid, nid, targets)
                    except Exception as e:
                        print("interactive send error", rid, e, file=sys.stderr)
                        group_notify(text)
                state[key] = int(time.time()); sent += 1


    # 提测单 / 上线单提醒：合并 test 成功后提醒开发提交提测单；上线 MR 通过后提醒提交上线单。
    if True:
        import datetime as _dt
        cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=48)
        logins = user_login_map()
        for r in items:
            wf = str(r.get("workflowId") or "")
            if "release" not in wf or r.get("status") not in ("running", "waiting", "succeeded"):
                continue
            created_raw = str(r.get("updatedAt") or r.get("createdAt") or "")
            if created_raw:
                try:
                    import re as _re
                    normalized = _re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], created_raw.replace("Z", "+00:00"))
                    created = _dt.datetime.fromisoformat(normalized)
                    if created < cutoff:
                        continue
                except Exception:
                    pass
            rid = r.get("id")
            try:
                full = api(f"/api/runs/{rid}")
            except Exception:
                continue
            nodes = full.get("nodes") or {}
            branches = [(x.get("name") or "") + " / " + (x.get("workBranch") or "")
                        for x in (full.get("repositories") or []) if x.get("workBranch")]
            ec = full.get("executionContext") or {}
            login = logins.get(str(ec.get("responsibleUserId")), "")
            # 提测单/上线单应发给工作项责任人（开发），不是发布运行的发起人（管理员）。
            iid = str(ec.get("issueId") or "")
            if iid:
                safe_iid = "".join(ch for ch in iid if ch.isalnum() or ch in "-_")
                rows = mysql_rows("select json_unquote(json_extract(payload,'$.assigneeUserId')) from loopforge.issues where id='" + safe_iid + "'")
                if rows and rows[0] and rows[0][0]:
                    issue_login = user_login(rows[0][0])
                    if issue_login:
                        login = issue_login
            targets = [users.get(login)] if users.get(login) else []
            def send_doc(kind, text):
                nonlocal_sent = None
                if targets:
                    if token_cache["value"] is None or token_cache["exp"] < time.time():
                        token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
                    try:
                        ding_direct(token_cache["value"], targets, text)
                        print("sent doc", rid, kind, targets)
                    except Exception as e:
                        print("doc send error", rid, kind, e, file=sys.stderr)
                        group_notify(text)
                else:
                    group_notify(text)
                    print("doc fallback group", rid, kind)
            mt = (nodes.get("mr_test") or {})
            if mt.get("status") == "succeeded":
                key = f"{rid}:doc:test"
                if not state.get(key):
                    text = test_submission_text(rid, full)
                    send_doc("test", text); state[key] = int(time.time()); sent += 1
            am = (nodes.get("approve_mr") or {})
            if am.get("status") == "succeeded":
                merged_state, merged_mr = _mr_state(full)
                if merged_state == "opened":
                    # 组长还没合并：先不催上线单，等合并后再发
                    pass
                elif merged_state in ("merged", ""):
                    key = f"{rid}:doc:release"
                    if not state.get(key):
                        text = release_submission_text(rid, full, merged_mr)
                        if merged_state == "":
                            text += "\n> 注意：未能从 GitLab 确认 MR 状态，请自行核对是否已合并。\n"
                        send_doc("release", text); state[key] = int(time.time()); sent += 1

    # 排队任务长时间未被领取：比僵尸检测更早发现问题（默认 2 分钟）。
    for row in stalled_queued_tasks():
        task_id = row[0] if len(row) > 0 else ""
        provider = row[1] if len(row) > 1 else ""
        runner = row[2] if len(row) > 2 else ""
        wait_s = row[3] if len(row) > 3 else ""
        run_id = row[4] if len(row) > 4 else ""
        key = "stalled:" + task_id
        if not task_id or state.get(key):
            continue
        if run_id and run_id in test_run_ids:
            continue
        text = (f"### LoopForge 任务排队未被领取\n\n**任务**：`{task_id}`\n\n"
                f"**provider**：{provider}\n\n**目标执行机器**：{runner or '（未指定）'}\n\n"
                f"**已排队**：{wait_s} 秒\n\n"
                f"说明执行机器没有领到任务，可能是领取接口报错、runner 离线或队列异常。")
        if run_id:
            text += f"\n\n[打开运行页]({PAGE}/#/runs/{run_id})"
        targets = [users.get("caiyihua")] if users.get("caiyihua") else []
        resp_login = user_login(row[5] if len(row) > 5 else "")
        if resp_login and users.get(resp_login) and users.get(resp_login) not in targets:
            targets.append(users.get(resp_login))
        if resp_login:
            text += "\n\n**责任人**：" + resp_login + "（任务已派发，等待执行机上线后自动开始）"
        if not targets:
            group_notify(text)
            print("stalled fallback group", task_id)
        else:
            if token_cache["value"] is None or token_cache["exp"] < time.time():
                token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
            try:
                ding_direct(token_cache["value"], targets, text)
                print("sent stalled direct", task_id, targets)
            except Exception as e:
                print("stalled direct error", task_id, e, file=sys.stderr)
                group_notify(text)
        state[key] = int(time.time()); sent += 1

    # 重新运行后清除旧的失败通知标记，保证新一轮失败仍然能提醒到责任人。
    for r in items:
        if r.get("status") in ("running", "waiting", "waiting_approval", "queued"):
            state.pop(str(r.get("id")) + ":failed", None)

    # 失败运行通知：僵尸运行、节点异常等都会落到这里，按责任人推送一次。
    if True:
        logins = None
        for r in items:
            if r.get("status") != "failed":
                continue
            rid = r["id"]
            key = rid + ":failed"
            if state.get(key):
                continue
            try:
                full = api(f"/api/runs/{rid}")
            except Exception as e:
                print("failed run fetch error", rid, e, file=sys.stderr); continue
            if ((full.get("executionContext") or {}).get("projectId") or "") in TEST_PROJECTS:
                continue
            if logins is None:
                logins = user_login_map()
            text = failed_run_text(full, rid)
            login = logins.get(str((full.get("executionContext") or {}).get("responsibleUserId")), "")
            targets = [users.get(login)] if users.get(login) else []
            if not targets:
                group_notify(text)
                print("failed fallback group", rid, login)
            else:
                if token_cache["value"] is None or token_cache["exp"] < time.time():
                    token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
                try:
                    ding_direct(token_cache["value"], targets, text)
                    print("sent failed direct", rid, targets)
                except Exception as e:
                    print("failed direct error", rid, e, file=sys.stderr)
                    group_notify(text)
            state[key] = int(time.time()); sent += 1

    # 未完成运行（非审批类）每日提醒：暂停、等待补充、长时间未收尾的也提醒责任人。
    try:
        approval_runs = {a.get("runId") for a in (api("/api/approvals") or [])}
    except Exception:
        approval_runs = set()
    for r in items:
        status = r.get("status")
        if status not in ("waiting", "paused", "running"):
            continue
        rid = r["id"]
        if rid in approval_runs:
            continue
        if ((r.get("executionContext") or {}).get("projectId") or "") in TEST_PROJECTS:
            continue
        key = rid + ":stuck:" + status
        last = state.get(key) or 0
        if last and (time.time() - int(last)) < REMIND_INTERVAL_SECONDS:
            continue
        try:
            import datetime as _dt3
            age = (time.time() - _dt3.datetime.fromisoformat((r.get("updatedAt") or "").replace("Z", "+00:00")).timestamp()) / 3600
        except Exception:
            age = 0
        if age < 24:
            continue
        if logins is None:
            logins = user_login_map()
        login = logins.get(str((r.get("executionContext") or {}).get("responsibleUserId")), "")
        text = (f"### LoopForge 运行长时间未推进\n\n**运行**：`{rid}`\n\n"
                f"**流程**：{r.get('workflowId') or ''}\n\n**状态**：{status}\n\n"
                f"**已 {age:.0f} 小时未更新**\n\n请打开运行页查看卡在哪个节点并处理。\n\n"
                f"[打开运行页]({PAGE}/#/runs/{rid})")
        targets = [users.get(login)] if users.get(login) else []
        if not targets:
            group_notify(text)
            print("stuck fallback group", rid, status, login)
        else:
            if token_cache["value"] is None or token_cache["exp"] < time.time():
                token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
            try:
                ding_direct(token_cache["value"], targets, text)
                print("sent stuck direct", rid, status, targets)
            except Exception as e:
                print("stuck direct error", rid, e, file=sys.stderr)
                group_notify(text)
        state[key] = int(time.time()); sent += 1

    # IDE 交互任务：申请提交后通知责任人一键确认。
    for row in ide_submit_requests():
        tid, run_id, node_id, uid, decision, note, token = row[0], row[1], row[2], row[3], row[4], row[5], row[6]
        key = "ide:" + str(tid) + ":" + str(token)
        if state.get(key):
            continue
        if logins is None:
            logins = user_login_map()
        login = logins.get(str(uid), "")
        target = users.get(login) if login else None
        if not target:
            continue
        url = f"{PAGE}/ide/confirm/{tid}?token={token}"
        text = (f"### IDE 交互任务待确认\n\n**任务**：`{tid}`\n\n"
                f"**提交**：{decision}（{note[:200]}）\n\n"
                f"**运行**：`{run_id}` / 节点 `{node_id}`\n\n"
                f"[点此确认提交]({url})\n\n确认后流程自动继续。")
        if token_cache["value"] is None or token_cache["exp"] < time.time():
            token_cache["value"] = ding_token(); token_cache["exp"] = time.time() + 7000
        try:
            ding_direct(token_cache["value"], [target], text)
            print("sent ide confirm", tid, login)
        except Exception as e:
            print("ide confirm error", tid, e, file=sys.stderr)
            group_notify(text)
        state[key] = int(time.time()); sent += 1

    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(state, open(STATE, "w"), ensure_ascii=False)
    print("done, sent", sent)
    return 0

if __name__ == "__main__":
    sys.exit(main())
