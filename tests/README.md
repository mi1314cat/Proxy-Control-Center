# 怎么在**干净容器**里跑这套单测（发布门禁用这个）

> 一句话：`bash scripts/run_tests_container.sh` —— 镜像里跑、退出码原样透传、两次结果可重复。
> 本文只讲"跑法"和"为什么这么钉"，单测本身的设计约定见 `docs/04-testing.md`。

## 为什么不在宿主机直接 `python3 -m unittest discover -s tests`

同一份代码换台机器结果就变（2026-12-12 实测）：

| 环境 | 结果 |
|---|---|
| 开发机（Py3.10 + 本机工具链 + node 22） | 3181 例 0 红 |
| 测试机宿主直接跑（Py3.13，四个内核全装） | 3153 例 **35 失败 + 17 错误** |
| 测试机 + `python:3.10-slim` 裸容器 | 3153 例 **8 失败 + 4 错误** |

原因都是**宿主状态**而不是代码：宿主装了哪些内核、有没有 `/usr/local/bin/xray`、
`/proc/net/*` 可不可读、openssl 是哪个版本、有没有 git/jq/node/yaml。
所以门禁必须跑在固定镜像 + 固定挂载布局里。

## 两条命令

```bash
bash scripts/run_tests_container.sh                    # 全量（首次会自动 build 镜像，之后复用）
bash scripts/run_tests_container.sh tests.test_ports   # 只跑一个模块/一条用例（秒级，排障用）
```

- 退出码 = 容器里 unittest 的退出码（0 才是绿），可直接当门禁。
- 镜像固定名 **`pcc-test:py310`**（`tests/Dockerfile`）；`PCC_TEST_REBUILD=1` 强制重建。
- 容器内布局：`/ws/pcc`、`/ws/kernel-projects`、`/ws/argo-project`、`/pcc-tmp`（TMPDIR）。
  宿主上把这三个目录摆成同级的父目录（`<WS>/{pcc,kernel-projects,argo-project}`）就一次挂进去；
  否则三个目录分别挂。可用 `PCC_TEST_WS` / `PCC_KERNEL_PROJECTS` / `PCC_ARGO_PROJECTS` 覆盖。
- 临时产物只落 `/pcc-tmp`（宿主上是 `<WS>/.pcc-test-tmp`），脚本退出即删；**不落宿主 `/tmp`**。

## 镜像里为什么装这几样（`tests/Dockerfile`）

| 装的东西 | 不装会怎样 |
|---|---|
| `openssl` | 证书扫描器本体与 `test_certs` 全部红 |
| `jq` | 内核侧 `vendor/*/kctl.sh` 解析 JSON 失败 |
| `git` | `install.sh` 的 `SRC_COMMIT` 变 `unknown`；泄漏门禁退化成全目录扫描（会扫到 gitignore 掉的私有交接文档 → 假红） |
| **node 22**（≥ 22.6） | 8 个模块直接 `node --experimental-strip-types` 跑 `web/src/**/*.ts`，`test_argo_params` 还真跑 `tsc`。**注意：装 Debian 自带的 node（20/18）更糟** —— 这批用例会从"无 node→跳过"变成 46 条红（`bad option: --experimental-strip-types` / `ERR_UNKNOWN_FILE_EXTENSION`） |
| `PyYAML` | mihomo 配置盘点 / 内核产物→URI 那 6 条走 yaml 的用例会静默降级成"零条" |

另外镜像里 `git config --global --add safe.directory '*'`：仓库是挂进来的，属主不是容器用户时
git 会拒绝工作，那两条 git 用例就会假红。

## 依赖"仓库相邻"的用例

`kernel-projects/`、`argo-project/` 必须挂到 `/ws/` 下（或者用 `PCC_KERNEL_PROJECTS` /
`PCC_ARGO_PROJECTS` 指过去）。**测试里不许再写死本机绝对路径** —— 那种写法会让用例在别的机器上
"带着'内核仓库不在本机'的理由静默跳过"，门禁看起来全绿但少了一批真断言（2026-12-13 修过一处：
`test_hy2_egress` 把 `/root/deepseek/kernel-projects/...` 写死）。找不到时允许 `skipTest(...)`，
但理由必须是"这台机器真没有"，并且容器门禁上不该出现跳过。

## 一次通过的判据

```
Ran <N> tests ...
OK                      ← 允许 OK (skipped=k) 出现，但容器门禁上 k 应尽量为 0
```

两次连续执行都要绿（证明可重复），且 `Ran N` 相同。
