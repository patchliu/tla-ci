# TLA CI

自托管的 Triton-Ascend / AscendNPU-IR 构建与 NPU 回归平台。团队成员可以从浏览器选择两个仓库的主线或 PR，生成内含编译器的 wheel，再用同一个制品复测精度、性能和失败用例。

- **结果可追溯**。任务记录源码提交、编译器摘要、wheel、用例快照和逐条日志。仪表盘显示运行阶段、设备状态、通过数变化和失败分类。
- **五种套件**。内置 `tla_ut` 全量、`tla_ut` 精度、`tla-kernels` 精度、DSA 和 MLA 性能。外部套件默认停用，填入自己的 Git 地址后启用。
- **独立部署**。每个实例有自己的配置、SQLite、账号、制品目录和执行队列。可以在一台 Linux 主机上运行，也可以分开构建和设备测试。

[自定义 CI 套件](docs/suites.md) · [部署指南](docs/deployment.md) · [配置模板](config/example.yaml) · [执行流程与模块职责](docs/architecture.md) · [开发与验证](CONTRIBUTING.md)

## 先在本机打开页面

准备 Python 3.11+（含 SQLite 和 scrypt）、Node.js 22.12+、npm 和 Git。Linux、macOS 都可以运行网页和管理命令。这一步无需 NPU 或 CANN。

```bash
git clone https://github.com/patchliu/tla-ci.git
cd tla-ci
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix web ci --ignore-scripts
npm --prefix web run build

python -m tla_ci init
python -m tla_ci check
python -m tla_ci user add admin --admin
python -m tla_ci serve
```

按提示输入两次临时密码，打开 [本机回归中心](http://127.0.0.1:8765/)，用刚创建的账号登录并改密。默认没有预设账号或密码。网页可以先独立运行，启动构建和执行进程后才会消费队列。

## 选择部署方式

编辑 `~/.config/tla-ci/config.yaml`。按照目标机器填写 Python 的 bin 目录、CANN 根目录、命令和依赖包列表、设备号以及源码分支。完整例子见 [example.yaml](config/example.yaml)。

| runner.mode | 在哪运行 agent | 适用环境 |
| --- | --- | --- |
| `local` | 构建机 | 本机有 NPU，制品通过本地目录复制 |
| `ssh`（默认） | 构建机 | 构建机通过 SSH 直连设备机 |
| `bridge` | 独立中转机 | 中转机能通过 SSH 连接构建机和设备机，两端无需互通 |

在构建机执行 `python -m tla_ci doctor build`，在运行 agent 的机器执行 `python -m tla_ci doctor runner`。检查通过后，分别在对应主机的独立终端启动 `python -m tla_ci worker` 和 `python -m tla_ci agent`。服务常驻、内网 HTTPS、SSH 别名和多实例部署见[部署指南](docs/deployment.md)。

> 只向可信成员开放。普通用户可触发构建和设备测试，所选 PR、构建脚本和测试代码会以执行主机的系统用户权限运行。使用专用低权限账号和隔离环境，避免执行未经审查的外部提交。不要把本机配置、密钥、数据库或运行目录加入 Git。

## 本地管理账号

在持有数据库的机器上使用相同配置执行。首次创建管理员、忘记密码或网页不可用时都可以使用这些命令。

```bash
python -m tla_ci user list
python -m tla_ci user add developer
python -m tla_ci user reset developer
python -m tla_ci user disable developer
python -m tla_ci user enable developer
python -m tla_ci user delete developer
```

新增管理员时添加 `--admin`。新增和重置默认隐藏输入，自动化可用 `--password-stdin` 从标准输入读取一行临时密码。管理员也可以在网页 `/admin` 管理用户、查看审计、调整并发上限。

## 自定义套件

可以将多个 pytest 文件、函数或参数化用例组合成一个套件，也可以运行 Python 或 Bash 脚本。在部署配置的 `suites` 下添加定义，或设置 `suite_dir: suites.d`，在配置文件旁的 `suites.d/` 目录中每个 YAML 写一个套件。用 `python -m tla_ci suites` 查看启用的名称与范围，更新配置后重启相关服务。

网页的新建任务、已有包复测、定时任务共用套件列表。CLI 使用 `--suite` 按名称选择，可重复传入。完整示例、脚本退出码和归档规则见[自定义 CI 套件](docs/suites.md)。

## 提交回归

网页中新建任务，留空 PR 使用配置的默认分支。只出包的任务可以在详情页下载 wheel，之后用该任务 ID 再次回归。也可在运行网页的主机上使用以下命令。

```bash
python -m tla_ci login
python -m tla_ci run --build-only --async-submit
python -m tla_ci status
python -m tla_ci run --suite tla_accuracy
python -m tla_ci run --build-id "$BUILD_ID" --suite dsa_perf --suite mla_perf
python -m tla_ci logout
```

可组合 `--ir-pr`、`--ta-pr`。使用 `--build-id` 时不再指定 PR。单文件复测可附加 `--suite tla_ut --case-path cube/allocation.py`。同步运行返回 0 表示已出包或测试通过，1 表示用例失败，2 表示基础设施、构建或覆盖异常。

## License

[Apache-2.0](LICENSE)
