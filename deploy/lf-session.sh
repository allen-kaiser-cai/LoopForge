#!/bin/bash
# LoopForge 终端接管辅助命令（随 Runner 安装脚本分发）
set -u
usage() { cat <<'U'
用法：
  lf-session sessions                     # 列出本机交互会话
  lf-session attach <runId> <nodeId>      # 进入交互会话
  lf-session branch --repo <仓库名> --branch <分支名>
                                          # 测试环境缺陷：填写原需求开发分支
  lf-session submit [--decision pass|rework] [--note "备注"]
U
}
find_ws() {
  d="$PWD"
  while [ "$d" != "/" ]; do
    [ -d "$d/.agentflow/interactive" ] && { echo "$d"; return; }
    [ -d "$d/workspace/.agentflow/interactive" ] && { echo "$d/workspace"; return; }
    d=$(dirname "$d")
  done
  for sub in "$PWD/workspace" "$PWD"/*/workspace; do
    [ -d "$sub/.agentflow/interactive" ] && { echo "$sub"; return; }
  done
}
case "${1:-}" in
  attach) exec tmux attach -t "lf-$2-$3" ;;
  sessions) tmux ls 2>/dev/null | grep '^lf-' || echo "没有正在进行的交互会话" ;;
  branch)
    repo=""; br=""
    while [ $# -gt 0 ]; do case "$1" in --repo) repo="${2:-}"; shift; [ $# -gt 0 ] && shift;; --branch) br="${2:-}"; shift; [ $# -gt 0 ] && shift;; *) shift;; esac; done
    if [ -z "$repo" ] || [ -z "$br" ]; then echo "用法：lf-session branch --repo <仓库名> --branch <分支名>" >&2; exit 1; fi
    ws=$(find_ws)
    if [ -z "$ws" ]; then echo "未找到交互工作区（.agentflow/interactive），请 cd 到运行工作区后重试" >&2; exit 1; fi
    python3 - "$ws" "$repo" "$br" <<'PY'
import json,os,sys
ws,repo,branch=sys.argv[1],sys.argv[2],sys.argv[3]
path=os.path.join(ws,'.agentflow','interactive','repair-branches.json')
os.makedirs(os.path.dirname(path),exist_ok=True)
data={}
if os.path.exists(path):
    try: data=json.load(open(path,encoding='utf-8'))
    except Exception: data={}
data[repo]=branch
json.dump(data,open(path,'w',encoding='utf-8'),ensure_ascii=False,indent=2)
print("已登记修复分支："+repo+" -> "+branch)
PY
    ;;
  submit)
    if [ ! -t 0 ]; then
      echo "提交必须在交互式终端中进行（Agent 没有 TTY，不允许代提交）" >&2
      exit 1
    fi
    shift; dec=""; note=""; target=""; assignee=""
    while [ $# -gt 0 ]; do case "$1" in --decision) dec="${2:-}"; shift; [ $# -gt 0 ] && shift;; --note) note="${2:-}"; shift; [ $# -gt 0 ] && shift;; --target) target="${2:-}"; shift; [ $# -gt 0 ] && shift;; --assignee) assignee="${2:-}"; shift; [ $# -gt 0 ] && shift;; *) shift;; esac; done
    ws=$(find_ws)
    if [ -z "$ws" ]; then echo "未找到交互工作区（.agentflow/interactive），请 cd 到 ~/.agentflow-runner/workspace/runs/<runId>/workspace 后重试" >&2; exit 1; fi
    if [ -z "$dec" ]; then
      echo "提交结果：1) pass 通过  2) rework 返工"
      read -r -p "输入 1/2: " c
      if [ "$c" = "1" ]; then dec=pass; else dec=rework; fi
      read -r -p "备注（可空）: " note
    fi
    python3 - "$ws" "$dec" "$note" "$target" "$assignee" <<'PY'
import json,os,sys
ws,dec,note=sys.argv[1],sys.argv[2],sys.argv[3]
target=sys.argv[4] if len(sys.argv)>4 else ""
assignee=sys.argv[5] if len(sys.argv)>5 else ""
path=os.path.join(ws,'.agentflow','interactive','submit.json')
os.makedirs(os.path.dirname(path),exist_ok=True)
node=os.environ.get("AGENTFLOW_INTERACTIVE_NODE_ID","")
run=os.environ.get("AGENTFLOW_INTERACTIVE_RUN_ID","")
branches={}
bp=os.path.join(ws,'.agentflow','interactive','repair-branches.json')
if os.path.exists(bp):
    try: branches=json.load(open(bp,encoding='utf-8'))
    except Exception: branches={}
json.dump({"nodeId":node,"runId":run,"decision":dec,"note":note,"target":target,"assignee":assignee,"branches":branches},open(path,'w',encoding='utf-8'),ensure_ascii=False)
print(f"已提交：{path}  decision={dec}")
PY
    ;;
  *) usage ;;
esac
