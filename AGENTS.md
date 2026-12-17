# AGENTS

- 不读 `.env`/密钥/Cookie；未经明确批准不删数据、不花钱、不对外发消息。
- 常规部署与定时例程遵循公共规矩 v3.8（A-280、A-29、A-32）；超出授权的生产服务器/例程及正式订阅、源名单变更仍须先问阿欢。项目红线从严：
  - `tg.db` 禁碰（不读/写/复制/覆盖生产库，不改 `refs.json` 或清 `HALT`）。
  - A-29 换版严守 `:00–:25` 冻结窗与 `:15–:35` 三锁窗口，见 [MAC-PUBLISH.md](docs/rebang-v1/MAC-PUBLISH.md)。
  - 严守 `release-selection` / `--code-sha` 红线：换版与回退严格绑定已审 SHA，不自动拉代码。
- 做界面前先读 `docs/DESIGN.md`。
- 禁止直推 `main` 或使用 `--no-verify`。
- 离线验收（不联网、不改已跟踪文件）：
  - `uv run --python 3.11 --with-requirements requirements-test.txt python tools/lint_repo_rules.py`
  - `uv run --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs`
  - `node --test tests/*.test.js`
