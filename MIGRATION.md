# NewLabX 静态托管技能迁移指南

**已有的 1.0.0 可以继续使用。** 原来的登录方式、服务地址、查询、上传和覆盖命令保持可用。换技能不需要重发网站。只有想用增量上传或版本提醒时，才需要考虑迁移。

| 来源 | 如何核对 |
| --- | --- |
| ACE 原版 | [SkillHub 原条目](https://skillhub.cn/skills/user_3488f6a4/newlabx-static-hosting)，`@user_3488f6a4/newlabx-static-hosting`，1.0.0 |
| 团队正式版本 | [NateHuangHao/newlabx-skills](https://github.com/NateHuangHao/newlabx-skills)，仓库 ID `1508031368`，只认[本技能的稳定索引](https://raw.githubusercontent.com/NateHuangHao/newlabx-skills/release-index/newlabx-static-hosting/update.json)及对应的 [GitHub Release](https://github.com/NateHuangHao/newlabx-skills/releases) |
| 团队商店条目 | 打开[团队商店绑定记录](https://raw.githubusercontent.com/NateHuangHao/newlabx-skills/release-index/newlabx-static-hosting/marketplace.json)，按下文核对。首次迁移使用已验证的团队 GitHub 发布包 |

旧版没有 `update` 命令，也不会收到团队版的提醒。绑定 GitHub 账号不会自动切换发布者。**如果稳定索引打不开、显示撤回、还没有可核验的正式版，或仓库身份发生变化，请先用原版。**

以下以 PowerShell 为例。CLI 使用 Python 3.9+，在 macOS 和 Linux 可用 `python3`，将变量替换为本机的真实路径。执行安装操作时将工作目录切到所有技能目录之外，关闭其他安装或升级进程。

## 如何找到团队商店条目

发布账号为 `user_e80c6639`，公开技能名为 `newlabx-static-hosting-team`。账号名与平台分配的命名空间可能不同。发布工作流会自动同步条目编号和审核结果，用户无需手工设置。请只查询静态托管的索引，仓库中其他技能的最新版不会改变本技能的更新来源。首次审核期间，绑定记录可能尚未生成或显示 `verified=false`。此时不要猜测商店链接、安装同名技能或修改现有安装。

1. 核对上表中的绑定记录。只有 `verified=true`、`publisher` 与 `slug` 匹配、`account_id` 和 `item_id` 都是正整数时才继续。读取 `namespace` 作为商店公开名称。内部下载名 `internal_slug` 仅用于校验。
2. 在 SkillHub 查找 `@<namespace>/newlabx-static-hosting-team`。将 `<namespace>` 替换为记录中的真实值。核对发布者及版本。若无法找到或身份不符，保留原安装。
3. 确认本次版本的 `submissions/<版本>.json` 状态为 `available`，条目 ID 和摘要与对应的正式版一致。旧用户如需迁移仍需单独同意换源。通过 GitHub 直接安装的用户可以独立检查稳定版。

## 找到正在使用的那一份

1. 在 Codex 或 WorkBuddy 核对当前实际加载的 `SKILL.md`。分别确认每个客户端，不能凭同名目录推断来源。将包含该文件的绝对路径记为 `$Old`，所在客户端的 `skills` 目录记为 `$Skills`。常见示例如下，手动安装也可能没有 `@发布者` 这一层。
2. 如有 `.skills_store_lock.json`，核对完整条目标识、`installDir`、版本与命名空间。原版商店包的 `_meta.json` 中 `ownerId` 为 `870785`。保留本地改动。遇到多份副本时先指定其中一份，来源或内容不能确定时停止。
3. 记录一个已发布的逻辑路径及原链接。登录状态以原地址上的只读查询为准。不要展示密钥、复制凭据文件或在命令行里传入密钥。

```powershell
$Skills = Join-Path $HOME '.codex/skills'  # WorkBuddy 示例为 .workbuddy/skills
$Old = Join-Path $Skills '@user_3488f6a4/newlabx-static-hosting'
$Site = 'my-site'  # 换成已有项目
python "$Old/scripts/hosting_cli.py" exists "$Site"
python "$Old/scripts/hosting_cli.py" url "$Site"
```

## 只想修复 1.0.0 时

确认要同源重装后，将旧技能整个目录备份到客户端扫描范围外，备份对应的安装记录，保留其他技能。原目录应为空缺。**无需为迁移先重装旧版。**

- 使用 [SkillHub CLI](https://skillhub.cn/tutorials) 安装的命名空间副本，可用以下命令重新安装固定版。核对返回的 `targetDir` 与旧路径一致，检查实际版本、发布者和安装记录。避免使用 `--force` 覆盖现有文件。
- 手动安装的副本，可从[原发布者的 1.0.0 包](https://api.skillhub.cn/api/v1/download?slug=%40user_3488f6a4%2Fnewlabx-static-hosting&version=1.0.0)恢复到原位置。先在客户端目录外解压，核对上述元数据和文件。不要给手动副本伪造商店记录。

```powershell
skillhub install "newlabx-static-hosting@1.0.0" --namespace user_3488f6a4 --dir "$Skills" --json
python "$Old/scripts/hosting_cli.py" --help
python "$Old/scripts/hosting_cli.py" exists "$Site"
```

重载客户端，确认只保留一个入口。失败时将新副本移出扫描目录，恢复备份的原目录及该技能的记录，避免覆盖其他技能的新记录。再次查询原项目。

## 首次迁移到团队版

### 1. 先核验独立工具

从稳定索引抄录 `version`，例如 `1.1.0`。确认 `channel` 为 `stable`、未撤回、仓库 ID 和发布者与上表一致。使用已登录且支持 [release verify-asset](https://cli.github.com/manual/gh_release_verify-asset) 的 GitHub CLI。下面的命令在技能目录外创建独立副本。任一校验失败都应停止，不要运行未核验的脚本。

```powershell
$Repo = 'NateHuangHao/newlabx-skills'
$Version = '1.1.0'  # 必须替换为核验过的稳定版
$Tag = "newlabx-static-hosting-v$Version"
$Zip = "newlabx-static-hosting-$Version.zip"
if ((gh api "repos/$Repo" --jq '.id') -ne '1508031368') { throw '仓库身份不符' }
$Work = Join-Path $HOME ("newlabx-verify-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Work -ErrorAction Stop | Out-Null
gh release download "$Tag" --repo "$Repo" --pattern "$Zip" --pattern release.json --dir "$Work"
if ($LASTEXITCODE -ne 0) { throw '下载失败' }
foreach ($Asset in @($Zip, 'release.json')) {
    gh release verify-asset "$Tag" "$Work/$Asset" --repo "$Repo"
    if ($LASTEXITCODE -ne 0) { throw '来源证明校验失败' }
}
$Info = Get-Content -LiteralPath "$Work/release.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$Hash = (Get-FileHash -LiteralPath "$Work/$Zip" -Algorithm SHA256).Hash
if ($Info.sha256 -ne $Hash -or $Info.tag -ne $Tag -or $Info.repository -ne $Repo -or
    $Info.repository_id -ne '1508031368' -or $Info.publisher -ne 'user_e80c6639' -or
    $Info.slug -ne 'newlabx-static-hosting-team' -or $Info.version -ne $Version) {
    throw '版本或文件不符'
}
Expand-Archive -LiteralPath "$Work/$Zip" -DestinationPath "$Work/tool" -ErrorAction Stop
$Tool = "$Work/tool/scripts/hosting_cli.py"
python "$Tool" --version
python "$Tool" update --migrate "$Old"
```

### 2. 先看影响，再决定是否切换

上一步只预览。核对旧来源、`to`、`publisher`、`target_version`、`old_path`、`target_path` 和回退办法。手动副本会显示 `local 1.0.0`，仅支持内容与已知原版一致的副本。

用户只说“检查版本”“升级此技能”、未回复或拒绝时，到这里停止。只有用户明确同意从 ACE 换到指定团队来源、安装确定的版本和路径时，才执行下列命令。若预览版本变化，重新核验并征求同意。

```powershell
python "$Tool" update --migrate "$Old" --accept-source "NateHuangHao/newlabx-skills@1508031368" --target-version "$Version" --yes
```

工具会核对仓库身份、稳定版、发布证明、ZIP 及文件摘要，在临时目录检查新 CLI，备份所选原安装和对应记录，再切换到 `skills/newlabx-static-hosting-team`。该副本直接来自 GitHub，原商店记录随备份保留。不会把 ACE 的记录改名冒充团队商店安装。请保留独立工具目录、`$Old` 和输出中的 `rollback_path`。

### 3. 核对当前生效版本

出现 `installed` 后，按客户端要求重载或重启，检查实际加载的入口只指向输出的 `path`。从这个入口运行下面的命令。CLI 只能证明本次运行的路径和版本，客户端是否完成重载需要在客户端内核对。

```powershell
$New = Join-Path $Skills 'newlabx-static-hosting-team'
$Cli = "$New/scripts/hosting_cli.py"
python "$Cli" --version
python "$Cli" update --verify "$New"
python "$Cli" exists "$Site"
python "$Cli" url "$Site"
```

核对来源、版本和历史链接，打开原页面检查访问权限与相对资源。服务地址、系统凭据或原有用户配置文件保留在技能目录之外。原路径仍可使用。无需为验证而覆盖线上目录。以后授权更新同一站点时，使用相同逻辑路径，在服务端支持增量协议时只传变化内容。

## 以后的更新和提醒

- 说“检查版本”可查看本地与最新版本、兼容性、日期和更新内容，不会安装。每份安装默认每 24 小时最多后台检查一次。常规命令使用缓存，离线时照常托管。
- 说“升级此技能”可授权当前团队来源的升级。先查看更新内容，可用 `update --install` 预览。确认目标版本后执行 `python "$Cli" update --install --target-version "$Version" --yes`，其中 `$Version` 要改为已同意的新版本。重载后重复上面的检查。
- 已通过团队商店安装的用户请将 `$New` 设为自己实际的命名空间目录。升级只处理匹配的那一条记录。GitHub 直装副本不生成商店记录。
- 发现本地修改、身份冲突、证明不通过或正式版已撤回时保留现有版本。不要删掉自定义文件强行升级。

| 命令 | 结果 |
| --- | --- |
| `python "$Cli" update --check` | 立即检查，即使关闭了自动检查也可使用 |
| `python "$Cli" update --later` | 24 小时内不提醒 |
| `python "$Cli" update --skip "$Version"` | 跳过指定版本，更高版本仍可提醒 |
| `python "$Cli" update --disable` | 停止自动检查 |
| `python "$Cli" update --enable` | 恢复自动检查 |

## 恢复上一次安装

切换失败时工具会尝试自动恢复。遇到中断、权限不足、重载失败或需要撤回已完成的升级时，保留备份与现状，先关闭占用目录的进程。确认回退后，从之前核验过的独立工具运行下列命令。将参数设为这次操作记录的 `rollback_path`，首次迁移回退用 `$Old`，后续同源升级回退用当时的 `$New`。一次只回退最近的一次切换。

```powershell
python "$Tool" update --rollback "$Old" --yes
```

看到 `restored` 后重新加载原技能，核对路径、安装记录、`--help` 和原项目查询。若已修改新安装、旧路径被占用或记录有冲突，工具会停止。保留 `skills` 同级的 `.newlabx-hosting-updates` 备份目录，先在外部保存改动并核对归属，勿直接覆盖或删除备份。恢复本地技能不会回滚网站内容。

## 安装记录与登录

SkillHub 的安装记录可能只有发布者名称。遇到这种情况，团队版会从受保护的 `release-index` 分支读取同技能的 `marketplace.json`，将首发回执的账号和条目编号与本地商店元数据核对。记录不完整、发布者不一致或回执不可用时保留现有安装。GitHub 直装无需伪造商店记录。

登录时，团队版会把验证过的服务地址和实际凭据存储方式写入本地配置。切换到其他服务地址后请重新登录。密钥环不可用时不会改用其他来源里的旧密钥。注销若提示清理失败，先解锁凭据库，再运行一次 `logout`。
