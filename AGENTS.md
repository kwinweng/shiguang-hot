# 拾光资讯（AGENTS.md）

## 这是什么

拾光资讯是个人资讯聚合站（`news.kwinweng.com`）与私库收藏服务，主干为 `main`（每小时自动产生 `Refresh public collection data` 数据提交）。

遵循 `~/agent-tools/rules/公共开发规则.md`（v8.0）及同版细则与配置；本文件只写本项目特有的红线、确认边界与检查入口，项目更严要求一律从严。根目录 `CLAUDE.md` 只保留一行 `@AGENTS.md`。合并、换版或触碰真实数据前，先查源机 `~/agent-tools/rules-state/runtime-gates.md`（状态缺失或不明一律按已刹车处理）。

## 绝不能做

- **数据与密钥红线**：严禁读取或输出 `.env`、密钥或 Cookie；严禁直推 `main` 或使用 `--no-verify`；**`tg.db` 一律禁碰**（严禁以任何方式打开、读写、复制或暂存，离线测试、预览与开发脚本同样适用），严禁擅改 `refs.json` 或清除 `HALT`。任何触碰 `tg.db` 或处理外来原始内容的例外，均须《安全与数据》《专项依据》双重许可，且**当场完整备份并隔离恢复核对成功**，不成不动。
- **发布窗与锁定红线**：换版与退回严守 `:00–:25` 冻结窗与 `:15–:35` 三锁窗口（安全重叠窗为 **`:25–:35`**，不可仅凭拿到锁在 `:15–:25` 换版）；`release-selection/code-sha` 与 `--code-sha` 必须绑定已审完整 40 位 SHA，不自动拉码。
- **界面底线**：做界面前先读 `docs/DESIGN.md`，再读知识库界面设计底线（`docs/DESIGN.md` 优先）；改动页面须在真实浏览器核对深浅色、`620px` 断点与控制台零报错。

## 什么要问我

以下事项永不超时放行、不代定，一律先请阿欢本人明确批准：

1. **每次正式换版与上线**：按 v8.0 规定，所有正式上线/换版均须先经本人批准（含推送私库收藏服务）。
2. **故障解除与高危操作**：解除 `HALT` / `FREEZE`、跨次退回、改库结构、安装或修改 `launchd` / 门禁脚本 / nginx / `age`、新增付费、对外发送，以及公共规则其余红档与项目刹车项。
3. **窄例外（免逐次请示）**：增减订阅源/源名单在源机未刹车且不触及付费、密钥权限或 `tg.db` 时可先实施，事后须报退法。

## 动手前必读

> **保护说明**：本节指向的所有运维手册与规范（`docs/rebang-v1/MAC-PUBLISH.md`、`docs/fav-recovery-runbook.md`、`docs/VERIFY-CHECKLIST.md`、`docs/DESIGN.md`）一律按**规则文件（红档）**管理，改动须跨家族终审并经本人批准。

- **保命第一步（纯代码回退）**：先核实不在 `:00–:25` 冻结窗内，再由 `"$SWITCH" rollback "$OLD_SHA"` 同时取得三把锁**仅退最近 1 次**（失败或异常立即停报、严禁连退）；私库回退用 `deploy/fav-do-deploy.sh rollback <PREV_40_HEX_SHA>`（详见 [docs/rebang-v1/MAC-PUBLISH.md](docs/rebang-v1/MAC-PUBLISH.md) 与 [docs/fav-recovery-runbook.md](docs/fav-recovery-runbook.md)）。
- **要换版、上线或回退**：先读上述两份手册，并在回复里列出目标 40 位 SHA、退回版本及 `:05/:40` 上线后必查全项（主站：`publish.log` / `gh-pages` / `build-info` / `META_MATCH` / 首页 `200` / `NO_HALT` / err 无新错；私库：`status` 及匿名 `/api/fav/v1/auth/status` `200` 且 `authenticated:false`、`state` `401`、`/api/other` `404`）；列不出就停。
- **只改普通前端或规则内小修**：不用读运维手册，跑下方一键检查即可。

## 一键检查

```bash
bash scripts/check.sh    # 完整离线只读全检（零密钥零联网）
bash scripts/verify.sh   # 快速预检（≤90s；提 PR 证据模板见 docs/VERIFY-CHECKLIST.md）
```

`scripts/check.sh` 内部统一通过 `uv run --offline --python 3.11 --with-requirements requirements-test.txt` 执行 `tools/lint_repo_rules.py`、Ruff 死代码门禁、全量 `pytest -q -rs` 与 `node --test tests/*.test.js`，并校验工作树零改写。
