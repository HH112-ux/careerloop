# 贡献指南

感谢你愿意改进 CareerLoop。项目当前处于 M8 内测阶段，还不是生产就绪版本；问题、复现步骤与功能建议请通过 [GitHub Issues](https://github.com/HH112-ux/careerloop/issues) 提交。

## 反馈问题

- 附版本标识（例如 `VERSION.txt` 中的 `careerloop-m8-internal-beta.x` 或提交 SHA）、运行方式（内测包、SQLite 或 PostgreSQL）与平台、页面路径、操作步骤、期望与实际结果。
- 可附脱敏截图或错误提示；不要粘贴真实简历、联系方式、API Key、Cookie、`.env`、`.private/` 内容、完整日志或未修复漏洞的可利用细节。

## 本地开发

按 [README](README.md) 的快速开始或[完整使用教程](docs/USAGE.md)准备 Python 3.12、依赖与数据库（目标数据库为 PostgreSQL 17，单机开发与定向验证可用 SQLite）。请从 `main` 创建简短描述的分支，例如 `feat/review-flow`、`fix/pdf-import`。

提交前至少运行：

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
```

涉及数据库变更时运行 `python manage.py migrate` 并验证相关流程；修改对应模块时运行相关测试（例如 `python manage.py test rewriting.test_final_review`，其余模块命令见 [docs/README.md](docs/README.md) 所列文档）。仅使用合成资料与可随时撤销的测试模型配置。

## 提交与保密

- 提交信息遵循 Conventional Commits：`feat:`、`fix:`、`docs:`、`refactor:`、`test:` 等类型加清晰说明。
- 一次提交聚焦一个目的，不混入无关格式化或重构。
- 严禁提交 API Key、`.env`、`.private/`、真实个人简历、用户数据、数据库文件、原始 PDF、生成密钥或未经授权抓取的代码与内容。
