# backend/api/mixins/utility_api_mixin.py
from typing import Any, Dict, List, Optional
from backend.config import APP_VERSION
from backend.utils.response_wrapper import api_handler

class UtilityApiMixin:
    """工具方法 Mixin"""

    @api_handler
    def check_calendar_permission(self) -> Dict[str, bool]:
        """检查（必要时申请）日历权限

        返回 granted（当前是否已授权）与 requested（本次是否发起过系统授权弹窗），
        前端据此决定是否需要引导用户去系统设置开启。
        """
        return self.service.check_calendar_permission()

    @api_handler
    def get_platform_info(self) -> Dict[str, Any]:
        """获取运行平台信息与能力矩阵

        attachment 描述当前平台对附件能力的支持程度，前端据此决定按钮是否可用：
        - file        选择本地文件上传（Android 走 SAF，桌面端走系统对话框）
        - link        添加在线链接
        - folder      关联本地文件夹（Android 无稳定绝对路径语义，不支持）
        - open_local  用系统默认程序打开本地文件（Android 无此能力，图片改为内联预览）
        """
        is_mobile = bool(getattr(self, 'is_android', False))
        return {
            'is_mobile': is_mobile,
            'platform': 'android' if is_mobile else 'desktop',
            'version': APP_VERSION,
            'attachment': {
                'file': True,
                'link': True,
                'folder': not is_mobile,
                'open_local': not is_mobile,
            },
        }

    @api_handler
    def log(self, level: str, message: str, source: str = 'frontend') -> None:
        """从前端记录日志

        Args:
            level: 日志级别（debug, info, warning, error, critical）
            message: 日志消息
            source: 日志来源
        """
        log = self.service.frontend_logger()
        level_map = {
            'debug': log.debug,
            'info': log.info,
            'warning': log.warning,
            'error': log.error,
            'critical': log.critical
        }

        log_func = level_map.get(level.lower(), log.info)
        log_func(f"[{source}] {message}")

    @api_handler
    def open_in_browser(self, url: str) -> None:
        import webbrowser
        webbrowser.open(url)

    @api_handler
    def export_tasks_excel(self, priority: Optional[str] = None, status: Optional[str] = None,
                           year: Optional[int] = None, month: Optional[int] = None,
                           category_id: Optional[str] = None,
                           tag_ids: Optional[List[str]] = None) -> None:
        self.service.export_tasks_excel(self.db, priority, status, year, month, category_id, tag_ids)