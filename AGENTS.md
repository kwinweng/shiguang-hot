# AGENTS

- 不读 `.env`/密钥/Cookie；未经明确批准不删数据、不花钱、不对外发消息、不动生产服务器或定时任务。
- 禁止直推 `main` 或使用 `--no-verify`。
- 离线验收（不联网、不改已跟踪文件）：
  - `uv run --python 3.11 --with-requirements requirements-test.txt python tools/lint_repo_rules.py`
  - `uv run --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs`
  - `node --test tests/*.test.js`
