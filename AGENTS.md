# 公共开发规则补充
- 禁读.env/密钥/Cookie,禁直推main/--no-verify,界面看docs/DESIGN.md;tg.db禁碰(禁改refs.json/清HALT),须《安全与数据》《专项依据》均许可且当场备份+隔离恢复核准
- 按《合并与发布》;换版退回同守:00-:25冻结/:15-:35三锁,release-selection/--code-sha绑已审SHA不拉码(docs/rebang-v1/MAC-PUBLISH.md);增减订阅源/源名单免问,后报退法(付费/密钥权限/tg.db另核);纯代码退:"$SWITCH" rollback "$OLD_SHA",仅最近1次,失败或异常停报禁连退;私库deploy/fav-do-deploy.sh rollback <PREV_40_HEX_SHA>(docs/fav-recovery-runbook.md)
- 必查(:05/:40两手册全项):publish.log/gh-pages/build-info/META_MATCH/首页200/NO_HALT/err无新错;私库status及匿名/api/fav/v1/auth/status 200(authenticated:false),state 401,/api/other 404;仍要问:HALT/FREEZE/跨次退,改库结构,装改launchd/门禁/nginx/age,付费/对外/其余必问项
- 离线只读:scripts/check.sh (--with-requirements requirements-test.txt)
