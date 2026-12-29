# 参与贡献

欢迎 issue 和 PR。报告现场计数偏差、改进稳定判定、适配更多纸种、完善文档都很有价值。

## 报告问题

- 请写明环境（操作系统、Python 版本、模拟设备还是 USB 串口）以及期望结果与实际结果。
- 实物问题请尽量附上：接线方式、Arduino IDE 开发板设置、纸种与单张克重、参考张数、稳定读数与估算值、是否每次放纸前都重新去皮。
- 单个 ±1 张的现象往往和零点漂移、参考张数或取整边界有关，不一定是软件错误；请先按设计文档 7.2 节复测。
- **不要贴出真实分发记录、人员名单、本机用户名与绝对路径、任何 token 或密钥**；发日志前请先脱敏。

## 开发与测试

在仓库根目录：

```powershell
python -m pip install -r requirements.txt   # 仅串口相关测试需要 pyserial
python -m py_compile counter_core.py paper_counter.py tests/serial_loopback_test.py
python counter_core.py selftest
python paper_counter.py --selftest
python paper_counter.py --smoke
python tests/serial_loopback_test.py
```

- 模拟设备模式必须始终能在没有硬件、没有 pyserial 时运行；串口依赖保持可选。
- `counter_core.py` 核心算法只使用 Python 标准库，不引入联网或遥测代码。
- 稳定判定、取整规则或标定逻辑的改动会直接影响现场读数：请在 PR 中说明依据，并同步更新设计文档与测试输出。
- 固件或硬件改动请注明开发板设置、接线变化与验证方法；没有做过的实物验证不要写成已验证。

## 提交约定

- 一个 commit 聚焦一件事，提交信息说明“改了什么、为什么”。
- 不要提交 `profiles.json`、`分发记录.csv`、`校准记录.csv`、`_deps/`、`runtime/`、便携版 zip、`__pycache__/` 或 `_smoke_*` 临时目录。
- 提交贡献即表示同意按 [MIT License](LICENSE) 发布。
