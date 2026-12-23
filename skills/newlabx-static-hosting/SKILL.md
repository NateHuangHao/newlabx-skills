---
name: newlabx-static-hosting-team
slug: newlabx-static-hosting-team
displayName: NewLabX 静态网页托管团队版
version: 1.1.0
summary: 发布静态网站，增量更新目录，查询托管链接，并在用户授权后迁移或升级技能。
description: 用于上传单个 HTML、资源文件或完整网站目录到 NewLabX，覆盖更新、查询、删除和管理团队版技能。目录上传只发送变化内容，旧服务端兼容完整包。
license: MIT
homepage: https://newlabx.com
---

# NewLabX 静态网页托管团队版

使用当前安装目录里的 Python 3.9+ 脚本。示例以技能根目录为工作目录，在 Windows 可将 `python3` 换成 `python`。若存在多个来源，先核对用户选中的目录。使用托管服务和升级本机软件是两个独立操作。

## 托管

1. 确认要发布的本地文件、远端逻辑路径和服务地址。默认服务为 `https://newlabx.com`。拒绝上传登录信息、私钥或用户未指定的文件。只允许静态内容。目录根部需有 `index.html`。隐藏路径和链接不作为普通文件发布。
2. 首次使用时由用户在交互终端执行 `python3 scripts/hosting_cli.py login`，或使用受控的标准输入配合 `login --key-stdin`。密钥可由 `NEWLABX_HOSTING_KEY` 注入。不要在聊天、日志、命令行或仓库记录密钥。地址优先级依次为 `--base-url`、`NEWLABX_HOSTING_URL`、用户配置和默认值。
3. 对已存在的项目说明覆盖会移除本地已不存在的文件。明确收到覆盖指令后才能加 `--overwrite`。删除操作同样需要明确授权，确认具体路径。
4. 成功后返回 `preview_url` 和增量统计（如有）。首次浏览需在页面输入同一托管密钥，之后使用 Cookie。保留原路径就能继续使用原链接。

```bash
python3 scripts/hosting_cli.py exists my-site
python3 scripts/hosting_cli.py upload ./dist --dir my-site --overwrite --json
python3 scripts/hosting_cli.py upload ./page.html --dir pages
python3 scripts/hosting_cli.py url my-site
python3 scripts/hosting_cli.py delete my-site --yes
```

新版协商成功时按内容摘要比对目录。仅服务器明确返回有效旧协议时才发完整包。无变更时无需上传文件。收到 409 时重新查询并核对覆盖意图。413 可能由网关或应用大小限制引起。超时、503 或结果不明时先核对目标版本和页面，禁止未经确认反复覆盖。不要将进程失败当作成功。

## 版本管理与迁移

- 运行 `python3 scripts/hosting_cli.py --version` 查看本地版本，`update --check` 手动检查。常规提醒可通过 `update --later`、`update --skip VERSION`、`update --disable`、`update --enable` 管理。关闭或拒绝提醒不影响上传。不要因检查请求自动安装软件。
- 同源更新时先展示版本、说明和来源。Windows 下从安装目录外用脚本绝对路径操作，以免工作目录被锁定。只有用户明确要升级时才执行 `python3 scripts/hosting_cli.py update --install --yes`。需要已登录、支持发布资产验证的 GitHub CLI。来源未配置、完整性校验失败或有未处理的本地修改时停止更新，保留现有技能。
- 旧版 `@user_3488f6a4/newlabx-static-hosting` 可继续使用。切换到团队来源前，先从经核验的 [团队 Release](https://github.com/NateHuangHao/newlabx-skills/releases) 解压独立副本，在该副本下执行 `python3 scripts/hosting_cli.py update --migrate OLD_ABS_DIR` 查看影响。向用户展示新旧来源、仓库 ID、目标版本、安装位置及恢复办法。仅在明确同意换源后，对同一目标加 `--accept-source OWNER/REPO@REPO_ID --target-version X.Y.Z --yes`。核对来源为 `NateHuangHao/newlabx-skills@1508031368`，版本以核验过的发布信息为准。本地改动或未知的原版副本需先停下核实。检查更新、普通升级请求均不授权换源。
- 切换后按客户端要求重载。从实际生效的新版目录执行 `python3 scripts/hosting_cli.py update --verify NEW_ABS_DIR` 并核对 CLI 版本、登录状态及已有网站 URL。需要恢复时，在用户确认后从独立可信副本执行 `python3 scripts/hosting_cli.py update --rollback OLD_ABS_DIR --yes`。凭据和偏好保存在用户配置目录或系统凭据库，禁止打包、复制到技能目录或上传。


## 许可

```text
MIT License

Copyright (c) 2026 NewLabX Skills contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
