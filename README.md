# TodoList（再开发版 V1.0.0）

跨平台待办应用，支持 Windows、macOS、Linux 和 Android。后端是 Python，界面用 WebView 加载本地前端，数据存在本地 SQLite，不需要注册账号，断网也能用（云同步是可选项）。

## 这个仓库是什么

原项目是 [TangIsLearning/TodoList](https://github.com/TangIsLearning/TodoList)，作者已归档并明确不再维护，Gitee 上的镜像停在 2.0.0。本仓库在 2.0.0 的代码基础上继续开发，版本号从头开始计，当前是 V1.0.0。

这一版只修问题，没有重构：

- **安卓端现在可以添加附件了。** 之前移动端附件被整体禁用，根本原因是 pywebview-android 没有实现 `create_file_dialog`，Android WebView 也不会自己弹出 `<input type="file">` 的选择框——这个功能在手机上等于没有实现。现在改为调用系统文件选择器（SAF）。
- **Windows 端设置按钮点了没反应的问题做了加固。** 设置模块的初始化是一条链，任一子模块抛异常就会导致按钮永远绑不上监听。现在每步单独 try/catch，加了委托兜底入口，异常会记在 `settingsManager.initErrors` 里，方便定位到底是哪一块出的问题。

具体改了什么、为什么这么改，写在 [CHANGELOG.md](CHANGELOG.md)。

数据库结构、附件目录、配置文件格式都和 2.0.0 保持一致，可以直接替换旧程序使用，原来的 `data/todo.db` 能直接读。

## 运行

桌面端：

```bash
pip install -r requirements.txt
python main.py
```

打包 exe：

```bash
python build.py
```

安卓端：

```bash
pip install buildozer
# 把 scripts/config/buildozer.spec 复制到项目根目录
buildozer android debug
```

安卓构建需要 Android SDK 和 NDK，首次构建会下载较多依赖，建议在 Linux 或 WSL 下进行。

Python 版本用 3.10.9，这是打包脚本验证过的版本。更高的版本大多能跑，但个别 pywebview 版本在 Python 3.12 上有兼容问题。

## 功能

任务、子任务、周期任务（支持每天/每周/每月/每年、多时间点、按次数或结束日期截止，也支持 cron 表达式）、分类、标签、优先级、截止时间与提醒、附件（文件、文件夹、链接）、列表 / 日历 / 时间轴 / 统计四种视图、深色与自定义主题、中英文切换、窗口置顶、开机启动、WebDAV 同步、局域网共享、数据导出。

快捷键 `Ctrl + Space` 新建任务。输入框里 `#` 打标签、`@` 设截止时间、`*` 选分类，Tab 可以补全分类名。

## 已知问题

- macOS、Linux、iOS 我没有设备测试。代码在这几处基本没动，但能否正常运行不作保证。
- 安卓端附件走的是 SAF，各厂商 ROM 的回调行为可能有差异。我只在桩件环境和模拟器上验证过流程，真机如有异常请提 issue，最好带上机型和 Android 版本。
- 安卓端仍然不支持"关联文件夹"这类附件，系统文件选择器给不了稳定的绝对路径。
- 附件里的非图片文件（PDF、Word 等）在手机上只能看到文件名，要打开需要先同步到电脑。

## 许可

GPLv3，见 [LICENSE](LICENSE)。
