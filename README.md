# NewLabX Skills

[静态网页托管团队版](skills/newlabx-static-hosting/SKILL.md) 提供单文件上传、网站目录增量发布、查询、预览链接和删除命令。运行环境为 Python 3.9 或更高版本。

**发布状态**　1.1.0 为首个团队候选版。正式安装前请查看[技能专属版本索引](https://raw.githubusercontent.com/NateHuangHao/newlabx-skills/release-index/newlabx-static-hosting/update.json)和 [GitHub Releases](https://github.com/NateHuangHao/newlabx-skills/releases)。索引未建立、版本被撤回或无法核验时，请保留原安装。SkillHub 会在首次发布后分配公开命名空间。请按[迁移指南](MIGRATION.md)核对已验证的商店地址，未上架时请保留原版。

## 在同一个仓库维护多个技能

仓库完成[一次性发布配置](RELEASING.md)后，新增技能只需提交一个独立目录。例子中的笔记技能只包含 `skills/newlabx-notes/SKILL.md`。

```markdown
---
name: newlabx-notes
slug: newlabx-notes
displayName: NewLabX 笔记整理
version: 1.0.0
description: 将会议笔记整理成摘要和行动清单。
license: MIT
---
请根据用户提供的会议记录，整理决定、负责人和截止日期。
```

1. 目录名与 `name`、`slug` 一致。使用 2–128 位小写英文字母、数字及单连字符，开头和结尾为字母或数字，避开 Windows 设备保留名。每项元数据写在一行，正文不能为空。当前仓库采用 MIT 许可，请确认有权公开全部内容。
2. 可选的脚本、资料和图片分别放在同目录的 `scripts/`、`references/` 和 `assets/` 下。纯文档技能无需 CLI、配置文件或单独的工作流。根目录只放 `SKILL.md`。具体文件类型和大小限制见[发布手册](RELEASING.md)。
3. 通过 PR 合入 `main`。授权发布人给已合入的提交推送一个稳定版标签。例如 `newlabx-notes-v1.0.0`。普通提交以及合入操作不会发布。
4. 工作流校验该技能并生成 GitHub Release，更新本技能的稳定索引，再用同一份内容向 SkillHub 提审。平台审核通过、可下载且内容一致后标为已上架。前一版仍待审时，核实其上架后自动续提最新的稳定推荐。新版本改动技能内容及版本号后再打新标签，无需回填商店条目 ID。

静态托管保留旧目录 `newlabx-static-hosting`、公开名 `newlabx-static-hosting-team` 和原有的脚本及配置校验。其他技能不能占用这两个标识。用户按各技能的 `release-index/<id>/update.json` 查找稳定版本，避免安装到其他技能。

## 已有用户

原来的 `@user_3488f6a4/newlabx-static-hosting` 1.0.0 可以继续使用。保持服务地址和远端路径，旧链接依然有效。需要增量上传时，请阅读[迁移与回退指南](MIGRATION.md)。切换来源和常规升级都需要明确同意。

## 在已验证的技能目录中使用

```sh
python3 scripts/hosting_cli.py --version
python3 scripts/hosting_cli.py login
python3 scripts/hosting_cli.py exists my-site
python3 scripts/hosting_cli.py upload ./dist --dir my-site --json
python3 scripts/hosting_cli.py url my-site
```

远端已有网站时，明确要替换整个目录后才使用 `--overwrite`，本地缺少的远端文件会被删除。只更新一个文件时，仍应传入完整的本地网站目录。

协商成功后，`stats` 分别统计新增、修改、删除和复用文件。原始变化字节为 `changed_bytes`，压缩包为 `archive_bytes`，清单和表单为 `metadata_bytes`，上传请求体合计为 `request_bytes`，不含查询流量和 HTTP 头。同内容覆盖时只查询。旧服务端明确返回旧协议才走完整包。断线后先核对远端，避免重复覆盖。

## 协作与发布

- 通过分支或 fork 提交 PR，说明改动和验证结果。不要加入密钥、用户网站、日志或本机配置。
- 在仓库根目录运行 `python3 -B -c "from scripts.artifacts import discover; print(sorted(discover()))"` 校验全部技能。测试命令见[发布手册](RELEASING.md)。原版重装用例通过 `NEWLABX_LEGACY_ZIP` 读取核验过的原版 ZIP。
- 所有更改都经 PR 和最新的 `verify` 检查。仓库所有者可独立合入自己的 PR。其他维护者需要独立批准和对应的代码所有者审查。发布人由仓库策略统一管理。
