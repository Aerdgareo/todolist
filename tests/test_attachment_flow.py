"""附件链路集成测试（本地文件，不依赖 Android 设备）

覆盖三件在「移动端支持上传附件」改造中被依赖的行为：
1. 新增的图片预览接口能返回 data URL
2. 编辑任务时只回传 {id, name, url}，附件记录与实体文件都不丢失
   （这正是此前移动端被迫禁止编辑带附件任务的原因）
3. 附件数量超限时给出明确的校验错误

运行：
    python tests/test_attachment_flow.py
"""
from __future__ import annotations

import os
import struct
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 兼容两种目录布局：本工作副本（项目在 src/ 下）与仓库根目录（项目即根）
SRC = ROOT / 'src' if (ROOT / 'src' / 'backend').is_dir() else ROOT
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / 'backend'))

from backend.utils.logger import LogManager  # noqa: E402
from backend.database.todo_database import TodoDatabase  # noqa: E402
from backend.features.attachment.attachment_service import (  # noqa: E402
    AttachmentService,
    get_attachment_service,
)
from backend.api.mixins.attachment_api_mixin import AttachmentApiMixin  # noqa: E402

WORK_DIR = Path(tempfile.mkdtemp(prefix='todo_attach_'))
os.chdir(WORK_DIR)

# 应用的数据根目录由平台层按代码目录推导（<code dir>/todolist），与 cwd 无关。
# 测试结束后清理掉本次运行产生的目录，避免把运行时产物留在仓库里。
_STORAGE_ROOT = SRC / 'todolist'
_LOG_DIR = SRC / 'logs'
_STORAGE_ROOT_PREEXISTED = _STORAGE_ROOT.exists()
_LOG_DIR_PREEXISTED = _LOG_DIR.exists()


def make_png(path: Path, size: int = 32) -> Path:
    """生成一张最小合法 PNG（避免依赖 Pillow）"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF))

    raw = b''.join(b'\x00' + b'\xff\x00\x00' * size for _ in range(size))
    png = (b'\x89PNG\r\n\x1a\n'
           + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(raw))
           + chunk(b'IEND', b''))
    path.write_bytes(png)
    return path


class Harness(AttachmentApiMixin, LogManager):
    """只装配附件相关能力的轻量 API 宿主"""

    def __init__(self, is_android: bool = False) -> None:
        super().__init__()
        self.db = TodoDatabase()
        self.is_android = is_android


def case_preview(api: Harness, task_id: str) -> str:
    png = make_png(WORK_DIR / 'preview.png')
    saved = get_attachment_service().save_file(str(png))
    att = api.db.add_attachment(task_id, {
        'type': 'file',
        'name': saved['name'],
        'filePath': saved['relativePath'],
        'size': saved['size'],
        'mimeType': saved['mimeType'],
        'isImage': saved['isImage'],
    })
    response = api.get_attachment_preview(att['id'])
    assert response.get('success') is not False, response
    result = response['data']
    assert result['dataUrl'].startswith('data:image/png;base64,'), result['dataUrl'][:40]
    assert result['size'] == png.stat().st_size
    print(f'PASS 图片预览接口返回 data URL（{result["size"]} 字节）')
    return att['id']


def case_preserve_on_edit(api: Harness, task_id: str, att_id: str) -> None:
    before = api.db.get_task_attachments(task_id)
    assert len(before) == 1, before
    relative = before[0]['filePath']

    # 模拟移动端编辑：附件原样回传 id / name / url，不做任何增删
    api._sync_task_attachments(task_id, [{
        'id': att_id,
        'type': 'file',
        'name': before[0]['name'],
        'url': None,
    }])

    after = api.db.get_task_attachments(task_id)
    assert len(after) == 1, f'编辑后附件被误删: {after}'
    assert after[0]['id'] == att_id
    on_disk = AttachmentService().resolve_path(relative)
    assert on_disk.exists(), '实体文件被误删'
    print('PASS 编辑任务（仅回传 id）后附件记录与实体文件均保留')


def case_count_limit(api: Harness, task_id: str) -> None:
    from backend.utils.api_errors import ValidationError

    try:
        api._validate_attachment_count([{'id': str(i)} for i in range(6)])
    except ValidationError as exc:
        print(f'PASS 超限校验生效: {exc}')
        return
    raise AssertionError('附件数量超限未被拦截')


def main() -> None:
    api = Harness()
    task = api.db.add_task({'title': '附件链路测试'})
    task_id = task['id']
    att_id = case_preview(api, task_id)
    case_preserve_on_edit(api, task_id, att_id)
    case_count_limit(api, task_id)
    print('\n全部用例通过')


def _cleanup() -> None:
    import shutil

    if not _STORAGE_ROOT_PREEXISTED:
        shutil.rmtree(_STORAGE_ROOT, ignore_errors=True)
    if not _LOG_DIR_PREEXISTED:
        shutil.rmtree(_LOG_DIR, ignore_errors=True)
    shutil.rmtree(WORK_DIR, ignore_errors=True)


if __name__ == '__main__':
    try:
        main()
    finally:
        _cleanup()
