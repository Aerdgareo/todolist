# backend/platforms/impl/mobile/android_file_picker.py
"""Android 端文件选择（Storage Access Framework）

背景
----
桌面端的附件选择依赖 pywebview 的 ``create_file_dialog``，而 Android 版使用的是
``pywebview-android``（系统 WebView 外壳），它没有实现文件对话框；WebView 本身
也不会触发 ``<input type="file">`` 的原生选择流程（需要宿主实现
``WebChromeClient.onShowFileChooser``）。

因此 Android 上「上传文件」必须自己走系统选择器：

1. 用 ``Intent.ACTION_OPEN_DOCUMENT`` 拉起系统文件选择器（SAF）。
   选择 SAF 而不是 ``ACTION_GET_CONTENT`` 或直接读 ``/sdcard``，是因为 SAF
   由系统代管文件访问，**不需要任何存储权限**，也能规避 Android 11+ 的分区存储
   限制（这也是本应用目前被迫申请 ``MANAGE_EXTERNAL_STORAGE`` 的原因之一）。
2. 通过 ``ContentResolver`` 查询真实的显示名与大小，并把内容复制到应用缓存目录，
   得到一个普通文件路径。
3. 之后完全复用桌面端链路：``AttachmentService.save_file`` 再把缓存文件复制进
   附件存储目录，数据库只记录相对路径。

即：本模块只负责「把 content:// 变成磁盘上的临时文件」，不改变附件的存储模型。
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.utils.api_errors import (
    CancelledError,
    PermissionDeniedError,
    StorageError,
)
from backend.utils.logger import LogManager

# 请求码：任意值，只要与其它 startActivityForResult 调用不冲突即可
REQUEST_CODE_PICK_FILES = 0x5A11
# 复制时的分块大小（仅在缺少 java.nio.file.Files 的低版本系统上使用）
_COPY_CHUNK_SIZE = 256 * 1024
# 缓存目录名（相对于 App cacheDir）
_CACHE_SUBDIR = 'picked_files'
# 缓存文件保留时长：超过该时长的临时文件会在下次选择时清理
_CACHE_TTL_SECONDS = 2 * 24 * 3600

_FAILED_PICK_MESSAGE = '当前设备无法唤起系统文件选择器'


class AndroidFilePicker(LogManager):
    """基于 SAF 的文件选择器（仅 Android 可用）"""

    # ==================== 对外入口 ====================

    def pick_files(self, timeout: float = 180.0) -> List[Dict[str, Any]]:
        """拉起系统文件选择器，返回选中文件的信息列表

        Returns:
            [{'path': 本地缓存文件绝对路径, 'name': 显示名,
              'size': 字节数, 'isImage': 是否图片}, ...]

        Raises:
            CancelledError: 用户取消选择
            PermissionDeniedError: 运行环境不支持（非 Android / 缺少 jnius）
            StorageError: 复制文件失败
            TimeoutError: 等待选择结果超时
        """
        jnius = self._load_jnius()
        autoclass = jnius['autoclass']
        activity_obj = self._get_activity()

        Intent = autoclass('android.content.Intent')
        state: Dict[str, Any] = {}
        done = threading.Event()

        def _on_activity_result(request_code: int, result_code: int, intent: Any) -> None:
            # 其它 startActivityForResult 的结果也会进到这里，按请求码过滤
            if request_code != REQUEST_CODE_PICK_FILES:
                return
            state['result_code'] = result_code
            state['data'] = intent
            done.set()

        from android import activity as android_activity  # type: ignore

        android_activity.bind(on_activity_result=_on_activity_result)
        try:
            intent = Intent(Intent.ACTION_OPEN_DOCUMENT)
            intent.addCategory(Intent.CATEGORY_OPENABLE)
            intent.setType('*/*')
            intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, True)
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)

            def _launch() -> None:
                try:
                    activity_obj.startActivityForResult(intent, REQUEST_CODE_PICK_FILES)
                except Exception as exc:  # noqa: BLE001 - 交由调用方转成 API 错误
                    state['error'] = exc
                    done.set()

            # startActivityForResult 要求在主线程调用，js api 回调线程不是主线程
            self._run_on_ui_thread(_launch)

            if not done.wait(timeout):
                raise TimeoutError('等待文件选择结果超时')
        finally:
            try:
                android_activity.unbind(on_activity_result=_on_activity_result)
            except Exception:  # noqa: BLE001 - 解绑失败不应覆盖原始异常
                self.get_logger.warning('解绑 Activity 结果监听失败', exc_info=True)

        if state.get('error') is not None:
            self.get_logger.error(f'拉起文件选择器失败: {state["error"]}')
            raise PermissionDeniedError(_FAILED_PICK_MESSAGE)

        # Activity.RESULT_OK == -1，RESULT_CANCELED == 0
        if state.get('result_code') != -1:
            raise CancelledError('用户取消了文件选择')

        uris = self._collect_uris(state.get('data'))
        if not uris:
            raise CancelledError('用户取消了文件选择')

        self._cleanup_cache(activity_obj)
        return [self._copy_uri(activity_obj, uri, autoclass, jnius['jarray']) for uri in uris]

    # ==================== 环境准备 ====================

    @staticmethod
    def _load_jnius() -> Dict[str, Any]:
        try:
            from jnius import autoclass, jarray  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise PermissionDeniedError('当前运行环境缺少 jnius，无法调用系统文件选择器') from exc
        return {'autoclass': autoclass, 'jarray': jarray}

    @staticmethod
    def _get_activity() -> Any:
        from jnius import autoclass  # type: ignore

        try:
            activity_obj = autoclass('org.kivy.android.PythonActivity').mActivity
        except Exception as exc:  # noqa: BLE001
            raise PermissionDeniedError(_FAILED_PICK_MESSAGE) from exc
        if activity_obj is None:
            raise PermissionDeniedError(_FAILED_PICK_MESSAGE)
        return activity_obj

    @staticmethod
    def _run_on_ui_thread(func: Any) -> None:
        """在主线程执行：优先用 p4a 的 run_on_ui_thread，退化为直接调用"""
        try:
            from android.runnable import run_on_ui_thread  # type: ignore
        except Exception:  # noqa: BLE001
            func()
            return
        run_on_ui_thread(func)()

    # ==================== 结果解析 ====================

    @staticmethod
    def _collect_uris(data: Any) -> List[Any]:
        """从返回的 Intent 中取出全部 URI（兼容单选与多选）"""
        uris: List[Any] = []
        if data is None:
            return uris

        try:
            clip = data.getClipData()
        except Exception:  # noqa: BLE001
            clip = None

        if clip is not None:
            try:
                for index in range(clip.getItemCount()):
                    item = clip.getItemAt(index)
                    if item is None:
                        continue
                    uri = item.getUri()
                    if uri is not None:
                        uris.append(uri)
            except Exception:  # noqa: BLE001
                uris = []

        if not uris:
            try:
                uri = data.getData()
            except Exception:  # noqa: BLE001
                uri = None
            if uri is not None:
                uris.append(uri)
        return uris

    def _query_metadata(self, resolver: Any, uri: Any, autoclass: Any) -> tuple:
        """查询文件的显示名与大小；查询失败时退化为 URI 末段与 0"""
        name: Optional[str] = None
        size = 0
        OpenableColumns = autoclass('android.provider.OpenableColumns')
        cursor = None
        try:
            cursor = resolver.query(uri, None, None, None, None)
            if cursor is not None and cursor.moveToFirst():
                name_index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if name_index >= 0 and not cursor.isNull(name_index):
                    name = cursor.getString(name_index)
                size_index = cursor.getColumnIndex(OpenableColumns.SIZE)
                if size_index >= 0 and not cursor.isNull(size_index):
                    size = int(cursor.getLong(size_index))
        except Exception as exc:  # noqa: BLE001 - 元数据缺失不阻断上传
            self.get_logger.warning(f'读取文件元数据失败，将使用兜底值: {exc}')
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:  # noqa: BLE001
                    pass

        if not name:
            # 兜底：content://com.android.providers.media.documents/document/image%3A12
            raw = str(uri)
            tail = raw.rsplit('/', 1)[-1].rsplit(':', 1)[-1]
            name = tail if tail and tail != raw else 'attachment'
        return name, size

    # ==================== 复制到缓存 ====================

    def _cache_dir(self, activity_obj: Any) -> Path:
        cache_root = Path(str(activity_obj.getCacheDir().getAbsolutePath()))
        target = cache_root / _CACHE_SUBDIR
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _cleanup_cache(self, activity_obj: Any) -> None:
        """清理上一次选择留下的临时文件（保存任务后原缓存文件已无用）"""
        try:
            directory = self._cache_dir(activity_obj)
        except Exception:  # noqa: BLE001
            return
        deadline = time.time() - _CACHE_TTL_SECONDS
        for entry in directory.iterdir():
            try:
                if entry.is_file() and entry.stat().st_mtime < deadline:
                    entry.unlink()
            except OSError:
                continue

    def _copy_uri(self, activity_obj: Any, uri: Any, autoclass: Any, jarray: Any) -> Dict[str, Any]:
        """把 content:// 内容复制到缓存目录，返回可直接交给 AttachmentService 的路径"""
        resolver = activity_obj.getContentResolver()
        name, reported_size = self._query_metadata(resolver, uri, autoclass)
        safe_name = self._sanitize(name)
        dest = self._cache_dir(activity_obj) / f'{uuid.uuid4().hex[:8]}_{safe_name}'

        stream = resolver.openInputStream(uri)
        if stream is None:
            raise StorageError(f'无法读取所选文件: {name}')

        try:
            written = self._copy_stream(stream, dest, autoclass, jarray, name)
        except (StorageError, PermissionDeniedError):
            raise
        except Exception as exc:  # noqa: BLE001
            self.get_logger.error(f'复制所选文件失败: {name}, 错误: {exc}', exc_info=True)
            raise StorageError(f'复制文件失败: {name}') from exc
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

        from backend.features.attachment.attachment_service import AttachmentService

        return {
            'path': str(dest),
            'name': name,
            'size': written or reported_size,
            'isImage': AttachmentService.is_image(name),
        }

    def _copy_stream(self, stream: Any, dest: Path, autoclass: Any, jarray: Any, name: str) -> int:
        """把 InputStream 写入目标文件，返回写入字节数

        优先使用 ``java.nio.file.Files.copy``（一次调用完成，性能最好），
        仅在没有该 API 的低版本系统（Android 8.0 以下）上退化为分块读写。
        """
        try:
            Files = autoclass('java.nio.file.Files')
            Paths = autoclass('java.nio.file.Paths')
            StandardCopyOption = autoclass('java.nio.file.StandardCopyOption')
            Files.copy(stream, Paths.get(str(dest)), StandardCopyOption.REPLACE_EXISTING)
            return dest.stat().st_size if dest.exists() else 0
        except Exception as exc:  # noqa: BLE001 - 低版本系统没有 java.nio.file
            self.get_logger.info(f'java.nio.file 不可用，改为分块复制: {exc}')

        written = 0
        buffer = jarray('b')(_COPY_CHUNK_SIZE)
        with open(dest, 'wb') as handle:
            while True:
                read_count = stream.read(buffer)
                if read_count is None or read_count <= 0:
                    break
                # jarray('b') 是有符号字节，转成 bytes 时需要还原无符号值
                handle.write(bytes(value & 0xFF for value in buffer[:read_count]))
                written += int(read_count)
        return written

    @staticmethod
    def _sanitize(name: str) -> str:
        from backend.features.attachment.attachment_service import AttachmentService

        return AttachmentService._sanitize_filename(name)


_picker: Optional[AndroidFilePicker] = None


def get_android_file_picker() -> AndroidFilePicker:
    global _picker
    if _picker is None:
        _picker = AndroidFilePicker()
    return _picker
