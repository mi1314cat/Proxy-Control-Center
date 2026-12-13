# PCC 单测的**干净容器**（host-agnostic 门禁）。
#
# 为什么要有它：同一套用例在开发机上 3181 例全绿，换一台机器（RN 宿主）就 35 失败 +
# 17 错误 —— 因为套件里有一批用例依赖“宿主工具版本”和“宿主 /proc 可见性”。
# 把跑法固定在这张镜像里，测试结果才与宿主无关，才能当发布门禁用。
#
# 构建：由 `scripts/run_tests_container.sh` 自动完成（只构一次，之后直接复用镜像）。
# 手工：docker build -t pcc-test:py310 -f tests/Dockerfile tests/
#
# 镜像里装的东西都**有明确用处**，不是顺手装的：
#   openssl   造证书的用例（tests/test_certs.py、test_cert_scan_paths.py）
#   jq        内核侧脚本（vendor/kctl、vendor/argo）解析 JSON 的依赖
#   git       ① install.sh 的源码提交解析（tests/test_supply_chain.py）
#             ② 泄漏门禁按 git 视角列文件（tests/test_no_env_leak.py）
#   node 22   **必须 ≥ 22.6**：套件里有 8 个模块直接 `node --experimental-strip-types`
#             跑 `web/src/**/*.ts`（test_node_form_wiring / test_web_layout /
#             test_node_schema_* / test_service_ops_ui / test_web_p1_fixes / …），
#             外加 test_argo_params 会 exec `web/node_modules/.bin/tsc` + `node -e`。
#             ⚠ 只装 Debian 的 nodejs（20/18）反而更糟：这些用例会从“无 node → 跳过”
#             变成“有 node 但 --experimental-strip-types 不认（bad option /
#             ERR_UNKNOWN_FILE_EXTENSION）→ 46 条红”（2026-12-13 实测）。
#             所以这里从官方 node:22-slim 只拷二进制过来（不装 npm/npx，仓库里自带 tsc）。
#   PyYAML    6 条用例走 yaml 解析路径（mihomo 配置 / 内核产物 → URI）
FROM node:22-slim AS nodebin

FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        openssl jq git ca-certificates libstdc++6 \
 && rm -rf /var/lib/apt/lists/*

# node 22 官方二进制（glibc 前向兼容：bookworm 构建 → trixie 基座可跑，构建期会验一次）
COPY --from=nodebin /usr/local/bin/node /usr/local/bin/node

# 项目声明“运行时零第三方依赖”，但 server/pcc/{sub_content,client_apply}.py 与
# scripts/inventory_protocols.py 在 yaml 路径上 `import yaml`（缺了就静默降级）。
# 测试要覆盖这条路径，所以镜像里装上；版本钉住，保证“同镜像=同结果”。
RUN pip install --no-cache-dir "PyYAML==6.0.2"

# 仓库是 `-v` 挂进来的，属主可能不是容器内用户；git 会因此报
# "detected dubious ownership" 并拒绝工作（那两条 git 用例就会假红）。
RUN git config --global --add safe.directory '*'

WORKDIR /ws/pcc

# 冒烟：镜像自身坏了要立刻炸，而不是等 3000 例跑到一半
RUN openssl version && jq --version && git --version && node -v \
 && python3 -c 'import yaml, sys; print("PyYAML", yaml.__version__, "on", sys.version.split()[0])' \
 && node --experimental-strip-types -e 'const x: number = 1; console.log("strip-types ok", x)'
# tsc 本体在仓库的 web/node_modules 里（运行时才挂进来），所以它的冒烟放在
# scripts/run_tests_container.sh 的挂载后 preflight（`web/node_modules/.bin/tsc --version`）。

CMD ["python3", "-m", "unittest", "discover", "-s", "tests"]
