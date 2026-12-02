"""Android 文件选择器的离线单元测试

用桩件模拟 jnius / android 模块，覆盖三条最关键的路径：
1. 用户取消 → CancelledError（而不是 undefined 报错）
2. 单选成功 → 复制到缓存目录，返回正确的大小与图片标记
3. 多选成功 → 逐个复制，数量与顺序正确

运行：
    python tests/test_android_file_picker.py
"""
from __future__ import annotations

import os
import sys
import types
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 兼容两种目录布局：本工作副本（项目在 src/ 下）与仓库根目录（项目即根）
SRC = ROOT / 'src' if (ROOT / 'src' / 'backend').is_dir() else ROOT
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / 'backend'))

from backend.utils.api_errors import CancelledError  # noqa: E402


# ==================== Java 桩件 ====================

class FakeArray(list):
    """模拟 jarray('b')：切片返回有符号字节，与 pyjnius 行为一致"""

    def __getitem__(self, item):
        return list.__getitem__(self, item)


def _to_signed(data: bytes) -> list:
    return [b - 256 if b > 127 else b for b in data]


class FakeInputStream:
    def __init__(self, payload: bytes, chunk: int = 7):
        self._payload = payload
        self._pos = 0
        self._chunk = chunk
        self.closed = False

    def read(self, buffer) -> int:
        if self._pos >= len(self._payload):
            return -1
        size = min(self._chunk, len(self._payload) - self._pos)
        block = self._payload[self._pos:self._pos + size]
        for index, value in enumerate(block):
            buffer[index] = value - 256 if value > 127 else value
        self._pos += size
        return size

    def close(self) -> None:
        self.closed = True


class FakeCursor:
    def __init__(self, name: str, size: int):
        self._values = {'_display_name': name, '_size': size}
        self._moved = False

    def moveToFirst(self) -> bool:
        self._moved = True
        return True

    def getColumnIndex(self, column: str) -> int:
        return {'_display_name': 0, '_size': 1}.get(column, -1)

    def isNull(self, index: int) -> bool:
        return False

    def getString(self, index: int) -> str:
        return list(self._values.values())[0]

    def getLong(self, index: int) -> int:
        return list(self._values.values())[1]

    def close(self) -> None:
        pass


class FakeUri:
    def __init__(self, label: str):
        self._label = label

    def __str__(self) -> str:
        return f'content://com.android.providers.media.documents/document/{self._label}'


class FakeClipItem:
    def __init__(self, uri):
        self._uri = uri

    def getUri(self):
        return self._uri


class FakeClipData:
    def __init__(self, uris):
        self._uris = uris

    def getItemCount(self):
        return len(self._uris)

    def getItemAt(self, index):
        return FakeClipItem(self._uris[index])


class FakeResultIntent:
    def __init__(self, uris=None, multiple=False):
        self._uris = uris or []
        self._multiple = multiple

    def getClipData(self):
        return FakeClipData(self._uris) if self._multiple else None

    def getData(self):
        return self._uris[0] if self._uris else None


class FakeResolver:
    def __init__(self, payloads):
        self._payloads = payloads

    def query(self, uri, projection, selection, args, order):
        name, data = self._payloads[str(uri)]
        return FakeCursor(name, len(data))

    def openInputStream(self, uri):
        return FakeInputStream(self._payloads[str(uri)][1])


class FakeCacheDir:
    def __init__(self, path):
        self._path = path

    def getAbsolutePath(self):
        return self._path


class FakeActivityInstance:
    def __init__(self, cache_dir: Path, payloads):
        self._cache_dir = cache_dir
        self._resolver = FakeResolver(payloads)
        self.launched = []

    def getCacheDir(self):
        return FakeCacheDir(str(self._cache_dir))

    def getContentResolver(self):
        return self._resolver

    def startActivityForResult(self, intent, request_code):
        self.launched.append(request_code)


class FakeIntentClass:
    ACTION_OPEN_DOCUMENT = 'android.intent.action.OPEN_DOCUMENT'
    CATEGORY_OPENABLE = 'android.intent.category.OPENABLE'
    EXTRA_ALLOW_MULTIPLE = 'android.intent.extra.ALLOW_MULTIPLE'
    FLAG_GRANT_READ_URI_PERMISSION = 1

    def __init__(self, action=None):
        self.action = action
        self.extras = {}
        self.flags = 0
        self.type = None

    def addCategory(self, category):
        self.category = category

    def setType(self, mime):
        self.type = mime

    def putExtra(self, key, value):
        self.extras[key] = value

    def addFlags(self, flag):
        self.flags |= flag


def install_stubs(activity_instance, on_launch=None):
    """注入 jnius / android 桩件，返回可手动触发结果的控制器"""
    python_activity = types.SimpleNamespace(mActivity=activity_instance)

    def autoclass(name):
        if name == 'android.content.Intent':
            return FakeIntentClass
        if name == 'org.kivy.android.PythonActivity':
            return python_activity
        if name == 'android.provider.OpenableColumns':
            return types.SimpleNamespace(DISPLAY_NAME='_display_name', SIZE='_size')
        # 关键：让 java.nio.file 不可用，从而走分块复制分支
        raise RuntimeError(f'stub: {name} unavailable')

    jnius = types.ModuleType('jnius')
    jnius.autoclass = autoclass
    jnius.jarray = lambda signature: (lambda size: FakeArray([0] * size))
    jnius.cast = lambda *_args: _args[0]
    sys.modules['jnius'] = jnius

    controller = {'callback': None, 'session': None}

    class Session:
        def startActivityForResult(self, intent, request_code):
            controller['session'] = {'request_code': request_code, 'intent': intent}
            if on_launch:
                on_launch(controller)

    real_activity = activity_instance
    # 真实 Activity 的 startActivityForResult 由 Session 代为记录
    activity_instance.startActivityForResult = Session().startActivityForResult

    def bind(**kwargs):
        controller['callback'] = kwargs.get('on_activity_result')

    def unbind(**kwargs):
        controller['callback'] = None

    android_module = types.ModuleType('android')
    android_module.__path__ = []
    android_module.activity = types.SimpleNamespace(bind=bind, unbind=unbind)
    sys.modules['android'] = android_module

    runnable = types.ModuleType('android.runnable')
    runnable.run_on_ui_thread = lambda func: (lambda *a, **kw: func(*a, **kw))
    sys.modules['android.runnable'] = runnable

    return controller, real_activity


# ==================== 用例 ====================

def case_cancel(tmp_dir: Path) -> None:
    from backend.platforms.impl.mobile.android_file_picker import get_android_file_picker

    activity = FakeActivityInstance(tmp_dir, {})
    controller, _ = install_stubs(activity, on_launch=lambda ctl: ctl['callback'](
        ctl['session']['request_code'], 0, None))

    try:
        get_android_file_picker().pick_files(timeout=5)
    except CancelledError:
        print('PASS 取消选择 -> CancelledError')
        return
    raise AssertionError('取消选择未抛出 CancelledError')


def case_single(tmp_dir: Path) -> None:
    from backend.platforms.impl.mobile.android_file_picker import AndroidFilePicker

    payload = bytes(range(256)) * 3
    uri = FakeUri('image%3A42')
    activity = FakeActivityInstance(tmp_dir, {str(uri): ('照片 1.jpg', payload)})

    def on_launch(ctl):
        ctl['callback'](ctl['session']['request_code'], -1,
                        FakeResultIntent([uri], multiple=False))

    install_stubs(activity, on_launch=on_launch)
    result = AndroidFilePicker().pick_files(timeout=5)

    assert len(result) == 1, result
    item = result[0]
    assert item['name'] == '照片 1.jpg', item
    assert item['size'] == len(payload), item
    assert item['isImage'] is True, item
    copied = Path(item['path']).read_bytes()
    assert copied == payload, '复制内容与源文件不一致'
    print(f'PASS 单文件：{item["name"]} {item["size"]} 字节，内容逐字节一致')


def case_multiple(tmp_dir: Path) -> None:
    from backend.platforms.impl.mobile.android_file_picker import AndroidFilePicker

    payloads = {
        str(FakeUri('a%3A1')): ('a.txt', b'hello a' * 10),
        str(FakeUri('b%3A2')): ('b.bin', bytes([0, 255, 128, 1]) * 50),
    }
    activity = FakeActivityInstance(tmp_dir, payloads)

    def on_launch(ctl):
        ctl['callback'](ctl['session']['request_code'], -1,
                        FakeResultIntent([FakeUri('a%3A1'), FakeUri('b%3A2')], multiple=True))

    install_stubs(activity, on_launch=on_launch)
    result = AndroidFilePicker().pick_files(timeout=5)

    assert len(result) == 2, result
    names = [item['name'] for item in result]
    assert names == ['a.txt', 'b.bin'], names
    assert Path(result[0]['path']).read_bytes() == payloads[str(FakeUri('a%3A1'))][1]
    assert Path(result[1]['path']).read_bytes() == payloads[str(FakeUri('b%3A2'))][1]
    assert result[1]['isImage'] is False
    print('PASS 多文件：顺序、内容、图片标记均正确')


def main() -> None:
    base = Path(os.environ.get('TEMP', '.')) / f'picker_test_{uuid.uuid4().hex[:8]}'
    cases = (case_cancel, case_single, case_multiple)
    for case in cases:
        case_dir = base / case.__name__
        case_dir.mkdir(parents=True, exist_ok=True)
        case(case_dir)
    print('\n全部用例通过')


if __name__ == '__main__':
    main()
