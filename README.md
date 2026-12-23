# NewLabX Skills

[静态网页托管团队版](skills/newlabx-static-hosting/SKILL.md) 提供单文件上传、网站目录增量发布、查询、预览链接和删除命令。运行环境为 Python 3.9 或更高版本。

**发布状态**　1.1.0 为首个团队候选版。正式安装前请查看[技能专属版本索引](https://raw.githubusercontent.com/NateHuangHao/newlabx-skills/release-index/newlabx-static-hosting/update.json)和 [GitHub Releases](https://github.com/NateHuangHao/newlabx-skills/releases)。索引未建立、版本被撤回或无法核验时，请保留原安装。SkillHub 计划使用 `@user_e80c6639/newlabx-static-hosting-team`，待平台审核并核对下载内容后才能确认上架。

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

1. 贡献者在分支或 fork 提交 PR，说明改动、兼容性和验证结果。禁止添加用户网站、密钥、日志或本机配置。
2. 从仓库根目录运行 `python3 -B -m unittest tests.test_hosting_cli_delta tests.test_hosting_upgrade tests.test_release -v`。可选的原版重装测试读取 `NEWLABX_LEGACY_ZIP`，只使用核验过的 1.0.0 原包。
3. 由独立维护者审查。修改工作流、发布来源或安装逻辑需对应代码所有者批准。发布前按[发布手册](RELEASING.md)核对分支和标签保护、发行权限与发布账号。
4. 技能标签触发一次打包。经验证的不可变 GitHub Release 提供稳定版，SkillHub 提审复用同一份内容。仅合并到主分支不会触发上架，也不会自动替换本地安装。
