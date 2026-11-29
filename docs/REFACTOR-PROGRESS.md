# 架构整理进度

六块拆分于 2026-11-29 00:05 获准（规划见旧工作区 `refactor-entropy` 的 `docs/superpowers/plans/2026-11-28-entropy-split.md`）。各块从最新 `main` 独立起步；只合并、不部署，合并前核实 GitHub Pages 触发条件。旧大分支 `845245544` 只作参考。

- ① 前端公共函数：`refactor/b1-frontend-common`（`460fa9a2f`）。R2 未过（旧缓存 `lib.js` 配新功能脚本不注册、守卫漏报），按 2+1 停放。未推送、未合并、未上线。
- ② 后端公共小工具：`worktree-refactor+b2-backend-helpers`（`b7f7ff956`）。R1 一个挡路项已修，R2 修复复核通过；但 R1 复核后没做工作区快照校验，不算整块通过，停放。未推送、未合并、未上线。
- ③ 测试留档与手动检查：`refactor/b3-test-evidence`，基线 `6f2f53fbb`。R2 三项挡路已修，R3（只核验修复）通过。阿欢 2026-11-29 02:02 经小玉米转达：修完再查最后一轮，过了只合并不部署。08:15 经小玉米转达：本块只用 Mac 测试结果验收，合并到 `main`，不部署。
- ④ 时间与健康页、⑤ 浏览器存储、⑥ 后端 JSON 存储与验证：未开始。

## 块③不变量与拒绝条件

- 默认跑测试不改任何已跟踪文件；浏览器截图默认写本次测试的临时目录。
- 全量 pytest 结束时比较暂存条目和已跟踪文件的状态：类型、内容摘要和完整权限位。任何一项变化都判失败，包括「本来就有未提交改动的文件被换成指向同内容的软链接」（X3 挡路项）和只改暂存区的情况。
- 显式刷新只允许 `REBANG_EVIDENCE_DIR=docs/rebang-v1/evidence/history-favorites-search` 下三张指定截图的内容变化，不豁免删除、类型、权限或暂存区变化。先验证写入路径再启动浏览器，拒绝软链接目录、软链接和硬链接文件。截图写入和守卫共用这份规则。
- Git 工作区取样失败则报告并判失败；只有会话开始和结束都没有 `.git` 的源代码包可以继续运行，但明确提示未验守卫。暂存区相对 HEAD 的差异单独记录（`ls-files` 看不出 intent-to-add）。截图写入前后都核对已打开的每级目录和文件仍是仓库里的字面路径，写后不符则写回原内容并报错。保留测试原有的非零退出码。比较索引所列文件的实际状态，不依赖 `git diff` 判断哪些路径需要检查。
- 手动检查工作流和本地验收用同一份 `requirements-test.txt` 和同一套命令；触发方式仍只有 `workflow_dispatch`，权限仍是 `contents: read`。不启动工作流。
- 不碰产品代码、已跟踪截图、发布脚本、JSON 守卫和块①的 `lib.js` 加载改动。

## 块③复核结论

- R1、R2 均由 Codex `gpt-6.2-sol` 只读复核，两轮结束后均先执行 `review-guard verify`，结果 `unchanged`。
- R1 的三个反例（非执行权限位、预检后换链接、只改暂存区）在修改前复现，修改后聚焦验收 30 项通过、4 个子用例通过；Node 全量 109 项通过。
- R2 仍有三项挡路：打开目录句柄后再把目录移出仓库，写入仍会落在被移走的目录；空文件 `git add -N` 转为正式暂存时，`ls-files --stage -v` 输出不变；开始取样失败、随后 `.git` 消失时，守卫可能误报成功。原按两轮上限停放；阿欢 02:02 决定修完再查最后一轮。
- 第一次 Python 全量到达 180 秒时限被停止。延长时限后，macOS 上 `uv run --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs` 退出 0：981 项通过、2 项跳过（需要 Linux `flock/renameat2`；工作区无真实 `var/rebang/in`）、4 条告警，另有 155 个子用例通过，用时 223.07 秒。Linux 未验收；没有启动 GitHub 工作流或执行发布，不进入 Pages 合并检查。
- R2 三项修复前先在临时目录/临时 Git 仓库写回归并复现失败（关掉路径核对后目录移走用例两个时机都失败）；修复后聚焦 34 项通过、6 个子用例通过，Node 全量 109 项通过。
- R3 由 Codex `gpt-6.2-sol` 只读核验，只看三项修好没有及回归：PASS。返回后 `review-guard verify` 结果 `unchanged`。复核员本机 Chromium 未启动成功，浏览器端到端用例由开发方本机跑过。
- Pages 合并前重查（2026-11-29）：Pages 源为 `gh-pages` 分支根目录（legacy），`main` 上唯一工作流 `hourly.yml` 只手动触发；最近 10 次 Pages 构建都来自 `gh-pages`。合 `main` 不触发 Pages。发布器 `tools/mac_publish.py` 容许 `main` 正常前进（不动 `gh-pages`、`tg.db`）而不写 HALT，本块不碰两者。
- R3 对应补丁的 macOS 全量 `uv run --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs` 退出 0：985 项通过、2 项跳过（需要 Linux `flock/renameat2`；工作区无真实 `var/rebang/in`）、4 条告警，另有 157 个子用例通过，用时 220.61 秒。
- Linux 未验收（未找到可用的隔离 Linux 环境）。阿欢 2026-11-29 08:15（经小玉米转达）原话：「资讯第3块：这次只用 Mac 测试结果就算验收通过，合并到 main（不部署）」。豁免只限本块本次。手动工作流改动后的 Linux 实际运行仍未验证。
- 合并前在 macOS 重跑全量：Python 985 项通过、2 项跳过、157 个子用例通过、4 条告警，退出 0（257.00 秒）；Node 109 项通过。当时经 `origin` 看到的 `main` 仍是 `6f2f53fbb`，这是旧状态：GitHub 上已到 `83d4695b7`（多 8 个只改 `tg.db` 的数据提交）。已把它合进分支，在合并后的内容上再跑一遍：Python 985 项通过、2 项跳过、157 个子用例通过（198.89 秒），Node 109 项通过。Pages 重查结果同上，合 `main` 不触发发布。经合并请求合入，不部署、不启动工作流、不动发布器。
