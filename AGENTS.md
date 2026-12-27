# AGENTS
- 红线:不读.env/密钥/Cookie,禁直推main/--no-verify,界面先读docs/DESIGN.md;tg.db禁碰(不读写复制覆盖,不改refs.json/清HALT);仅当场备份+隔离恢复核对成功才可按v4.9 §2动,不成不动
- 合并上线:问否按《公共规矩v4.9》§2;守:00-:25冻结/:15-:35三锁(docs/rebang-v1/MAC-PUBLISH.md),release-selection/--code-sha绑已审SHA不自动拉码;增减订阅源/源名单不先问,做完告阿欢写改回法(付费/密钥/动tg.db按v4.9)
- 退回:纯代码守:15-:35锁窗switch.py rollback,单次限退1次,仍异常停报阿欢不连退;私库deploy/fav-do-deploy.sh rollback
- 必查(:05发/:40同步):publish.log SHA,build-info.json,meta.json META_MATCH,首页200,NO_HALT;私库status/auth 200,state 401
- 仍要问:HALT/FREEZE/跨次退,改库结构,首装改launchd/门禁/nginx/age/密钥,付费/对外/v4.9 §2项
- 验收:uv run --python 3.11 --with-requirements requirements-test.txt python tools/lint_repo_rules.py,-m pytest -q -rs;node --test tests/*.test.js
