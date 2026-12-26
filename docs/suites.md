# 自定义 CI 套件

一个套件对应页面中的一个勾选项。部署者在 YAML 定义入口和参数，提交者在新建任务、已有包复测或定时设置里选择名称。网页和提交 API 只接受已配置的套件名称，无法临时传入脚本命令。

## 添加一个套件

可以直接在部署配置的 `suites` 列表追加一项。若希望每个套件单独维护，在主配置顶层加入下面这行。

```yaml
suite_dir: suites.d
```

在主配置文件旁创建 `suites.d/`。每个 `.yaml` 或 `.yml` 文件写一个对象，不加列表前缀。先读取主配置中的套件，再按文件名排序追加目录中的套件。不同实例可以选择不同目录。只用目录时在主配置中写 `suites: []`，至少启用一个套件。

例如要在已有的 `tla_ut` 快照里只跑 kernels 目录下的精度测试，将以下内容保存为 `suites.d/10-kernels.yaml`。

```yaml
name: kernels_accuracy
label: Kernels 精度
description: 只跑 kernels 目录里的 test_run 系列
archive: tla_ut
path: third_party/ascend/unittest/tla_ut/kernels
keyword: test_run
include_blacklist: true
group: ut
case_timeout: 600
```

`archive` 复用已有内置套件的归档，路径仍从仓库根目录算起。复用归档不会自动执行原套件。相同 `group` 的选项互斥。使用 `keyword: test_run` 时插件只保留 `test_run` 和 `test_run_*`，跳过标记仍然生效。

```bash
python -m tla_ci check
python -m tla_ci suites
```

检查配置后，在队列空闲时重启 serve、worker 和 agent，保持同一实例的配置一致。刷新网页，展开“查看执行范围”核对入口。CLI 在登录后也可提交任务。

```bash
python -m tla_ci run --suite kernels_accuracy
python -m tla_ci run --build-id "$BUILD_ID" --suite kernels_accuracy --suite dsa_perf
```

## 精确选择文件、类、函数和参数

下面的路径和仓库为示例，替换成自己仓库中的 pytest 节点。可在测试仓库用 `python -m pytest --collect-only -q` 查询实际节点名。

```yaml
name: attention_smoke
label: Attention 冒烟
repo: https://example.org/team/tests.git
branch: main
targets:
  - tests/test_decode.py::test_run[small]
  - tests/test_prefill.py::TestPrefill::test_tail
  - tests/test_merge.py
markers: not slow
case_timeout: 180
```

- 默认 `type: pytest`。单入口使用 `path`，多入口使用 `targets`。同一套件的所有目标由一个 pytest 进程收集，`markers` 和 `keyword` 对全部目标生效。每条用例独立统计。
- 未指定 `repo` 或 `archive` 时，从本次 Triton-Ascend 提交归档目标文件或目录。用 `inputs` 补充需要的 conftest、辅助模块或数据文件。只提取节点所在文件，节点选择在执行阶段生效。
- 指定 `repo` 与 `branch` 时，首次运行会固定外部仓提交，复测同一制品时复用快照。`repo: null` 会隐藏该套件。已有制品只能运行其归档中已有的内置文件，新增文件需要重新出包。
- `default: true` 表示默认勾选。没有显式默认项时选择第一个已启用套件。`--case-path` 仅适用于一个以目录为 `path` 的 pytest 功能套件。

## 执行 Python 或 Bash 脚本

脚本使用同一套制品校验和设备环境，工作目录为解包后的对应仓库根目录。以下两段配置分别放入两个文件。

```yaml
name: check_output
type: python
path: ci/check_output.py
inputs: [ci/fixtures]
args: ["--dtype", "bf16", "--size", "128"]
case_timeout: 120
```

```yaml
name: smoke
type: bash
repo: https://example.org/team/tests.git
branch: main
path: ci/smoke.sh
args: ["--quick"]
case_timeout: 300
```

一个脚本计为一条用例。退出码 0 为通过，普通非零退出为失败，超时、信号终止和找不到脚本记为异常。脚本输出保留在日志中。失败后仍会继续执行本任务选中的后续套件。单项超时默认为 600 秒，设为 0 关闭单项超时，设备命令总时限仍由 `runner.timeout_seconds` 控制。

`args` 必须是字符串列表，按原值逐项传递。禁止把密码、令牌和私钥放入配置、参数或日志。脚本和 PR 以设备机或构建机的系统用户权限运行，只使用可信来源。

## 变更与复测

任务按配置顺序执行并保存所选定义。CLI 使用 `--build-id` 复测原回归且不指定套件时，沿用原任务选择。显式选择套件时读取当前定义。更改测试目标、筛选条件或脚本参数会重新建立通过数基线，修改显示名称和描述不会。定时计划保存套件名称，删除或重命名后请重新保存计划。失效的计划会记录错误并跳过，其他构建仍能继续。
