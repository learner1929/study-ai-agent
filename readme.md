# study_ai

Python 学习项目，使用 venv 虚拟环境管理依赖。

## 环境说明

- 操作系统：Windows 11
- Python 版本：3.12.10

## 一、创建 venv 虚拟环境

在项目根目录（`d:/aiWork/study_ai`）下执行：

```powershell
# 1. 检查 Python 版本
python --version

# 2. 在当前目录创建名为 venv 的虚拟环境
python -m venv venv
```

创建完成后项目目录下会生成 `venv` 文件夹。

## 二、激活虚拟环境

PowerShell 中执行：

```powershell
.\venv\Scripts\Activate.ps1
```

> 如果提示脚本无法运行（执行策略限制），先执行以下命令再激活：
>
> ```powershell
> Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
> ```

激活成功后命令行前面会出现 `(venv)` 前缀。

## 三、安装 openai 模块

激活虚拟环境后执行：

```powershell
pip install openai
```

或者不激活环境，直接使用 venv 中的 pip：

```powershell
.\venv\Scripts\pip.exe install openai
```

安装完成后可验证：

```powershell
.\venv\Scripts\pip.exe show openai
```

## 四、运行脚本

使用 venv 中的 Python 解释器运行脚本，例如：

```powershell
.\venv\Scripts\python.exe helloAgentLLM.py
```

也可以先激活环境，然后直接：

```powershell
python helloAgentLLM.py
```

## 五、IDE 配置提示

在 IDE（如 VS Code / CodeBuddy）中运行代码前，记得将 Python 解释器切换为：

```
d:\aiWork\study_ai\venv\Scripts\python.exe
```

否则会因解释器不对而提示找不到 `openai` 等模块。

## 退出虚拟环境

```powershell
deactivate
```
