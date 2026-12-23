# 多技能发布手册

## 发布一个新技能

先按 [README 中的最小示例](README.md#在同一个仓库维护多个技能)创建 `skills/<id>/SKILL.md`。新增技能不用改任何公共文件或 GitHub 设置。以下示例假设仓库已完成一次性配置，`newlabx-notes` 已经合入，且准备发布的版本是 `1.0.0`。

```sh
git fetch origin main --tags
git log -1 --oneline origin/main
git show origin/main:skills/newlabx-notes/SKILL.md
# 核对打印出的提交和版本，确认这就是需要公开的版本后再打标签
git tag -a newlabx-notes-v1.0.0 origin/main -m "newlabx-notes 1.0.0"
git push origin refs/tags/newlabx-notes-v1.0.0
```

只推送目标标签。合入与正式发布是两次独立决定。每次使用新版本，禁止重用、移动或删除已推送的发布标签。标签格式为 `<id>-vX.Y.Z`。每段为 0 或不带前导零的正整数，最多 9 位。仅接受稳定版。确认标签最终指向经 PR 合入的提交。

### 目录约定

| 文件 | 内容 |
| --- | --- |
| `SKILL.md` | UTF-8，单行字段 `name`、`slug`、`displayName`、`version`、`description`、`license` 和实际使用说明。前两项与目录相同，许可为 MIT。还可填写 `summary`、`homepage`、`tags`、`iconUrl` |
| `references/` | Markdown、文本、JSON、TOML、YAML、CSV、TSV 资料 |
| `scripts/` | 上述文本资料和 Python、JS、MJS、CJS、TS、SH、Bash、PS1 脚本 |
| `assets/` | 上述文本资料和 PNG、JPEG、GIF、WebP 资源 |

后三个目录可选，可使用子目录。目录名和文件名均不能使用 Windows 设备保留名。每个技能最多 512 个文件，合计最多 4 MiB。提交前排除缓存、构建产物、私有配置、凭据、软链接、子模块和大小写冲突。脚本不会因发布而自动执行。静态托管兼容目录沿用固定 6 个文件及 Python 版本校验，单独在无发布密钥的隔离进程检查其 CLI。

### 开发验证

在仓库根目录执行以下命令。可选的旧版安装测试使用经核对的 1.0.0 原始 ZIP 路径。

```sh
python3 -B -c "from scripts.artifacts import discover; print(sorted(discover()))"
python3 -B -m unittest tests.test_multi_artifacts tests.test_distribution tests.test_multi_marketplace tests.test_repository_policy -v
python3 -B -m unittest tests.test_release tests.test_namespace tests.test_hosting_cli_delta tests.test_hosting_upgrade -v
```

## 工作流及信任范围

1. `ci.yml` 对 PR 和 main 做只读验证。`tag.yml` 只对新建的受保护标签做无发布密钥检查。记录 **Skill release tag** 的运行 ID 用于恢复。
2. `distribute.yml` 从受保护的 main 运行，回查源仓库、标签工作流、操作者、当前权限、合入 PR 和 main 的成功检查。刚合入时可等待约五分钟。检查失败则停止。按技能排队，共享索引分支发生并发冲突时只在目标文件未变化的条件下重试。
3. `release.yml` 从标签固定的 Git 对象读取目标目录。仅构建一次，发布 `<id>-<version>.zip`、`release.json` 和 `SHA256SUMS`。先核对草稿，再核对正式版的不可变标志、来源证明、大小及摘要。各技能稳定索引为 `release-index` 分支的 `<id>/update.json`。
4. 自动提审使用核验过的同一份 ZIP。官方 SkillHub CLI 固定为 2026.8.5，并验证下载摘要。先验证团队账号和目标公开名，再记录预留信息。首发后自动绑定平台返回的条目 ID 与实际命名空间，保存 `<id>/marketplace.json` 和 `<id>/submissions/<version>.json`。不按账号名猜测命名空间，不覆盖其他发布者或团队未绑定的同名条目。
5. `reconcile.yml` 每小时第 17 和 47 分钟按待审记录核对公开结果。仅写回索引，不使用 SkillHub 发布令牌。只有回读账号、版本、条目及可下载文件一致才标记 `available`。GitHub 的运行调度和商店审核可能延迟。
6. 如果上一版仍待审，发行流程在该技能的 `deferred.json` 保存当前推荐版的原标签运行 ID、提交和清单摘要。对账完成后，由独立的分发作业重新核对原始授权和当前权限，只续提仍为最新稳定推荐且未提交的版本。新版已撤回、上次审核结果不明或权限失效都会阻止续发。若连续多版重叠，以最新推荐为准。超过 256 项待办时分批轮转。

## 仓库所有者的一次性配置

本节用于启用仓库、权限变化或凭据轮换。日常新增技能无需重复执行。仓库固定为 `NateHuangHao/newlabx-skills`，ID 为 `1508031368`。SkillHub 团队账号为 `user_e80c6639`。主分支和索引使用现有受保护规则，GitHub 不可变发布必须开启。

- main 需要通过 PR、严格的 `verify` 检查、禁止强推和删除，管理员同样受限。另一个规则集要求一位独立批准及代码所有者审批。只有 NateHuangHao 有该规则集的 PR 合入例外。未授权直接写 main。修改工作流与发布控制代码须特别核验，受保护环境限制到 main 分支，不能按工作流文件名隔离。
- 所有者可单独开发和发布。luoace 接受邀请且具有写权限后，由所有者重新同步发布名单及标签权限。账号和数字 ID 同时匹配才能生效。其他人走 PR，无发布凭据。
- 按最小权限安装专用 GitHub App，只选择该仓库，只授予 Contents 写和必要读权限。配置程序核对已选仓库模式和本仓授权，管理员还须在 GitHub 确认应用仅选中了本仓库。仅允许该应用更新 `release-index`，禁止任何人改写历史或删除分支。正式标签只允许当前发布人创建，更新与删除没有例外。
- 仓库级变量为 `TRUSTED_REPOSITORY_ID`、`TRUSTED_SKILLHUB_PUBLISHER`、`RELEASE_ACTORS` 和 `INDEX_APP_CLIENT_ID`。前三项由配置工具同步。不要在仓库级别存储发布密钥。

| 受保护环境 | 变量与密钥 |
| --- | --- |
| `github-release` | `INDEX_APP_PRIVATE_KEY`，以及仅限本仓库、Administration 只读的 `IMMUTABILITY_READ_TOKEN` |
| `skillhub-release` | 环境变量 `SKILLHUB_ACCOUNT_ID` 为发布者数字 ID。环境密钥为 `INDEX_APP_PRIVATE_KEY`、`SKILLHUB_TOKEN` |

仅通过安全的本地进程环境向配置工具提供所有者的 `GH_TOKEN`。激活还需要专用 App 的短期 `INDEX_APP_JWT` 来核对安装范围。禁止将密钥写进命令行、日志或 Git。使用已核验且与 main 对应的干净检出。配置工具默认预览，明确加 `--apply` 才写入。准备时锁定标签创建，激活前核实 main 当前 SHA、工作流与脚本逐件一致、检查通过、受保护环境、安装和凭据均就绪。

```sh
python3 -B -m scripts.configure_repository
python3 -B -m scripts.configure_repository --apply
# 在受审查工作流已合入且变量与密钥就绪后，预览并核对，再加 --apply 激活
python3 -B -m scripts.configure_repository --activate --trusted-sha "$MAIN_SHA" --index-app-id "$APP_ID"
python3 -B -m scripts.configure_repository --activate --trusted-sha "$MAIN_SHA" --index-app-id "$APP_ID" --apply
```

`MAIN_SHA` 是完整的当前 main 提交，`APP_ID` 是 GitHub App 数字 ID。激活严格限制两个环境到 main，保留禁止管理员绕过，移除会阻止所有者单人操作的人工批准条件。最后为索引 App 和发布人分别授予最小例外。激活后再预览一次应无待执行动作。人员离队时先撤销写权限和发布访问，轮换相关凭据，重新同步并检查原身份不能触发发布。

## 故障恢复

在 Actions 选择 **Distribute skill**，使用 main 和原始 **Skill release tag** 运行 ID，指定以下操作。工作流始终重新核对当前权限及对应正式版。

| 操作 | 适用情况 |
| --- | --- |
| `index` | 正式版验证通过但索引写入中断，恢复同一版本的推荐 |
| `store` | 推荐已生效且确认未提交，或上一版已核验上架后继续处理新版。重用原有资产 |
| `reconcile` | 仅核对已有回执和公开包，不发送新的提审请求 |
| `withdraw` | 撤回当前技能的稳定推荐，保留历史发布及其他技能状态。原始任务过期或发布者离职时，当前授权发布人可在 `source_run` 直接输入该正式标签，仍校验提交、不可变资产及当前推荐。发布更高修复版后恢复推荐 |

发布前主分支检查尚未结束时，等检查成功后重跑原分发。草稿不完整时先核对现有资产，重跑同一任务补齐，内容冲突即停。遇到 `submitting`、`unknown`、身份冲突、首次驳回或缺少可信 ID，先在 SkillHub 发布后台核对账号、条目、版本、回执与下载内容。结果不明时禁止重复提交、清除预留或自动重命名。只有已核实归属的条目才允许更新，缺少足够的平台证据须由维护者处理。商店失败不会删除有效的 GitHub Release。

[GitHub 工作流事件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run) · [环境密钥传递](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows) · [发布排队](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency) · [SkillHub 发布规范](https://skillhub.cn/ai/release.md)
