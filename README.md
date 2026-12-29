# CareerLoop · M1

本地中文求职工作台。支持个人账户、自配 OpenAI 兼容模型、导入简历和手贴 JD。使用 Python 3.12、Django 5.2 LTS、PostgreSQL 17、psycopg 3、Django 模板及原生 JavaScript。

## 在已配置的工作区启动

已有 `.venv` 和 `.env` 时保留原配置。先确认对应的 PostgreSQL 正在运行。本次本地交付使用独立的 PostgreSQL 17，启动命令写在本机的 `.env` 注释里，重启电脑后可按注释恢复。

```sh
source .venv/bin/activate
python manage.py migrate
python manage.py check
python manage.py runserver 127.0.0.1:8000
```

打开 [本地工作台](http://127.0.0.1:8000/)，选择「注册新账户」。没有预置账户。开发服务器只供本机体验，按 Ctrl+C 退出。

## 新环境安装

准备 Python 3.12 和可用的 PostgreSQL 17 实例。在项目根目录执行以下命令。也可用 `uv venv --python 3.12` 和 `uv pip install -r requirements.txt`。

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
createdb careerloop
```

默认连接本机 PostgreSQL，使用当前系统用户。若已有独立数据库，跳过建库，在 `.env` 按实际情况填写 `DB_NAME`、`DB_HOST`、`DB_PORT`、`DB_USER`、`DB_PASSWORD`。本机暂无 PostgreSQL 时可将 `DB_ENGINE` 改成 `sqlite` 做单机体验。切换数据库后需重新执行上面的迁移及启动步骤，数据不会跨库复制。

## 走通入口流程

1. 注册后自动登录。可从顶部退出，使用用户名和密码再次登录。
2. 进入「模型设置」，填写包含版本路径的 Base URL、模型名称和可选 API Key。比如本机 Ollama 可用 `http://127.0.0.1:11434/v1` 加实际已加载的模型名。也可使用 LM Studio、vLLM 或公网 HTTPS 接口。仅支持回环地址和公网服务，不支持局域网私有地址。
3. 「保存并测试连接」先保存配置，再请求 `POST {base_url}/chat/completions`，发送固定的 Hi 和 `max_tokens=1`。测试可能计费。即使关闭启用开关，也可手动测试。模型配置不影响导入或建档。无需提供真实密钥即可体验其他流程。
4. 在「简历初稿」导入非加密文本 PDF（扩展名 .pdf、MIME application/pdf，最大 5 MiB 即 5,242,880 字节，最多 5 页，均含边界），或粘贴「使用 SQL 完成校园社团活动数据统计。」。下载原 PDF 对照，点击「修正初稿」保存第 2 版，切换版本查看原文。扫描件、解析失败、疑似乱码在保存前拒绝，可改用文本。多栏顺序或字体映射可能出错，请人工核对。
5. 在「目标岗位 JD」新建虚构的「星河公司 / 数据分析实习生」，粘贴「要求 SQL，每周至少四天。」，链接可空。查看「用户提供／外部未核验」标识。编辑保存新版本，可回看第 1 版。删除前会确认整个岗位及所有版本。
6. 可在另一浏览器会话注册第二个账户，核对列表、模型设置和原稿下载权限。访问他人的记录返回 404。

## 本地数据

- 数据库会话和业务数据保存在所选数据库。原 PDF 使用随机文件名存于 `.private/originals/`，只经本人登录鉴权后下载。不要把工作区或私有目录作为静态网站发布。
- 首次启动在 `.private/` 生成独立的 Django 与 Fernet 密钥文件，也可通过同名环境变量 `DJANGO_SECRET_KEY` 和 `MODEL_ENCRYPTION_KEY` 提供。后者需为有效的 Fernet 密钥。备份时分开妥善保管，丢失加密密钥后需重新填写 API Key。
- API Key 加密入库，页面不回显。留空沿用原密钥，勾选清除可删除，更换接口需重新填写或清除。仅将密钥填在专用输入框。测试不回显服务错误正文，不会发送简历或 JD。
- 本阶段没有岗位抓取、模型分析或改写、审核、导出和自动清理。仅供本机使用，建议用合成材料体验。
