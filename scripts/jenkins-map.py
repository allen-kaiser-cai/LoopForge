import json, subprocess

FE = "http://192.168.105.10:8080"
FE_FOLDER = "公司内部环境-前端项目"

# Git 仓库路径 -> (Jenkins 任务, 分支参数, Jenkins 地址[可空])
MAPPING = {
    # ssp-v2 后端（17）
    "platform/databoard-project": ("test-databoard-service-v2", "mbranchs", ""),
    "platform/gateway-project": ("test-gateway-service-v2", "buildByBranch", ""),
    "ssp-v2/sspthirdapisdk-project": ("test-ssp-third-api-sdk-v2", "mbranchs", ""),
    "ssp-v2/sspchannel-project": ("test-sspchannel-service-v2", "mbranchs", ""),
    "ssp-v2/sspcustomized-project": ("test-sspcustomized-service-v2", "mbranchs", ""),
    "ssp-v2/sspdatareport-project": ("test-sspdatareport-service-v2", "mbranchs", ""),
    "ssp-v2/sspgoods-project": ("test-sspgoods-service-v2", "mbranchs", ""),
    "ssp-v2/sspinteractactivity-project": ("test-sspinteractactivity-service-v2", "buildByBranch", ""),
    "ssp-v2/sspmall-project": ("test-sspmall-service-v2", "mbranchs", ""),
    "ssp-v2/sspmarketingactivity-project": ("test-sspmarketingactivity-service-v2", "mbranchs", ""),
    "ssp-v2/sspmerchant-project": ("test-sspmerchant-service-v2", "mbranchs", ""),
    "ssp-v2/ssporder-project": ("test-ssporder-service-v2", "mbranchs", ""),
    "ssp-v2/ssppopular-project": ("test-ssppopular-service-v2", "mbranchs", ""),
    "ssp-v2/ssp-ag-schedule-project": ("test-sspschedule-service-v2", "mbranchs", ""),
    "ssp-v2/sspstoredcard-project": ("test-sspstoredcard-service-v2", "mbranchs", ""),
    "ssp-v2/sspuser-project": ("test-sspuser-service-v2", "mbranchs", ""),
    "ssp-v2/sspwidget-project": ("test-sspwidget-service-v2", "mbranchs", ""),
    # erp / platform 后端（6）
    "erp-v1/erpadmin-project": ("test-erpadmin-service-v1", "mbranchs", ""),
    "platform/ad-project": ("test-ad-service-v1", "mbranchs", ""),
    "platform/invoices-project": ("test-invoices-service-v1", "buildByBranch", ""),
    "platform/monitor-project": ("test-monitor-service-v1", "buildByBranch", ""),
    "platform/statistics-project": ("test-statistics-service-v1", "mbranchs", ""),
    "platform/ai-project": ("test-wn-ai-service-v1", "mbranchs", ""),
    # robot 后端（3）
    "robot/robot-admin-project": ("test-robot-admin-project", "buildByBranch", ""),
    "robot/robot-api-project": ("test-robot-api-project", "buildByBranch", ""),
    "robot/robot-business-project": ("test-robot-bussiness-project", "buildByBranch", ""),
    # 前端（另一台 Jenkins，文件夹任务，参数 GIT_BRANCH）（9）
    "frontend-admin/sspadmin-front": (FE_FOLDER + "/test-sspadmin-front", "GIT_BRANCH", FE),
    "frontend-client/sspcustomized-front": (FE_FOLDER + "/test-sspcustomized-front", "GIT_BRANCH", FE),
    "frontend-client/sspmall-front": (FE_FOLDER + "/test-sspmall-front", "GIT_BRANCH", FE),
    "frontend-admin/sspsatisfyadmin-front": (FE_FOLDER + "/test-satisfy-admin-front", "GIT_BRANCH", FE),
    "frontend-admin/sspsuperadmin-front": (FE_FOLDER + "/test-ssp-super-admin-front", "GIT_BRANCH", FE),
    "frontend-admin/erp-front": (FE_FOLDER + "/test-erp-front", "GIT_BRANCH", FE),
    "frontend-client/naixuemall-front": (FE_FOLDER + "/test-naixuemall-front", "GIT_BRANCH", FE),
    "robot/robotadmin-front": (FE_FOLDER + "/test-robotadmin-front", "GIT_BRANCH", FE),
    "robot/robotbusinessadmin-front": (FE_FOLDER + "/test-robotbusinessadmin-front", "GIT_BRANCH", FE),
}

PW = ""
for line in open("/opt/LoopForge/.env"):
    if line.startswith("LOOPFORGE_DB_ROOT_PASSWORD="):
        PW = line.split("=", 1)[1].strip()

def mysql(sql):
    return subprocess.run(["docker", "exec", "-i", "loopforge-mysql-1", "mysql", "-uroot", "-p" + PW, "-N", "--raw", "loopforge", "-e", sql],
                          capture_output=True, text=True).stdout

rows = mysql("select id, payload from repositories;").strip().splitlines()
updated = 0
for row in rows:
    rid, payload = row.split("\t", 1)
    data = json.loads(payload)
    path = (data.get("gongfengProjectId") or "").strip()
    if path not in MAPPING:
        continue
    job, param, base = MAPPING[path]
    if data.get("jenkinsTestJob") == job and data.get("jenkinsBranchParam") == param and (data.get("jenkinsBaseUrl") or "") == base:
        continue
    data["jenkinsTestJob"] = job
    data["jenkinsBranchParam"] = param
    if base:
        data["jenkinsBaseUrl"] = base
    else:
        data.pop("jenkinsBaseUrl", None)
    payload_json = json.dumps(data, ensure_ascii=False).replace("\\", "\\\\").replace("'", "\\'")
    mysql(f"update repositories set payload='{payload_json}' where id='{rid}';")
    updated += 1
    print(f"  {data.get('name')} -> {job} ({param})")
print("更新仓库数:", updated, "/ 映射表:", len(MAPPING))
