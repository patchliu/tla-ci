# 部署与运维

## 划分实例

`python -m tla_ci init` 把仓库中的 [完整模板](../config/example.yaml) 复制到当前用户的配置目录。已有文件不会被覆盖。配置优先级从高到低为命令行 `--config`、环境变量 `TLA_CI_CONFIG`、`~/.config/tla-ci/config.yaml`。在仓库根目录使用虚拟环境运行所有命令。

例如同一系统用户维护第二个实例时，先执行以下命令。

```bash
export TLA_CI_CONFIG="$HOME/.config/tla-ci/team-b.yaml"
python -m tla_ci init
```

在运行任何服务或账号命令前修改新 YAML。下面是需替换的片段，保留模板的其他字段。

```yaml
data_dir: ~/.local/share/tla-ci-team-b
web:
  port: 8766
  https_hosts: ["ci-b.example.org:8443"]
runner:
  work_dir: ~/.local/share/tla-ci-device-b
  device: 1
```

选择独立的 `data_dir`、端口、设备目录和可用设备。使用同一个 `data_dir` 就会共用账号和任务。CLI 会话保存在对应配置文件旁的 `<文件名>.session`，权限为 0600。独立团队使用不同系统用户和独立主机或容器，防止一个实例运行的代码读取其他实例的数据。

```bash
python -m tla_ci check
python -m tla_ci user add owner --admin
python -m tla_ci serve
```

每个进程启动时读取一次配置。调整仓库、设备、环境前先暂停领取并处理剩余任务，保持各进程配置一致后再启动。

## 依赖与执行主机

| 位置 | 准备工作 |
| --- | --- |
| 网页与队列 | Linux，Python 3.11+、PyYAML、构建好的 web/dist，SQLite 库支持 JSON 和 WAL |
| 构建 | Linux，能获取源码、子模块和编译依赖，配置 clang、LLD、Ninja、CMake、CANN 及与目标 wheel 匹配的 Python |
| 设备 | Linux，具备 NPU 驱动、CANN、npu-smi、匹配的 Python、PyTorch、torch-npu 和 pytest。设备端仅安装本轮 wheel，不联网安装传递依赖 |
| 中转（可选） | Linux 或 macOS，Python 3.11+、PyYAML、OpenSSH。只需本仓库和控制端依赖 |

- `build.python_bin` 和 `runner.python_bin` 指向含 `python` 的目录。两边 Python ABI 与 CPU 架构要匹配。有关目录填写绝对路径或以 `~/` 开头的路径，不支持空格。各路径以执行该步骤的机器为准。
- `cann` 指向含 `set_env.sh` 的 SDK 根目录。`commands` 填命令名，`packages` 填 Python 发行包名或精确版本，例如 `["pytest==8.4.2", "torch", "torch-npu"]`。检查命令加载对应的 CANN 环境，报告缺项和版本差异，不自动安装或更换依赖。
- `build.jobs` 是每个构建的编译并行度。管理员可另设 0–3 个构建槽、0–1 个回归槽，0 暂停领取。`timeout_seconds` 分别控制构建及各设备命令的时限。
- `build.ir` 和 `build.ta` 支持 `repo`、`branch` 和包含 `{pr}` 的 `pr_ref`。若有 `pr_api`，会核对接口返回的 head SHA。切换镜像时同步调整或移除不匹配的 API 地址。仓库 URL 使用 HTTPS 或 Git SSH 格式，认证交给主机上的 Git 和 SSH。可选的 `obs_url` 仅用于可信的编译器归档，manifest 中记录的完整 revision 必须与目标提交一致。默认从源码构建。
- `check` 只校验 YAML。`doctor build` 在构建机检查依赖，`doctor runner` 从 agent 所在主机按所选模式检查设备环境。两者均不编译、不占用 NPU 执行测试。实际设备可用性和 wheel 加载路径在回归任务中校验。

## 连接与常驻服务

`local` 模式设置独立的 `runner.work_dir`，防止设备环境与原始制品混用。`ssh` 模式在构建机配置 `runner.host` 对应的 SSH 别名，并确认能非交互执行 `ssh -o BatchMode=yes npu-runner npu-smi info`。使用 SSH 配置文件维护用户名、端口和身份文件。服务运行用户需要已核实目标主机身份。

`bridge` 模式在中转机配置 `build.host` 和 `runner.host` 两个别名。构建机启动 serve 和 worker，中转机启动 agent。两处使用同一版本代码和相同的设备配置。中转机上的 `bridge.checkout` 和 `bridge.config` 分别指向构建机的代码目录和 YAML。构建机代码目录下应有 `.venv/bin/python`。制品通过 `scp -3` 传输，中转机不需要保存设备密钥到构建机上。

Linux 用户服务示例假设代码位于 `~/tla-ci`，使用默认配置路径。按实际位置修改[服务模板](../deploy/tla-ci@.service)。在对应主机按需启动服务。

```bash
mkdir -p ~/.config/systemd/user
cp deploy/tla-ci@.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now tla-ci@serve tla-ci@worker
systemctl --user enable --now tla-ci@agent
journalctl --user -u tla-ci@agent -n 50
```

不同实例为模板取不同文件名并修改 `TLA_CI_CONFIG`。需要登出后运行时请核实系统用户的 linger 设置。构建机和中转机使用两个独立服务管理器时，分别安装所需角色。

## 内网访问

HTTP 服务只监听 `127.0.0.1`。团队共享可在同机使用 [nginx 示例](../deploy/nginx.conf.example) 终止 TLS。将示例地址换为实际内网 IP 和允许的来源网段，配置可信证书和私钥。把浏览器使用的主机名和非默认端口放进 `web.https_hosts`，例如 `["ci.example.org:8443"]`。反向代理必须保留 Host 和 Origin。重启 serve，运行 `nginx -t` 后按本机方式加载配置。

从同事所在网络访问登录页和 `/api/me`，应返回 200。未登录访问 `/api/runs` 应返回 401。通过授权账号验证登录、改密和任务列表。访问者无需 SSH。如果入口仅在 VPN 可达网段，访问者仍需连入该网段。

## 数据、备份与升级

账号、会话摘要、审计、计划、队列和结果保存在 `data_dir/state/ci.sqlite3`。密码使用独立随机盐和 scrypt。临时密码首次登录必须修改，临时网页会话有效 15 分钟，正式网页会话 12 小时，CLI 会话 30 天。重置密码、停用、删除和本人改密都会撤销既有会话。保留至少一个启用的管理员。仅在持有该实例本地文件权限的受信任系统用户下运行 `user` 命令。

在线备份使用 SQLite backup 接口，同时保存 `runs/` 的对应制品和日志。恢复前停止所有角色。不要只复制正在使用的 sqlite3 主文件。构建工作树和设备测试目录可能较大，删除原制品后将无法下载或复测。

旧版 SQLite 部署建议先备份到隔离目录，在新配置中指向该副本，保持 `state/` 和 `runs/` 的相对布局。先核对账号、历史任务和下载，再决定是否切换。旧版 JSON 快照可用 `python -m tla_ci migrate /path/to/snapshots` 导入，制品需已放在对应的 `runs/<id>/`。切勿让两个调度器消费同一个数据库。

## 添加外部测试仓库

关于多目标选择、Python 与 Bash 脚本和独立配置目录，请参阅[自定义 CI 套件](suites.md)。

模板中 `tla_kernels` 的 `repo: null` 表示先不启用。设置实际 Git 地址后，该套件会出现在任务和定时设置中。也可以在 `suites` 列表中添加自己的套件。

```yaml
- name: extra_accuracy
  label: 自定义精度
  repo: https://example.org/team/tests.git
  branch: main
  path: tests
  markers: npu
  case_timeout: 600
```

`path` 相对仓库根目录，`markers` 与 `keyword` 分别传给 pytest 的 `-m` 与 `-k`。每个套件运行在独立进程中。每项用例默认 600 秒超时，设为 0 关闭单项超时。外部仓由构建机在第一次使用时抓取并按制品固定提交，后续复测复用该快照。用例环境需提前准备好依赖，归档不展开 LFS 或嵌套子模块。无 `repo` 的套件随 Triton-Ascend 一起打包。`archive` 复用同次打包的另一个内置套件目录，`group` 相同的套件互斥。
