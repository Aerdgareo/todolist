# 更新记录

## V1.0.0

再开发分支的第一个版本，基于上游 2.0.0 的代码。这一版只修问题，不改架构，不动数据格式。

### 安卓端可以添加附件

**现象**：手机上新建任务时附件区是灰的，加不了文件；编辑或复制带附件的任务会被直接拦下并提示"请在桌面端操作"。

**原因**：`select_attachment_files` 调用的是 pywebview 的 `create_file_dialog`。pywebview-android 没有实现这个方法，Android WebView 本身也不会触发 `<input type="file">` 的原生选择流程。两个条件叠加，这个功能在安卓上没有可用的实现路径。上游的处理方式是在 `85eb005f` 里把移动端附件整体禁用，并连带禁止编辑、复制、删除带附件的任务，因为附件列表一旦提交为空，后端会当成"已移除"把文件删掉。

**改动**：

- 新增 `backend/platforms/impl/mobile/android_file_picker.py`。通过 `Intent.ACTION_OPEN_DOCUMENT` 调起系统文件选择器（SAF），从 `ContentResolver` 读 `DISPLAY_NAME` 和 `SIZE` 拿到真实文件名与大小，再把 `content://` 的内容复制到应用缓存目录，返回一个普通文件路径。后续流程与桌面端完全一致，仍然是"复制进附件目录"，存储模型没有变化。
- 用 SAF 而不是直接读路径，好处是不需要申请任何存储权限，也绕开了 Android 11 之后的分区存储限制，用户在系统选择器里选什么就能给什么。
- `select_attachment_files` 在安卓上改走这个选择器，桌面端保持原样。
- 新增 `get_attachment_preview` 接口，把图片读成 data URL 返回。安卓无法用 `file://` 读取应用私有目录，为附件单独配一个 FileProvider 又太重，图片预览走这条路最省事。

### 附件按钮按平台能力显示

移动端附件从"整体只读"改成"按能力降级"：

- `get_platform_info` 增加了附件能力矩阵（`file` / `link` / `folder` / `open_local`），前端不再按 `is_mobile` 写死分支。以后加平台只改后端。
- 移动端可以上传文件、加链接、删除附件，只有"关联文件夹"隐藏，因为安卓没有稳定的绝对路径语义。
- `getAttachments()` 现在始终回传完整列表，已有附件按 `id` 原样提交。之前只读态返回空数组，编辑保存会把附件当成已移除处理，属于实打实的数据丢失路径。这个改了之后，编辑 / 复制 / 删除任务的三处移动端拦截就没有必要了，一并去掉。
- 任务详情里图片附件在移动端走内联预览，新增了遮罩层样式。其它类型提示通过"同步数据"到电脑上看。删除任务的确认文案会明确说有 N 个附件会一起删掉。

### 设置入口加固

**现象**：Windows 端点齿轮没有反应。

**原因**：`SettingsUIManager.init()` 是一条串行的链：`initDOM` → `bindEvents` → `restoreSettings`。任一环抛异常，后面的 `bindEvents` 就不会执行，`#settings-btn` 永远绑不上监听。表现就是点了没反应，控制台只有一行初始化失败，用户完全看不出发生了什么。

**改动**：

- `init` 拆成分阶段 try/catch，某一步失败只记录，不中断后续步骤。
- 加了一个 document 级的点击委托作为兜底入口，`#settings-btn` 的点击不再依赖 `init` 成功。
- `openModal` 懒加载 `#settings-modal`，面板内各项刷新分开执行，单项失败不影响弹窗打开。
- `closeModal` 对 `#smart-key-show` 做了判空，否则元素缺失时弹窗关不掉。
- 新增 `reportError`，异常同时写日志并留在 `settingsManager.initErrors` 数组里。现场排查时可以直接读出是哪个子模块把设置打死的。

### 版本号

- `backend/config.py` 的 `APP_VERSION` 改为 `1.0.0`。
- `scripts/config/buildozer.spec` 的 `version` 改为 `1.0.0`。
- 设置 → 关于里显示当前版本。

### 验证

新增两组离线测试，不需要设备也不需要联网：

- `tests/test_android_file_picker.py`：用 jnius / android 的桩件模拟设备，覆盖用户取消、单选、多选三种情况，并逐字节校验复制出来的内容（包括 `jarray('b')` 有符号字节的还原）。
- `tests/test_attachment_flow.py`：覆盖图片预览接口、编辑任务后附件与实体文件是否都保留、附件数量超限的校验。

设置入口的加固在真实的 Edge WebView2 窗口里验证过：正常点击 `display=flex`；注入 `loadThemeColorEditor` 抛错后再点仍然是 `flex`，`initErrors` 里记录到了具体原因。

**没验证到的部分**：SAF 在具体机型上的回调时序（`startActivityForResult` 的结果返回、`Files.copy` 的各个分支）。这部分只有桩件覆盖，需要真机确认。
