# REVIEW

致命失败（任一即阻断）：触碰 `tg.db` 生产库/改 `refs.json`/清 `HALT`；破坏「英文译完才上架」拦截口径；绕过 A-29 `:00–:25` 冻结窗、`:15–:35` 三锁窗口或 `--code-sha` 绑定；改动 `.github/workflows/*` 的 CI job 名（Mini 发布闸门强依赖）。

## 高危路径关注点
- **译审门卫**：`rebang/translate/`、`tools/translate_deepseek.py` — 核对未译完拦截、状态机回退与 `deepseek-flash` 单模型约束。
- **发布闸门**：[MAC-PUBLISH.md](docs/rebang-v1/MAC-PUBLISH.md)、`tools/mac_publish.py`、`tools/publish_pages.sh` — 核对窗口锁、`--code-sha` 绑定与防直推守卫。
- **抓取与去重**：`rebang/ingest/`、`rebang/bloggers/`、`rebang/archive/` — 核对源去重键、归档防丢、失败不覆盖既有数据。
- **前端布局与双模**：`web-v11/`、[DESIGN.md](docs/DESIGN.md) — 核对浅/深双模对比度、`620px` 单列/分栏切换与同步，零外部 CDN。

## 复核纪律
- 每条问题必须附 `文件:行号` 证据；仅五类阻断（功能坏、丢数据、安全风险、测试/构建失败、违背验收句）。
- 跳过生成产物与 [check.sh](scripts/check.sh) 已覆盖项，但**不无条件跳过 lockfile / 依赖清单变更**。
- 风格/命名 Nit 最多列 5 条且一律不挡合并。
- 复核必查 `git diff`，确认 PR 未弱化、跳过或删改既有验收测试与安全守卫。

## 本地合成数据预览与验收
- 离线全测：仓库根目录执行 `bash scripts/check.sh`（纯离线、零密钥、自动校验工作区无脏改）。
- 静态预览：仅用合成数据起本地服务 `python3 -m http.server -d web-v11 8123`（禁读 `.env`/Cookie/`tg.db`）。
- 界面核对：在 Orca 浏览器检查浅/深双模与 `≤620px` 单列、`>620px` 分栏布局及控制台零报错。
