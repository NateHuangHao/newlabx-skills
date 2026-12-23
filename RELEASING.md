# NewLabX 静态网页托管团队版发布指南

团队已指定 [NateHuangHao/newlabx-skills](https://github.com/NateHuangHao/newlabx-skills)（个人名下公开仓库，ID `1508031368`）、SkillHub 发布账号 `user_e80c6639` 和技能名 `newlabx-static-hosting-team`。首发后由平台分配公开命名空间。个人仓库所有者有最终管理权。先落实独立维护、审批及交接安排。首次公开、凭据配置、正式发布和用户机器迁移各自需要授权。绑定 GitHub 账号不会授予 ACE 条目权限。不要改动原条目，也不要将新地址写成已经上架的安装链接。

## 谁负责什么

- 团队至少有两名独立维护者，使用各自账号和多因素认证。贡献者从 fork 或工作分支提 PR。合并人核对来源、授权、测试和兼容性。发布人只从完成审查的 `main` 提交打标签。环境审批人独立核对运行、目标账号和版本。
- 首次导出前，逐文件核对原始授权和版权声明。只复制获准公开的本技能目录、必要测试、发布脚本、工作流和文档。创建独立历史，检查全部文件和历史中的凭据、个人资料、业务源码、旧配置、截图和用户文件。技能目录还有自动白名单检查。私有基线和联测记录保留在私有工单，不把私有代码或附件带到公开仓库。
- 后续只在团队仓维护新版 CLI。原服务端仓保留旧版兼容样本和契约测试。每次联测记录双方完整提交 SHA、测试命令及结果。GitHub 侧保留 PR、审批人、运行链接、版本清单和商店回执。

## 启用前核对

1. 确认公开仓库的所有者及数字 ID。在 `.github/CODEOWNERS` 的各条规则中配置所有者和至少一位独立维护者，核实双方均具有写权限。单人配置下发布预检会拒绝继续。保护默认分支 `main`，要求 PR、独立审查、代码所有者批准、过期批准失效和 `Skill checks / verify` 通过。限制工作流修改，禁止直接推送、强推和删除。给普通贡献者只读权限，默认工作流令牌只读，关闭向 fork PR 提供写权限或密钥的选项。
2. 创建并保护 `release-index` 分支，分开设置更新限制和历史保护。仅为索引专用 GitHub App 在更新限制中配置例外，禁止强推和删除的规则不设例外。App 仅安装到此仓库，授予 Contents 读写。两个受保护作业各自签发短期安装令牌，仅用于索引路径的条件写入。普通 `GITHUB_TOKEN` 不用于写索引。为标签 `newlabx-static-hosting-v*` 建立独立的创建限制与禁止修改、删除规则，仅发布团队可创建。开启[不可变发布](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/establish-provenance-and-integrity/prevent-release-changes)。
3. 核实团队在 SkillHub 的发布权限、账号 handle、数字账号 ID 和后台已有条目。首次未分配命名空间时使用 `AUTO`，不得按账号名或前缀猜测。检查同名待审、已驳回或未公开记录，确认新条目标识可用。发生冲突时停止，经审查后统一更名。严禁使用原发布者或原条目标识。
4. 通过 PR 配置 `skills/newlabx-static-hosting/config.json`。`repository` 填实际 `OWNER/REPO`，`repository_id` 填仓库数字 ID 字符串，`publisher` 填不含 `@` 的 handle，`slug` 与技能 `name`、`slug` 一致。`update_url` 精确设为 `https://raw.githubusercontent.com/OWNER/REPO/release-index/newlabx-static-hosting/update.json`。首次创建条目时 `skill_id` 留空，收到首份回执后再固定。
5. 创建两个[受保护环境](https://docs.github.com/zh/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)。限定上述标签，要求独立批准且禁止自行审批。确认下列配置后再启用发布。不得把环境密钥设成普通仓库密钥。

| 作用域 | 配置 | 取值 |
| --- | --- | --- |
| 仓库变量 | `TRUSTED_REPOSITORY_ID` | 批准的仓库数字 ID |
| 仓库变量 | `TRUSTED_SKILLHUB_REF` | 发布身份 `@user_e80c6639/newlabx-static-hosting-team`，仅用于校验账号及技能名。商店公开坐标另行核对 |
| 仓库变量 | `RELEASE_ACTORS` | 获准打标签和重跑的 GitHub 登录名，用英文逗号分隔 |
| 仓库变量 | `INDEX_APP_CLIENT_ID` | 索引专用 GitHub App 的 Client ID |
| 两个发布环境各自的密钥 | `INDEX_APP_PRIVATE_KEY` | 仅用于签发索引写入令牌的 App 私钥，不配置到普通仓库密钥 |
| `github-release` 环境密钥 | `IMMUTABILITY_READ_TOKEN` | 限此仓库、短期有效、[Administration 只读](https://docs.github.com/en/rest/repos/repos#check-if-immutable-releases-are-enabled-for-a-repository)，仅用于检查不可变发布开关 |
| `skillhub-release` 环境变量 | `SKILLHUB_ACCOUNT_ID` | 团队账号数字 ID |
| `skillhub-release` 环境变量 | `SKILLHUB_NAMESPACE` | 首次填 `AUTO`，核实后可固定实际命名空间，不含 @。已绑定后禁止自动改名 |
| `skillhub-release` 环境变量 | `SKILLHUB_ITEM_ID` | 首次创建明确填 `NEW`，拿到回执后改成该条目数字 ID |
| `skillhub-release` 环境密钥 | `SKILLHUB_TOKEN` | 团队专用最小权限发布令牌，仅供实际提审步骤使用 |

先验证普通贡献者、外部 fork、无审批的 PR、失败检查、未合入提交及未授权标签均无法进入发布作业。若规则或权限无法满足，保持发布关闭。人员离队时先暂停审批，撤销其团队、仓库、标签、环境及 SkillHub 权限，从 `RELEASE_ACTORS` 移除账号，吊销并轮换令牌。由另一位维护者验证旧令牌失效、只读检查与新身份可用，记录时间和操作人，禁止保存令牌值。

## 一次发布

1. PR 同步修改 `SKILL.md`、`config.json` 与 `hosting_cli.py` 的稳定版本号。写清变更内容、兼容范围和回退方法，合并提交标题将作为默认发布说明。先运行 `python -B -m unittest tests.test_release -v`。PR 工作流只读，第三方 Action 固定完整提交，升级时复核来源。
2. 获批后，发布人针对已合入 `main` 的完整 SHA 创建并推送唯一标签，例如 `newlabx-static-hosting-v1.1.0`。工作流按技能串行运行。首先核对仓库、标签、提交、发布人及重跑人身份，运行单测、白名单与敏感信息检查。随后生成一次 ZIP、`release.json` 和 `SHA256SUMS`，从解压目录做 CLI 版本自检和[固定版 SkillHub CLI](https://skillhub.cn/tutorials) 无凭据 dry-run。固定下载地址、版本与摘要见 `scripts/marketplace.py`。升级时先复核官方来源、摘要和返回格式。
3. 在 `github-release` 核对不可变发布开关，上传草稿资产，回读逐字节比对后转正。重新下载三个资产，核对 GitHub 返回的大小、摘要、来源证明、清单及文件内容。失败保持旧索引。相同版本只接受已验证的一致结果。校验成功后按现有记录的 blob SHA 更新 `release-index` 分支的 `newlabx-static-hosting/update.json`。拒绝乱序降级和同版本覆盖。
4. 在 `skillhub-release` 回读当前稳定版与商店记录。首次用 `AUTO` 和 `NEW`，先按公开技能名查重并用专用令牌核对账号名及数字 ID。若已绑定，则必须核实原条目 ID 和命名空间，公开版本低于待提交版本却没有可信条目 ID 时停止。解压已核验的同一 GitHub 资产，再次预检后自动提审。提交前在技能索引目录预留 `marketplace.json` 和 `submissions/<version>.json`，回执只记身份、版本、SHA、运行链接和状态。首次收到条目 ID 后核对后台，立即设置 `SKILLHUB_ITEM_ID`，下一版 PR 将该数字以字符串写入 `skill_id`。平台若不返回可验证 ID，停止并人工核对。
5. 首发回执中的公开网址或命名空间仅作为待核对线索。若未返回地址，保留空值，后续按技能名发现。若无法唯一发现，可将后台显示的真实命名空间写入 `SKILLHUB_NAMESPACE`，再执行 `reconcile`。对账不提交技能、不使用商店令牌，禁止因为地址未生成而重发。平台返回未知状态、缺少数字条目 ID 或与已绑定信息冲突时，先在后台人工核对。
6. 审核完成后运行 `reconcile`。逐一比对可下载的版本、发布者、平台 `_meta.json` 和所有有效文件摘要。允许平台重新压缩 ZIP。验证成功后才将实际命名空间和内部下载名写入 `marketplace.json` 并设置 `verified=true`，本次版本记为 `available`，随后才能公告已上架。商店发布不会改动旧用户的本地安装，跨来源迁移需逐次确认。

## 故障处置

从正式标签发起独立操作。以下示例只对账，无需商店令牌。使用前替换为实际受保护标签。

```bash
gh workflow run release.yml --ref newlabx-static-hosting-v1.1.0 -f operation=reconcile
```

| 操作 | 使用时机 | 边界 |
| --- | --- | --- |
| `index` | GitHub 正式版已验证，索引写入失败 | 重新校验原资产并重试索引，不重打包 |
| `store` | 提审前账号、平台、网络或权限故障已恢复 | 只允许当前稳定版，先查回执和线上内容，不重发未决请求 |
| `reconcile` | 已提审、超时、限流、审核完成 | 只读商店，核对成功才更新回执 |
| `withdraw` | 当前推荐版本有问题 | 去掉下载地址，标记撤回，保留不可变版本与回执，禁止重复推荐同版本 |

- 草稿上传中断时优先重跑原运行失败作业以复用原工件。已有资产不一致则暂停，核对提交和草稿。禁止覆盖正式资产、移动标签或直接回退稳定索引。
- `pending_review` 表示等待审核或公开回读。`submitting` 和 `unknown` 均可能已提交。等待平台结果并对账。公开接口未提供后台驳回信息时由维护者核实审核记录，独立复核后更正受保护回执为 `rejected`，保留原因和历史。不得凭空创建成功记录。仅在确认平台未接收请求后，经独立审批修正冲突或未决记录，再用 `store`。
- 商店故障不会撤回有效 GitHub 版本。内容需修复时发布更高版本。若有安全风险，同时在 SkillHub 后台处理问题版本并通知用户。撤回推荐无法删除已下载的副本，已安装用户可自主恢复备份。新版本经同一流程验证后恢复推荐。
