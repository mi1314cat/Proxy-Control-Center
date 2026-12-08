# 仓库卫生：什么能进这个仓库，什么永远不能

> 本仓库**会对公网开放**（GitHub public）。因此"本机能跑"不等于"可以提交"。
> 这份文档是 `scripts/check_no_env_leak.py` 的说明，也是提交前的最后一道人工检查。

## 1. 绝对不允许出现的内容（红线）

| 类别 | 例子（这里只写占位形式，不要写真的） | 允许的写法 |
|---|---|---|
| 公网 / 内网 IP | 服务器、客户端、路由器的真实 IPv4 | `198.51.100.10`、`192.0.2.20`、`192.0.2.0/24` |
| IPv6 | 真实地址段 | `2001:db8::1` |
| 域名 / 子域名 | 真实业务域名、证书 CN | `example.com`、`www.example.com` |
| 主机名 | 真实机器名（含厂商前缀的命名） | `server-a`、`client-b` |
| SSH 端口 | 真实非标准端口 | `22` |
| 凭据 | 密码、token、私钥、面板口令、订阅 token | `<redacted>` |
| 目录/服务清单 | 真实安装路径、真实 systemd 单元清单 | `/opt/<product>`、`<unit-name>` |
| 我们之间的对话 | 需求原话、讨论过程、任务书 | 改写成客观的功能描述 |

**交接类材料一律放仓库外**（例如本机 `/root/deepseek/handoff/`）。仓库里只放能被任何人 clone、
任何人阅读的产品代码与产品文档。

## 2. 提交前怎么自检

```bash
python3 scripts/check_no_env_leak.py          # 默认：git 视角（含未跟踪的新文件）
python3 scripts/check_no_env_leak.py --all    # 连 .gitignore 里的文件也扫
python3 scripts/check_no_env_leak.py --verbose # 额外告诉你每类该怎么替换
```

- 退出码 `0` = 干净；`1` = 有命中；`2` = 环境错误（不在仓库里 / 无法枚举文件）。
- 输出只给「文件:行 + 类别」，**不打印命中原文**——门禁自己也不能把真实信息写进 CI 日志。
- 新增一类真实信息时，往脚本的 `PATTERNS` 里加一条 `(正则, 类别, 替换建议)`。

## 3. 历史提交（重要）

门禁只扫**当前工作区**。历史上的提交一旦推出去就无法靠"改文件"清除，只能重写历史：

```bash
git filter-repo --replace-text replacements.txt   # replacements.txt 每行: 真实串==>占位串
```

- 重写会改变所有 commit id，已 clone 的人需要重新 clone；
- 重写后必须 `git push --force-with-lease`，并**通知所有协作者**；
- 判断"还要不要重写"：`git log --all -S'<真实串>' --oneline | wc -l` 大于 0 就还没清干净。

## 4. 与四个内核仓库的关系

四个内核仓库（Xray / Mihomo / Sing-box / Hysteria2）各自也会被推到 GitHub，同样适用本文档。
**内核仓库是源头**：`vendor/kctl/` 里的副本由 `scripts/sync_vendor_kctl.sh` 从内核仓库原样复制，
所以发现 vendor 里有真实信息时，要**回内核仓库改**，再重新 sync（否则下次 sync 会把泄漏带回来）。
