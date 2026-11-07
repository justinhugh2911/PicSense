"""
媒体预览管理器 - 处理所有媒体文件预览功能
职责：图片/视频加载、显示、大图预览、视频播放
"""
import os
import logging
from contextlib import ExitStack, closing

from infra import platform_utils
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout, QMessageBox, QApplication
from PySide6.QtGui import QPixmap
from PySide6.QtCore import Qt, QUrl

logger = logging.getLogger(__name__)

# ✅ Qt Multimedia 是可选组件（Linux 上常见缺少 gstreamer 后端）。
# 导入失败时不能让整个预览模块不可用，改为运行时优雅降级到系统播放器。
try:
    from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
    from PySide6.QtMultimediaWidgets import QVideoWidget
    _MULTIMEDIA_AVAILABLE = True
    _MULTIMEDIA_ERROR = ""
except Exception as _multimedia_exc:  # noqa: BLE001 - 缺少后端只降级，不抛出
    QMediaPlayer = None
    QAudioOutput = None
    QVideoWidget = None
    _MULTIMEDIA_AVAILABLE = False
    _MULTIMEDIA_ERROR = str(_multimedia_exc)
    logger.warning(f"Qt Multimedia 不可用，视频预览将降级为系统播放器: {_multimedia_exc}")

# ✅ 超大图解码阈值：像素数超过该值先 draft() 降采样再解码，
#    避免"打开一张巨图就假死"（draft 仅对 JPEG 生效，其它格式无副作用）
_MAX_DECODE_PIXELS = 50_000_000  # 50MP

# ✅ 粗预览缩略图目标尺寸
_THUMBNAIL_MAX_SIZE = (400, 300)

# ✅ 视频后端探测/占位符兜底超时（毫秒），绝不阻塞 GUI 线程
_VIDEO_PROBE_TIMEOUT_MS = 2000

# ✅ 降级提示文案（统一口径，便于日志与用户提示一致）
_VIDEO_BACKEND_MISSING_TEXT = "⚠️ 当前系统缺少视频播放组件\n可点击此处用系统播放器打开"


class ImagePreviewManager:
    """媒体预览管理器（支持图片和视频）"""
    
    def __init__(self, parent_widget):
        """
        初始化预览管理器
        
        参数:
            parent_widget: 父窗口部件
        """
        self.parent = parent_widget
        self._large_preview_dialog = None
        self._media_player = None  # ✅ 统一的媒体播放器（粗预览和中等窗口共用）
        self._media_audio_output = None  # ✅ 音频输出（防止垃圾回收）
        self._fullscreen_media_player = None  # ✅ 全屏预览的独立播放器
        self._fullscreen_audio_output = None  # ✅ 全屏预览的独立音频输出
        self._preview_players = []  # ✅ 预览播放器列表（小图，已废弃，保留兼容）
        self._stacked_widget = None  # ✅ 堆叠窗口部件
        self._image_label = None  # ✅ 图片标签
        self._video_widget = None  # ✅ 粗预览的视频部件
        self._medium_preview_dialog = None  # ✅ 中等预览窗口（点击粗预览时弹出）
        self._current_playing_file = None  # ✅ 当前播放文件（__init__ 里初始化，避免 AttributeError）
        self._thumbnail_probe_player = None  # ✅ 视频首帧探测用的临时播放器（用完即释放）
        
        # ✅ 保存粗预览状态（用于全屏预览时暂停/恢复）
        self._rough_preview_state = {
            'current_file': None,  # 当前粗预览的文件路径
            'is_video_playing': False,  # 是否正在播放视频
            'player_position': 0,  # 视频播放位置（毫秒）
        }
        
        # ✅ 防止重复打开系统应用（防抖）
        self._system_app_opening = False  # 是否正在打开系统应用
        self._last_opened_file = None  # 上次打开的文件
    
    def _set_widget_text(self, widget, text: str):
        """设置控件文本（适配QLabel和QGraphicsView）"""
        from PySide6.QtWidgets import QGraphicsView
        
        # ✅ 检查widget是否仍然有效
        if not widget or not hasattr(widget, 'isVisible'):
            logger.debug(f"Widget已失效，跳过文本设置: {text}")
            return
        
        try:
            if isinstance(widget, QLabel):
                widget.clear()
                widget.setText(text)
            elif isinstance(widget, QGraphicsView):
                scene = widget.scene()
                if scene:
                    scene.clear()
                    scene.addText(text)
        except RuntimeError as e:
            # ✅ C++对象已被删除，静默忽略
            logger.debug(f"Widget已被删除，无法设置文本: {e}")
        except Exception as e:
            logger.debug(f"设置widget文本失败: {e}")
    
    def _find_main_window(self):
        """
        沿父链向上查找带状态栏的主窗口
        
        返回:
            带 statusBar() 的窗口对象，找不到返回 None
        """
        window = self.parent
        depth = 0
        # ✅ 加深度上限，避免异常父子关系导致死循环
        while window and not hasattr(window, 'statusBar') and depth < 32:
            window = window.parent() if hasattr(window, 'parent') else None
            depth += 1
        if window is not None and hasattr(window, 'statusBar'):
            return window
        return None
    
    def _notify_user(self, text: str) -> None:
        """
        给用户一条可读提示
        
        ✅ 优先写到状态栏（不阻塞、不弹模态框）；找不到状态栏时只记日志
        """
        logger.warning(text)
        try:
            main_window = self._find_main_window()
            if main_window is not None:
                main_window.statusBar().showMessage(text, 5000)
        except Exception as e:
            logger.debug(f"状态栏提示失败: {e}")
    
    @staticmethod
    def _teardown_player(player, label: str = "媒体播放器") -> None:
        """
        安全地停用一个 QMediaPlayer 并交给 Qt 删除
        
        ✅ 顺序：断开信号（防止异步回调重播）→ stop() → setSource(QUrl())
        → 断开音视频输出 → deleteLater()
        """
        if player is None:
            return
        # ✅ 先断开信号，避免异步回调
        try:
            player.mediaStatusChanged.disconnect()
        except Exception:
            pass  # 可能没有连接信号
        try:
            player.errorOccurred.disconnect()
        except Exception:
            pass
        try:
            player.stop()
        except Exception as e:
            logger.debug(f"{label} stop() 失败: {e}")
        # ✅ 卸载媒体源，真正释放解码器与文件句柄
        try:
            player.setSource(QUrl())
        except Exception as e:
            logger.debug(f"{label} 卸载媒体源失败: {e}")
        try:
            player.setVideoOutput(None)
        except Exception:
            pass
        try:
            player.setAudioOutput(None)
        except Exception:
            pass
        try:
            player.deleteLater()
        except Exception as e:
            logger.debug(f"{label} deleteLater() 失败: {e}")
    
    def _release_media_player(self) -> None:
        """
        释放粗预览/中等预览共用的媒体播放器
        
        ✅ 切换文件或关闭预览时统一走这里，避免播放器与音频输出泄漏
        """
        player = self._media_player
        self._media_player = None
        self._teardown_player(player, "粗预览播放器")
        
        audio_output = self._media_audio_output
        self._media_audio_output = None
        if audio_output is not None:
            try:
                audio_output.setMuted(True)  # ✅ 先静音再删除
            except Exception:
                pass
            try:
                audio_output.deleteLater()
            except Exception as e:
                logger.debug(f"音频输出 deleteLater() 失败: {e}")
        
        self._current_playing_file = None
    
    def _cleanup_preview_players(self):
        """清理所有预览播放器（切换文件时调用）"""
        for item in self._preview_players:
            try:
                if len(item) == 4:
                    player, video_widget, _, audio_output = item
                    # 停止播放
                    player.stop()
                    player.deleteLater()
                    audio_output.deleteLater()
                else:
                    # 旧格式兼容
                    player, video_widget, _ = item
                    player.stop()
                    player.deleteLater()
            except Exception as e:
                logger.debug(f"清理播放器时出错: {e}")
        self._preview_players.clear()
    
    def shutdown(self) -> None:
        """
        进程退出前释放所有多媒体资源（主窗口 closeEvent 收尾时调用）。

        为什么必须有这一步：小/中预览用的 ``QMediaPlayer`` 和 ``QAudioOutput``
        会一直占着内核解码器与音频设备。只关大图窗口的话，它们要到 Qt 析构
        时才释放 —— 而那一步可能等 DirectShow / MediaFoundation 线程收尾，
        用户看到的就是“点了关闭窗口还在、变成未响应”。

        这里把所有播放器显式拆掉，并且**失败也继续**（退出流程不允许被卡住）。
        """
        for label, action in (
            ("大图预览", self.close_large_preview),
            ("预览播放器列表", self._cleanup_preview_players),
            ("粗预览播放器", self._release_media_player),
        ):
            try:
                action()
            except Exception:  # noqa: BLE001 - 退出流程不能被单个播放器卡住
                logger.debug("%s 释放失败", label, exc_info=True)

        # 全屏那对播放器/音频输出（正常应由 close_large_preview 处理，这里兜底）
        for attr, label in (("_fullscreen_media_player", "全屏播放器"),
                            ("_fullscreen_audio_output", "全屏音频输出")):
            obj = getattr(self, attr, None)
            setattr(self, attr, None)
            if obj is None:
                continue
            try:
                if label.endswith("播放器"):
                    self._teardown_player(obj, label)
                else:
                    obj.setMuted(True)
                    obj.deleteLater()
            except Exception:  # noqa: BLE001
                logger.debug("%s 释放失败", label, exc_info=True)

        self._current_playing_file = None
        logger.info("预览资源已全部释放")

    def _update_status_bar(self, file_path: str):
        """
        更新状态栏显示文件名
        
        参数:
            file_path: 文件路径
        """
        try:
            # 获取主窗口
            main_window = self._find_main_window()
            
            if main_window is not None:
                filename = os.path.basename(file_path)
                file_size = os.path.getsize(file_path)
                
                # 格式化文件大小
                if file_size < 1024:
                    size_str = f"{file_size} B"
                elif file_size < 1024 * 1024:
                    size_str = f"{file_size / 1024:.1f} KB"
                else:
                    size_str = f"{file_size / (1024 * 1024):.1f} MB"
                
                # ✅ 显示在状态栏
                main_window.statusBar().showMessage(f"📄 {filename} | 📦 {size_str}")
        except Exception as e:
            logger.debug(f"更新状态栏失败: {e}")
    
    def _ensure_stacked_widget(self, preview_widget):
        """
        确保堆叠窗口部件已创建
        ✅ 优化：如果外部已经提供了现成的 stacked_widget（如来自 UI 文件），则直接使用
        
        参数:
            preview_widget: 原始预览控件
            
        返回:
            (stacked_widget, image_label, video_widget)
        """
        from PySide6.QtWidgets import QStackedWidget, QLabel, QSizePolicy
        # ✅ QVideoWidget 来自可选组件 QtMultimediaWidgets，缺失时为 None
        
        # ✅ 如果已经创建或外部已注入，直接返回
        if self._stacked_widget is not None:
            # 确保内部引用也指向正确的子控件
            if self._image_label is None and self._stacked_widget.count() > 0:
                # 尝试从现有的 stacked_widget 中获取已有的控件
                widget_at_0 = self._stacked_widget.widget(0)
                if isinstance(widget_at_0, QLabel):
                    self._image_label = widget_at_0
                else:
                    # 如果第一页不是 QLabel，创建一个并替换
                    self._image_label = QLabel()
                    self._image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    self._image_label.setStyleSheet("background-color: #2b2b2b;")
                    self._stacked_widget.insertWidget(0, self._image_label)
                    self._stacked_widget.setCurrentIndex(0)
                    
            # ✅ 缺少 Qt Multimedia 时没有视频部件，也就不需要补建视频页
            if (self._video_widget is None and QVideoWidget is not None
                    and self._stacked_widget.count() > 1):
                widget_at_1 = self._stacked_widget.widget(1)
                if isinstance(widget_at_1, QVideoWidget):
                    self._video_widget = widget_at_1
                else:
                    self._video_widget = QVideoWidget()
                    self._video_widget.setStyleSheet("background-color: black;")
                    self._stacked_widget.insertWidget(1, self._video_widget)
                    
            return self._stacked_widget, self._image_label, self._video_widget
        
        # 下面是旧逻辑：如果没有现成的，才手动创建
        # 获取父容器和布局
        parent_layout = preview_widget.parentWidget()
        if not parent_layout or not hasattr(parent_layout, 'layout'):
            return None, None, None
        
        layout = parent_layout.layout()
        if not layout:
            return None, None, None
        
        # 移除原始控件
        layout.removeWidget(preview_widget)
        preview_widget.deleteLater()
        
        # 创建堆叠窗口部件
        stacked_widget = QStackedWidget()
        stacked_widget.setStyleSheet("background-color: black;")
        
        # ✅ 设置大小策略，让它能够扩展但不超出
        stacked_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        stacked_widget.setMinimumSize(200, 150)  # ✅ 降低最小尺寸
        
        # 创建图片标签页
        image_label = QLabel()
        image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image_label.setStyleSheet("background-color: #2b2b2b;")
        image_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        image_label.setScaledContents(False)
        stacked_widget.addWidget(image_label)
        
        # ✅ 创建视频部件页（缺少 Qt Multimedia 时只保留图片页）
        video_widget = None
        if QVideoWidget is not None:
            video_widget = QVideoWidget()
            video_widget.setStyleSheet("background-color: black;")
            video_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            video_widget.setMinimumSize(200, 150)
            stacked_widget.addWidget(video_widget)
        
        # 添加到布局
        layout.addWidget(stacked_widget)
        
        # 保存引用
        self._stacked_widget = stacked_widget
        self._image_label = image_label
        self._video_widget = video_widget
        
        logger.info(f"QStackedWidget 已手动创建，父容器: {parent_layout.__class__.__name__}")
        return stacked_widget, image_label, video_widget
    
    def display_image_preview(self, file_path: str, preview_widget) -> bool:
        """
        在预览控件中显示图片/视频
        ✅ 视频直接在预览控件中播放
        ✅ 文件名显示在状态栏
        
        参数:
            file_path: 文件路径
            preview_widget: 预览控件（QLabel 或 QGraphicsView）
            
        返回:
            是否成功显示
        """
        # ✅ 切换文件时先关闭全屏预览，防止双播放器同时播放
        self.close_large_preview()
        
        # ✅ 关闭中等预览对话框（如果已打开）
        self._close_medium_preview()
        
        # ✅ 清理旧的播放器
        self._cleanup_preview_players()
        
        # ✅ 规范化路径，处理混合分隔符
        file_path = os.path.normpath(file_path)
        
        if not os.path.exists(file_path):
            logger.warning(f"文件不存在: {file_path}")
            return False
        
        try:
            file_ext = os.path.splitext(file_path)[1].lower()
            
            # ✅ 扩展的视频格式列表
            video_formats = [
                '.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
                '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.m2ts', '.mts',
                '.ts', '.vob', '.rmvb', '.rm'
            ]
            
            # ✅ 扩展的图片格式列表
            image_formats = [
                '.jpg', '.jpeg', '.png', '.tiff', '.tif', '.bmp', '.gif',
                '.webp', '.heic', '.heif', '.svg', '.ico'
            ]
            
            # ✅ 视频文件：直接在预览控件中播放
            if file_ext in video_formats:
                result = self._play_video_in_preview(file_path, preview_widget)
                # ✅ 更新状态栏显示文件名
                self._update_status_bar(file_path)
                return result
            
            # ✅ 图片文件：尝试加载（粗预览模式）
            if file_ext in image_formats:
                try:
                    result = self._display_image_file(file_path, preview_widget, is_full_preview=False)
                    # ✅ 更新状态栏显示文件名
                    self._update_status_bar(file_path)
                    return result
                except Exception as img_error:
                    # ✅ 图片加载失败，可能是损坏的文件，调用系统应用打开
                    logger.warning(f"图片加载失败，尝试系统应用: {file_path}, 错误: {img_error}")
                    self._set_widget_text(preview_widget, f"📄 无法预览\n{os.path.basename(file_path)}")
                    self._open_with_system_app(file_path)
                    return False
            
            # ✅ 未知格式：尝试作为图片加载，失败则调用系统打开（粗预览模式）
            logger.info(f"未知格式 {file_ext}，尝试作为图片加载: {file_path}")
            try:
                result = self._display_image_file(file_path, preview_widget, is_full_preview=False)
                self._update_status_bar(file_path)
                return result
            except Exception as e:
                logger.warning(f"无法作为图片加载，调用系统应用: {e}")
                self._set_widget_text(preview_widget, f"📁 未知格式\n{os.path.basename(file_path)}")
                self._open_with_system_app(file_path)
                return False
            
        except Exception as e:
            logger.error(f"显示预览失败: {e}")
            # ✅ 安全地设置错误信息，避免访问已删除的widget
            try:
                self._set_widget_text(preview_widget, f"加载失败: {str(e)}")
            except:
                pass
            return False
    
    def _play_video_in_preview(self, file_path: str, preview_widget) -> bool:
        """
        在预览控件中直接播放视频（使用堆叠窗口部件）
        ✅ 使用 QVideoWidget 嵌入预览区域
        
        参数:
            file_path: 视频文件路径
            preview_widget: 预览控件（会被替换为 QStackedWidget）
            
        返回:
            是否成功播放
        """
        # ✅ P2：Qt Multimedia 缺失时直接优雅降级，不把异常抛给上层
        if not _MULTIMEDIA_AVAILABLE:
            self._handle_video_backend_missing(file_path, preview_widget, _MULTIMEDIA_ERROR)
            return True
        
        try:
            # ✅ 确保堆叠窗口部件已创建
            stacked_widget, image_label, video_widget = self._ensure_stacked_widget(preview_widget)
            if not stacked_widget:
                logger.warning("无法创建堆叠窗口部件")
                return False
            
            # ✅ 切换到视频页（索引 1）
            stacked_widget.setCurrentIndex(1)
            
            # ✅ 保存粗预览视频部件引用
            self._video_widget = video_widget
            
            # ✅ 清理旧的播放器（停止、卸载媒体源并删除）
            self._cleanup_preview_players()
            self._release_media_player()
            
            # ✅ 创建统一的媒体播放器
            self._media_player = QMediaPlayer()
            
            # ✅ 创建并配置音频输出
            self._media_audio_output = QAudioOutput()
            self._media_audio_output.setVolume(1.0)  # ✅ 音量设为最大
            
            # ✅ 关键：先设置音频输出，再设置视频输出
            self._media_player.setAudioOutput(self._media_audio_output)
            self._media_player.setVideoOutput(video_widget)
            self._media_player.setSource(QUrl.fromLocalFile(file_path))
            
            # ✅ 连接错误信号，便于调试
            self._media_player.errorOccurred.connect(
                lambda error, error_string: logger.error(f"视频播放错误 [{error}]: {error_string}")
            )
            
            # ✅ 连接状态变化信号
            self._media_player.mediaStatusChanged.connect(
                lambda status: logger.info(f"媒体状态变化: {status}")
            )
            
            # 自动播放
            self._media_player.play()
            
            logger.info(f"开始在预览中播放视频: {file_path}")
            logger.info(f"音频音量: {self._media_audio_output.volume()}")
            
            # ✅ 保存当前播放文件
            self._current_playing_file = file_path
            
            # ✅ 保存粗预览状态
            self._rough_preview_state['current_file'] = file_path
            self._rough_preview_state['is_video_playing'] = True
            
            # ✅ 给视频部件添加点击事件，切换到中等预览
            def toggle_medium_preview(event):
                self._toggle_medium_preview(file_path)
            
            video_widget.mousePressEvent = toggle_medium_preview
            
            return True
            
        except Exception as e:
            logger.error(f"在预览中播放视频失败: {e}", exc_info=True)
            # ✅ 降级：释放半成品播放器，提示"缺少视频组件/可点击用系统播放器打开"
            self._release_media_player()
            self._handle_video_backend_missing(file_path, preview_widget, str(e))
            return True
    
    def _display_image_file(self, file_path: str, preview_widget, is_full_preview: bool = False) -> bool:
        """
        显示图片文件（使用堆叠窗口部件）
        
        参数:
            file_path: 文件路径
            preview_widget: 预览控件
            
        返回:
            是否成功显示
        """
        from PIL import Image
        import io
        
        file_ext = os.path.splitext(file_path)[1].lower()
        
        # ✅ 确保堆叠窗口部件已创建
        stacked_widget, image_label, video_widget = self._ensure_stacked_widget(preview_widget)
        if not stacked_widget:
            logger.warning("无法创建堆叠窗口部件")
            return False
        
        # ✅ 停止并清理所有播放器（包括当前的_media_player）
        self._cleanup_preview_players()
        if self._media_player:
            logger.info(f"停止粗预览播放器: {self._current_playing_file}")
        # ✅ 统一释放：断开信号 → stop() → setSource(QUrl()) → 断开输出 → deleteLater()
        self._release_media_player()
        
        # ✅ 切换到图片页（索引 0）
        stacked_widget.setCurrentIndex(0)
        
        # ✅ 使用 PIL 加载，确保所有格式兼容（包括 HEIC）
        # ✅ 用 ExitStack + closing 保证所有 Image 句柄都被关闭（含抛异常路径，
        #    避免 Windows 上文件句柄泄漏导致文件无法删除/重命名）
        with ExitStack() as image_stack:
            try:
                # ✅ 验证图片是否有效（verify 之后必须重新打开才能读像素）
                image_stack.enter_context(closing(Image.open(file_path))).verify()
                # 重新打开（verify后需要重新加载）
                image = image_stack.enter_context(closing(Image.open(file_path)))
            except Exception as e:
                logger.warning(f"PIL 无法加载 {file_path}: {e}")
                # PIL 无法打开，尝试 HEIC 库
                if file_ext in ('.heic', '.heif'):
                    heic_image = self._load_heic_image(file_path)
                    if heic_image is None:
                        raise  # ✅ HEIC也失败，抛出异常
                    image = image_stack.enter_context(closing(heic_image))
                else:
                    # ✅ 其他格式加载失败，抛出异常让上层处理
                    raise
            
            # ✅ P1 保护：超过 50MP 的大图先 draft() 粗降采样再整图解码；
            #    粗预览再缩到 400x300，峰值内存远低于原图
            if not is_full_preview:
                self._apply_decode_draft(image, _THUMBNAIL_MAX_SIZE)
                # --- 粗预览模式：生成低像素缩略图 ---
                # ✅ 先缩放再转 RGB，避免按原图尺寸新建 RGB 背景（多占一份内存）
                image.thumbnail(_THUMBNAIL_MAX_SIZE, Image.Resampling.LANCZOS)
                logger.debug(f"粗预览缩略图生成完成: {image.size}")
            # else: 全览模式保持原始分辨率，由后续 scaled 逻辑处理
            
            # 转换为 RGB（处理 RGBA/P 模式）
            if image.mode in ('RGBA', 'P', 'LA'):
                background = Image.new('RGB', image.size, (255, 255, 255))
                if image.mode == 'P':
                    image = image.convert('RGBA')
                background.paste(image, mask=image.split()[-1] if image.mode == 'RGBA' else None)
                image = background
            elif image.mode != 'RGB':
                image = image.convert('RGB')
            
            # 转换为 QPixmap
            img_byte_array = io.BytesIO()
            image.save(img_byte_array, format='PNG')
            img_byte_array.seek(0)
            pixmap_data = img_byte_array.read()
        
        pixmap = QPixmap()
        if not pixmap.loadFromData(pixmap_data):
            raise Exception("无法转换图片数据")
        
        # ✅ 缩放到标签大小
        label_size = image_label.size()
        if label_size.width() > 0 and label_size.height() > 0:
            scaled_pixmap = pixmap.scaled(
                label_size.width(),
                label_size.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            image_label.setPixmap(scaled_pixmap)
        else:
            image_label.setPixmap(pixmap)
        
        # ✅ 保存粗预览状态
        self._rough_preview_state['current_file'] = file_path
        self._rough_preview_state['is_video_playing'] = False
        
        # ✅ 给图片粗预览添加点击事件：点击弹出全览窗口
        def toggle_image_preview(event):
            filename = os.path.basename(file_path)
            self.show_large_preview(filename, file_path)
        
        image_label.mousePressEvent = toggle_image_preview
        image_label.setCursor(Qt.CursorShape.PointingHandCursor)
        
        return True
    
    def _load_heic_image(self, file_path: str):
        """
        加载 HEIC/HEIF 图片
        ⚠️ 已移除 pyheif 支持，如需 HEIC 支持请安装 pillow-heif
        
        参数:
            file_path: 文件路径
            
        返回:
            PIL Image 对象或 None
        """
        # ✅ 尝试 pillow-heif
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
            from PIL import Image
            # ✅ load() 后 copy()：把像素数据读进内存并关闭文件句柄，
            #    调用方拿到的对象不再持有文件描述符
            with closing(Image.open(file_path)) as image:
                image.load()
                loaded_image = image.copy()
            logger.info(f"使用 pillow-heif 成功加载 HEIC: {file_path}")
            return loaded_image
        except ImportError:
            logger.debug("pillow-heif 未安装")
        except Exception as e:
            logger.warning(f"pillow-heif 加载失败: {e}")
        
        # ✅ 无法加载，返回 None（上层会调用系统应用打开）
        logger.warning(f"无法加载 HEIC 文件（需要安装 pillow-heif）: {file_path}")
        return None
    
    @staticmethod
    def _apply_decode_draft(image, target_size=None) -> None:
        """
        超大图解码前的降采样保护（P1：避免"打开一张巨图就假死"）
        
        只有像素数超过 _MAX_DECODE_PIXELS 才会处理：
        - draft() 仅对 JPEG 有效（其它格式是无副作用的空操作），它让解码器
          直接按 1/2、1/4、1/8 输出，50MP 以上的图内存占用可降到 1/64
        - target_size 为 None 时按屏幕尺寸估算
        
        参数:
            image: PIL Image 对象（必须尚未 load）
            target_size: (宽, 高) 目标尺寸
        """
        try:
            width, height = image.size
            if width * height <= _MAX_DECODE_PIXELS:
                return
            draft = getattr(image, 'draft', None)
            if draft is None:
                return
            if target_size is None:
                target_size = ImagePreviewManager._screen_preview_size(0.9)
            draft('RGB', (max(1, int(target_size[0])), max(1, int(target_size[1]))))
            logger.info(
                f"超大图启用 draft 降采样: 原始 {width}x{height} "
                f"→ 解码后 {image.size}, 目标 {target_size}"
            )
        except Exception as e:
            # ✅ 降采样失败不影响正常加载
            logger.debug(f"draft 降采样失败（继续按原方式解码）: {e}")
    
    @staticmethod
    def _screen_preview_size(ratio: float, fallback=(1920, 1080)):
        """
        按屏幕尺寸比例计算预览尺寸（图片/窗口复用）
        
        参数:
            ratio: 占屏幕的比例，例如 0.9 / 0.8
            fallback: 没有屏幕信息（无头环境）时的基准分辨率
            
        返回:
            (宽, 高)
        """
        try:
            screen = QApplication.primaryScreen()
            if screen is not None:
                geometry = screen.geometry()
                if geometry.width() > 0 and geometry.height() > 0:
                    return int(geometry.width() * ratio), int(geometry.height() * ratio)
        except Exception as e:
            logger.debug(f"获取屏幕尺寸失败，使用默认值: {e}")
        return int(fallback[0] * ratio), int(fallback[1] * ratio)
    
    
    #: 常见中文字体候选（按平台优先级排列，逐个尝试）
    _FONT_CANDIDATES = (
        # Windows
        "msyh.ttc", "simhei.ttf", "simsun.ttc",
        # Linux（Noto / 文泉驿 / 思源）
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/opentype/source-han-sans/SourceHanSans-Regular.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
    )

    @classmethod
    def _load_font(cls, size: int):
        """
        加载一个可显示中文的字体，失败时退回 Pillow 内置字体。

        结果按字号缓存，避免每次绘制占位图都去磁盘找字体。
        """
        cache = cls.__dict__.setdefault("_font_cache", {})
        if size in cache:
            return cache[size]

        from PIL import ImageFont

        for candidate in cls._FONT_CANDIDATES:
            try:
                font = ImageFont.truetype(candidate, size)
                cache[size] = font
                return font
            except (OSError, IOError):
                continue

        logger.debug("未找到可用的中文字体，使用 Pillow 默认字体（占位图中文可能显示为方块）")
        font = ImageFont.load_default()
        cache[size] = font
        return font

    def _create_video_placeholder(self, preview_widget, file_path: str, has_thumbnail: bool = False):
        """
        创建美观的视频占位符（带播放图标和文件名）
        
        参数:
            preview_widget: 预览控件
            file_path: 文件路径
            has_thumbnail: 是否有真实缩略图（未来可扩展）
        """
        from PIL import Image, ImageDraw
        import io
        from PySide6.QtWidgets import QLabel, QGraphicsView
        
        # 获取控件大小
        if isinstance(preview_widget, QLabel):
            width = preview_widget.width()
            height = preview_widget.height()
        elif isinstance(preview_widget, QGraphicsView):
            width = preview_widget.viewport().width()
            height = preview_widget.viewport().height()
        else:
            width, height = 300, 200
        
        # 确保最小尺寸
        width = max(width, 200)
        height = max(height, 150)
        
        # 创建深色背景
        image = Image.new('RGB', (width, height), color=(43, 43, 43))  # #2b2b2b
        draw = ImageDraw.Draw(image)
        
        # 绘制播放按钮（三角形）
        play_size = min(width, height) // 4
        center_x = width // 2
        center_y = height // 2
        
        # 三角形顶点
        triangle_points = [
            (center_x - play_size // 2, center_y - play_size),
            (center_x - play_size // 2, center_y + play_size),
            (center_x + play_size, center_y)
        ]
        
        # 绘制半透明圆形背景
        circle_radius = play_size + 10
        draw.ellipse(
            [center_x - circle_radius, center_y - circle_radius,
             center_x + circle_radius, center_y + circle_radius],
            fill=(74, 158, 255, 100),  # 蓝色半透明
            outline=(74, 158, 255, 200)
        )
        
        # 绘制白色三角形
        draw.polygon(triangle_points, fill=(255, 255, 255))
        
        # 添加文件名（底部）
        filename = os.path.basename(file_path)
        if len(filename) > 30:
            filename = filename[:27] + "..."
        
        # 选择一条中文可用的字体。旧代码写死 Windows 的 simhei.ttf / msyh.ttc，
        # 在 Linux 上必然两次失败后回落到 load_default()，中文变成方块。
        font = self._load_font(14)
        
        # 计算文字位置
        bbox = draw.textbbox((0, 0), filename, font=font)
        text_width = bbox[2] - bbox[0]
        text_x = (width - text_width) // 2
        text_y = height - 30
        
        # 绘制文字背景
        draw.rectangle(
            [text_x - 5, text_y - 5, text_x + text_width + 5, text_y + 20],
            fill=(0, 0, 0, 150)
        )
        
        # 绘制文字
        draw.text((text_x, text_y), filename, fill=(255, 255, 255), font=font)
        
        # 转换为 QPixmap
        img_byte_array = io.BytesIO()
        image.save(img_byte_array, format='PNG')
        img_byte_array.seek(0)
        
        pixmap = QPixmap()
        if pixmap.loadFromData(img_byte_array.read()):
            if isinstance(preview_widget, QLabel):
                preview_widget.setPixmap(pixmap)
                preview_widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            elif isinstance(preview_widget, QGraphicsView):
                scene = preview_widget.scene()
                if scene:
                    scene.clear()
                    scene.addPixmap(pixmap)
    
    def show_large_preview(self, filename: str, file_path: str) -> None:
        """
        显示大图/视频预览（单例模式，防止重复打开）
        ✅ 不再限制文件格式，未知格式调用系统应用
        ✅ 打开全屏预览时自动暂停粗预览，节省性能
        
        参数:
            filename: 文件名
            file_path: 文件完整路径
        """
        # ✅ 关键优化：打开全屏预览前先暂停粗预览，避免两个播放器同时播放
        self._pause_rough_preview()
        
        # ✅ 如果已有预览窗口，先关闭
        self.close_large_preview()
        
        if not os.path.exists(file_path):
            QMessageBox.critical(
                self.parent,
                "错误",
                f"文件不存在: {file_path}"
            )
            return
        
        try:
            from PIL import Image
            import io
            
            file_ext = os.path.splitext(file_path)[1].lower()
            
            # ✅ 扩展的视频格式列表
            supported_video_formats = [
                '.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
                '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.m2ts', '.mts',
                '.ts', '.vob', '.rmvb', '.rm'
            ]
            
            # ✅ 视频文件：使用 Qt 多媒体播放器内嵌播放
            if file_ext in supported_video_formats:
                self._show_video_preview(filename, file_path)
                return
            
            # ✅ 尝试作为图片加载
            try:
                # ✅ 性能优化：先缩放到目标尺寸，再转 QPixmap
                # 避免高像素图片（如50MP）全分辨率转PNG导致卡顿
                max_width, max_height = self._screen_preview_size(0.9)
                # ✅ P1：用 with 关闭句柄；超大图先 draft() 降采样再解码
                with closing(Image.open(file_path)) as image:
                    self._apply_decode_draft(image, (max_width, max_height))
                    image.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
                    
                    img_byte_array = io.BytesIO()
                    image.save(img_byte_array, format='PNG')
                    img_byte_array.seek(0)
                    pixmap_data = img_byte_array.read()
                
                pixmap = QPixmap()
                if not pixmap.loadFromData(pixmap_data):
                    raise Exception("无法加载图片数据")
            except Exception as e:
                # PIL 加载失败，调用系统查看器
                logger.warning(f"PIL 加载图片失败，调用系统查看器: {file_path}, 错误: {e}")
                self._open_with_system_app(file_path)
                return
            
            # 创建预览对话框
            self._large_preview_dialog = QDialog(self.parent)
            preview_dialog = self._large_preview_dialog
            preview_dialog.setWindowTitle(f"{filename} - 点击图片任意位置关闭")
            preview_dialog.setModal(False)
            
            # 设置窗口标志
            preview_dialog.setWindowFlags(
                Qt.WindowType.Window | 
                Qt.WindowType.WindowStaysOnTopHint
            )
            
            # ✅ 图片已缩放到目标尺寸，直接使用
            preview_dialog.setFixedSize(pixmap.width(), pixmap.height())
            
            # 主布局
            main_layout = QVBoxLayout(preview_dialog)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)
            
            # 图片显示（已预缩放到屏幕尺寸，无需再scaled）
            image_label = QLabel()
            image_label.setPixmap(pixmap)
            image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            image_label.setStyleSheet("background-color: black;")
            image_label.setCursor(Qt.CursorShape.PointingHandCursor)
            main_layout.addWidget(image_label)
            
            # 点击图片关闭
            def close_on_click(event):
                preview_dialog.close()
            
            image_label.mousePressEvent = close_on_click
            
            # ✅ 重写关闭事件，确保彻底清理（图片预览也需要）
            original_close_event = preview_dialog.closeEvent
            def custom_close_event(event):
                logger.info(f"全屏图片预览窗口关闭: {filename}")
                # ✅ 明确销毁全屏内容（虽然图片没有播放器，但保持一致性）
                self._destroy_fullscreen_content()
                # 调用原始关闭事件
                original_close_event(event)
            
            preview_dialog.closeEvent = custom_close_event
            
            # 显示对话框
            preview_dialog.show()
            
        except Exception as e:
            logger.error(f"显示大图预览失败: {e}")
            QMessageBox.critical(
                self.parent,
                "错误",
                f"显示大图预览失败: {str(e)}"
            )
    
    def close_large_preview(self) -> None:
        """
        关闭大图/视频预览（完全停止并清理）
        ✅ 只销毁全屏内容，不主动恢复粗预览
        ✅ 粗预览是主功能，应该由用户操作或自然状态决定
        """
        if self._large_preview_dialog is not None:
            try:
                # ✅ 明确销毁全屏播放器内容
                self._destroy_fullscreen_content()
                
                # ✅ 关闭并销毁对话框
                self._large_preview_dialog.close()
                self._large_preview_dialog.deleteLater()
            except Exception:
                pass
            finally:
                self._large_preview_dialog = None
                # ✅ 不再调用 _resume_rough_preview()
                # 粗预览保持暂停状态，用户切换文件时会自然处理
    
    def _destroy_fullscreen_content(self) -> None:
        """
        明确销毁全屏预览的所有内容
        ✅ 确保播放器、音频输出、视频部件都被彻底清理
        ✅ 关键：先断开信号，避免异步回调导致重播
        """
        try:
            logger.info("开始销毁全屏预览内容...")
            
            # ✅ 1. 停止并销毁全屏播放器
            if self._fullscreen_media_player:
                logger.debug(f"停止全屏播放器，状态: {self._fullscreen_media_player.playbackState()}")
                # ✅ 统一释放：断开信号 → stop() → setSource(QUrl()) → 断开输出 → deleteLater()
                self._teardown_player(self._fullscreen_media_player, "全屏播放器")
                logger.info("✅ 全屏播放器已销毁")
            self._fullscreen_media_player = None
            
            # ✅ 2. 销毁音频输出
            if self._fullscreen_audio_output:
                self._fullscreen_audio_output.setMuted(True)  # ✅ 先静音
                self._fullscreen_audio_output.deleteLater()
                logger.info("✅ 全屏音频输出已销毁")
            self._fullscreen_audio_output = None
            
            # ✅ 3. 清除引用
            logger.info("✅ 全屏预览内容已全部销毁")
            
        except Exception as e:
            logger.error(f"销毁全屏内容失败: {e}")
    
    def _show_video_preview(self, filename: str, file_path: str) -> None:
        """
        显示视频预览（内嵌播放器，支持音频）
        
        参数:
            filename: 文件名
            file_path: 文件路径
        """
        # ✅ P2：Qt Multimedia 缺失时优雅降级，不把异常抛给上层
        if not _MULTIMEDIA_AVAILABLE:
            self._handle_video_backend_missing(file_path, None, _MULTIMEDIA_ERROR)
            return
        
        try:
            # ✅ 检查 Qt 多媒体后端（枚举失败不影响播放，只记日志）
            audio_devices = []
            try:
                from PySide6.QtMultimedia import QMediaDevices
                audio_devices = QMediaDevices.audioOutputs()
                if not audio_devices:
                    logger.warning("未检测到音频输出设备")
            except Exception as dev_error:
                logger.warning(f"枚举音频输出设备失败（不影响播放）: {dev_error}")
            
            # 创建预览对话框
            self._large_preview_dialog = QDialog(self.parent)
            preview_dialog = self._large_preview_dialog
            preview_dialog.setWindowTitle(f"{filename} - 点击视频任意位置关闭")
            preview_dialog.setModal(False)
            
            # 设置窗口标志
            preview_dialog.setWindowFlags(
                Qt.WindowType.Window | 
                Qt.WindowType.WindowStaysOnTopHint
            )
            
            # ✅ 计算合适的大小（80% 屏幕）
            max_width, max_height = self._screen_preview_size(0.8)
            preview_dialog.resize(max_width, max_height)
            
            # 主布局
            main_layout = QVBoxLayout(preview_dialog)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)
            
            # ✅ 创建视频部件
            video_widget = QVideoWidget()
            video_widget.setStyleSheet("background-color: black;")
            main_layout.addWidget(video_widget)
            
            # ✅ 创建独立的全屏媒体播放器（不与粗预览共用）；创建失败按"缺少视频组件"降级
            try:
                self._fullscreen_media_player = QMediaPlayer()
                self._fullscreen_audio_output = QAudioOutput()  # ✅ 全屏预览的独立音频输出
                self._fullscreen_audio_output.setVolume(1.0)  # ✅ 确保音量最大
                
                # ✅ 设置默认音频设备
                if audio_devices:
                    audio_output_device = audio_devices[0]
                    logger.info(f"全屏预览使用音频设备: {audio_output_device.description()}")
                
                self._fullscreen_media_player.setAudioOutput(self._fullscreen_audio_output)
                self._fullscreen_media_player.setVideoOutput(video_widget)
                
                # 设置视频源
                self._fullscreen_media_player.setSource(QUrl.fromLocalFile(file_path))
            except Exception as player_error:
                logger.error(f"创建全屏播放器/设置视频源失败: {player_error}")
                self._destroy_fullscreen_content()
                self.close_large_preview()
                self._handle_video_backend_missing(file_path, None, str(player_error))
                return
            
            # ✅ 如果粗预览正在播放同一视频，继承播放位置
            rough_position = self._rough_preview_state.get('player_position', 0)
            rough_is_playing = self._rough_preview_state.get('is_video_playing', False)
            rough_file = self._rough_preview_state.get('current_file', '')
            
            if rough_file == file_path and rough_is_playing and rough_position > 0:
                logger.info(f"继承粗预览播放位置: {rough_position}ms")
                self._fullscreen_media_player.mediaStatusChanged.connect(
                    lambda status, pos=rough_position: self._on_fullscreen_media_loaded_with_position(status, filename, pos)
                )
            else:
                # ✅ 连接信号：当媒体加载完成后自动播放
                self._fullscreen_media_player.mediaStatusChanged.connect(
                    lambda status: self._on_fullscreen_media_loaded(status, filename)
                )
            
            # ✅ 连接错误信号
            self._fullscreen_media_player.errorOccurred.connect(
                lambda error, error_string: self._on_fullscreen_video_error(error, error_string, file_path)
            )
            
            # ✅ 重写关闭事件，确保彻底清理
            original_close_event = preview_dialog.closeEvent
            def custom_close_event(event):
                logger.info(f"全屏预览窗口关闭: {filename}")
                # ✅ 明确销毁全屏播放器内容
                self._destroy_fullscreen_content()
                # 调用原始关闭事件
                original_close_event(event)
            
            preview_dialog.closeEvent = custom_close_event
            
            # ✅ 点击视频任意位置关闭（和图片预览一致）
            def close_on_click(event):
                logger.info(f"用户点击视频区域，关闭全屏预览: {filename}")
                preview_dialog.close()
            
            preview_dialog.mousePressEvent = close_on_click
            video_widget.mousePressEvent = close_on_click
            
            # 显示对话框
            preview_dialog.show()
            
        except Exception as e:
            # ✅ P2：任何异常都降级成"缺少视频组件"提示，点击可用系统播放器打开
            logger.error(f"显示视频预览失败: {e}")
            self._destroy_fullscreen_content()
            self.close_large_preview()
            self._handle_video_backend_missing(file_path, None, str(e))
    
    def _on_fullscreen_media_loaded(self, status, filename: str):
        """全屏媒体加载完成回调（从头播放）"""
        from PySide6.QtMultimedia import QMediaPlayer
        
        if status == QMediaPlayer.MediaStatus.LoadedMedia:
            logger.info(f"全屏媒体加载完成，开始播放: {filename}")
            
            # ✅ 验证音频轨道
            audio_tracks = self._fullscreen_media_player.audioTracks()
            if audio_tracks:
                logger.info(f"检测到 {len(audio_tracks)} 个音频轨道")
            else:
                logger.warning("视频文件没有音频轨道")
            
            # ✅ 播放
            self._fullscreen_media_player.play()
    
    def _on_fullscreen_media_loaded_with_position(self, status, filename: str, position: int):
        """全屏媒体加载完成回调（继承播放位置）"""
        from PySide6.QtMultimedia import QMediaPlayer
        
        if status == QMediaPlayer.MediaStatus.LoadedMedia:
            logger.info(f"全屏媒体加载完成，继承位置 {position}ms 后播放: {filename}")
            
            # ✅ 设置播放位置
            self._fullscreen_media_player.setPosition(position)
            
            # ✅ 验证音频轨道
            audio_tracks = self._fullscreen_media_player.audioTracks()
            if audio_tracks:
                logger.info(f"检测到 {len(audio_tracks)} 个音频轨道")
            else:
                logger.warning("视频文件没有音频轨道")
            
            # ✅ 播放
            self._fullscreen_media_player.play()
    
    def _on_fullscreen_video_error(self, error, error_string: str, file_path: str):
        """全屏视频播放错误回调"""
        from PySide6.QtMultimedia import QMediaPlayer
        
        logger.error(f"全屏视频播放错误 [{error}]: {error_string}")
        
        # 如果是致命错误，提示用户
        if error == QMediaPlayer.Error.FatalError:
            QMessageBox.critical(
                self.parent,
                "播放错误",
                f"无法播放视频:\n{error_string}\n\n文件: {file_path}\n\n将使用系统播放器打开"
            )
            self._open_with_system_app(file_path)
    
    
    def _verify_audio_playing(self):
        """验证音频是否正在播放"""
        # ✅ 缺少 Qt Multimedia 时 QMediaPlayer 为 None，直接跳过
        if not _MULTIMEDIA_AVAILABLE or not self._media_player:
            return
        state = self._media_player.playbackState()
        logger.info(f"播放状态验证: {state}")
        
        # 如果处于暂停状态，尝试恢复
        if state == QMediaPlayer.PlaybackState.PausedState:
            logger.warning("视频处于暂停状态，尝试恢复播放")
            self._media_player.play()
        
        # 检查音量
        audio_output = self._media_player.audioOutput()
        if audio_output:
            volume = audio_output.volume()
            logger.info(f"当前音量: {volume}")
            if volume < 0.5:
                logger.warning("音量过低，调整为1.0")
                audio_output.setVolume(1.0)
    
    
    def _handle_video_backend_missing(self, file_path: str, preview_widget=None, reason: str = "") -> None:
        """
        视频后端不可用时的优雅降级（P2）
        
        ✅ 有预览控件：把提示写进控件，点击即可用系统播放器打开
        ✅ 没有预览控件（全屏预览）：弹一个非模态提示窗口，点击同样用系统播放器打开
        ✅ 全程不抛异常、不调用 QMessageBox.exec() 之类阻塞循环
        
        参数:
            file_path: 视频文件路径
            preview_widget: 粗预览控件（全屏预览路径传 None）
            reason: 失败原因（只记日志）
        """
        logger.warning(f"视频后端不可用，降级为系统播放器: {file_path}（原因: {reason or '未知'}）")
        self._notify_user("当前系统缺少视频播放组件，可点击用系统播放器打开")
        
        if preview_widget is None:
            # ✅ 全屏预览路径：没有可写的预览控件，给一个非模态提示窗口
            self._show_video_hint_dialog(file_path)
            return
        
        # ✅ 粗预览路径：优先写到图片页（视频页没有后端时无法渲染）
        target = preview_widget
        try:
            if self._stacked_widget is not None:
                self._stacked_widget.setCurrentIndex(0)
            if self._image_label is not None:
                target = self._image_label
            self._set_widget_text(
                target,
                f"{_VIDEO_BACKEND_MISSING_TEXT}\n{os.path.basename(file_path)}",
            )
            target.setCursor(Qt.CursorShape.PointingHandCursor)
            
            def open_in_system(event):
                self._open_with_system_app(file_path)
            
            target.mousePressEvent = open_in_system
        except Exception as e:
            logger.debug(f"写入视频降级提示失败: {e}")
    
    def _show_video_hint_dialog(self, file_path: str) -> None:
        """
        全屏预览路径的"缺少视频组件"提示窗口（非模态，点击用系统播放器打开）
        """
        try:
            self.close_large_preview()
            
            dialog = QDialog(self.parent)
            self._large_preview_dialog = dialog
            dialog.setWindowTitle(f"{os.path.basename(file_path)} - 缺少视频播放组件")
            dialog.setModal(False)
            dialog.setWindowFlags(
                Qt.WindowType.Window | 
                Qt.WindowType.WindowStaysOnTopHint
            )
            dialog.resize(520, 200)
            
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(16, 16, 16, 16)
            
            label = QLabel(f"{_VIDEO_BACKEND_MISSING_TEXT}\n\n{file_path}")
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet("background-color: #2b2b2b; color: white; padding: 12px;")
            label.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addWidget(label)
            
            def open_in_system(event):
                logger.info(f"用户点击降级提示，改用系统播放器: {file_path}")
                self._open_with_system_app(file_path)
                self.close_large_preview()
            
            label.mousePressEvent = open_in_system
            
            dialog.show()
        except Exception as e:
            logger.error(f"显示视频降级提示失败: {e}")
    
    def _open_with_system_app(self, file_path: str) -> bool:
        """
        使用系统应用打开文件（跨平台，非阻塞）
        ✅ 防止重复打开（防抖机制）
        ✅ 统一走 platform_utils.open_path：不再用 subprocess.call 阻塞 GUI 线程
        
        返回:
            是否成功交给系统应用打开
        """
        from PySide6.QtCore import QTimer
        
        # ✅ 防抖：如果正在打开或刚刚打开过同一个文件，则忽略
        if self._system_app_opening:
            logger.debug(f"系统应用正在打开中，忽略重复请求: {file_path}")
            return False
        
        if self._last_opened_file == file_path:
            logger.debug(f"文件刚刚已打开，忽略重复请求: {file_path}")
            return False
        
        try:
            # ✅ 设置标志
            self._system_app_opening = True
            self._last_opened_file = file_path
            
            logger.info(f"使用系统应用打开: {file_path}")
            
            ok, error = platform_utils.open_path(file_path)
            if not ok:
                # ✅ 打开失败：给出可读提示（不弹模态框，避免阻塞）
                logger.warning(f"无法用系统应用打开 {file_path}: {error}")
                self._notify_user(f"无法打开文件：{error or file_path}")
                self._system_app_opening = False
                self._last_opened_file = None
                return False
            
            # ✅ 2秒后重置标志（给系统应用启动时间）
            QTimer.singleShot(2000, self._reset_system_app_flag)
            return True
            
        except Exception as e:
            # ✅ 出错时立即重置标志
            self._system_app_opening = False
            self._last_opened_file = None
            logger.error(f"调用系统应用打开失败: {e}")
            self._notify_user(f"无法打开文件：{e}")
            return False
    
    def _reset_system_app_flag(self) -> None:
        """重置系统应用打开标志（允许下次打开）"""
        self._system_app_opening = False
        logger.debug("系统应用打开标志已重置")
    
    def _pause_rough_preview(self) -> None:
        """
        暂停粗预览（打开全屏预览前调用）
        ✅ 停止视频播放，保存位置
        """
        # ✅ 缺少 Qt Multimedia 时没有播放器可暂停
        if not _MULTIMEDIA_AVAILABLE:
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer
            
            # ✅ 检查当前粗预览的播放器是否在播放
            if self._media_player:
                # 保存播放位置
                if self._media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                    self._rough_preview_state['player_position'] = self._media_player.position()
                    self._rough_preview_state['is_video_playing'] = True
                    logger.debug(f"保存粗预览播放位置: {self._rough_preview_state['player_position']}ms")
                
                # ✅ 停止粗预览播放器
                self._media_player.stop()
                logger.debug(f"已暂停粗预览视频: {self._rough_preview_state.get('current_file')}")
            
            # ✅ 兼容旧代码：清理_preview_players（已废弃）
            if self._preview_players:
                for item in self._preview_players:
                    try:
                        if len(item) == 4:
                            player, video_widget, _, audio_output = item
                            player.stop()
                        else:
                            player, video_widget, _ = item
                            player.stop()
                    except:
                        pass
                self._preview_players.clear()
        except Exception as e:
            logger.debug(f"暂停粗预览失败: {e}")
    
    def _resume_rough_preview(self) -> None:
        """
        恢复粗预览（关闭全屏预览后调用）
        ✅ 不自动播放，只恢复到暂停前的状态
        """
        # ✅ 缺少 Qt Multimedia 时无法重建播放器，直接跳过
        if not _MULTIMEDIA_AVAILABLE:
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PySide6.QtCore import QUrl
            
            current_file = self._rough_preview_state.get('current_file')
            was_playing = self._rough_preview_state.get('is_video_playing', False)
            saved_position = self._rough_preview_state.get('player_position', 0)
            
            if not current_file or not os.path.exists(current_file):
                return
            
            # ✅ 只有当之前确实在播放视频时才恢复显示（但不自动播放）
            if was_playing and self._stacked_widget:
                logger.info(f"恢复粗预览显示: {current_file}, 位置: {saved_position}ms")
                
                # ✅ 确保堆叠窗口部件已创建
                stacked_widget, image_label, video_widget = self._ensure_stacked_widget(self._stacked_widget)
                if not stacked_widget:
                    return
                
                # ✅ 切换到视频页
                stacked_widget.setCurrentIndex(1)
                self._video_widget = video_widget
                
                # ✅ 清理旧播放器（统一释放：停止、卸载媒体源并删除）
                self._release_media_player()
                
                # ✅ 创建新播放器（但不播放）
                self._media_player = QMediaPlayer()
                self._media_audio_output = QAudioOutput()
                self._media_audio_output.setVolume(1.0)
                
                self._media_player.setAudioOutput(self._media_audio_output)
                self._media_player.setVideoOutput(video_widget)
                self._media_player.setSource(QUrl.fromLocalFile(current_file))
                
                # ✅ 恢复到保存的位置
                if saved_position > 0:
                    # 等待媒体加载完成后设置位置
                    def set_position_after_load(status):
                        from PySide6.QtMultimedia import QMediaPlayer as QMP
                        if status == QMP.MediaStatus.LoadedMedia:
                            self._media_player.setPosition(saved_position)
                            logger.info(f"已恢复播放位置: {saved_position}ms")
                    
                    self._media_player.mediaStatusChanged.connect(set_position_after_load)
                
                # ✅ 关键：不自动播放！让用户自己决定
                # self._media_player.play()  # ❌ 不要这行
                
                # ✅ 保存当前播放文件
                self._current_playing_file = current_file
                
                logger.debug(f"已恢复粗预览视频显示（未播放）: {current_file}")
            elif self._stacked_widget and self._image_label:
                # ✅ 如果是图片，重新显示
                file_ext = os.path.splitext(current_file)[1].lower()
                video_formats = [
                    '.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
                    '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.m2ts', '.mts',
                    '.ts', '.vob', '.rmvb', '.rm'
                ]
                
                if file_ext not in video_formats:
                    # 重新显示图片
                    self._display_image_file(current_file, self._stacked_widget)
                    logger.debug(f"已恢复粗预览图片: {current_file}")
        except Exception as e:
            logger.debug(f"恢复粗预览失败: {e}")
    
    def _toggle_medium_preview(self, file_path: str) -> None:
        """
        切换中等预览窗口（点击粗预览时触发）
        ✅ 如果中等窗口已打开则关闭，否则打开
        
        参数:
            file_path: 文件路径
        """
        if self._medium_preview_dialog is not None:
            # ✅ 中等窗口已打开，关闭它
            self._close_medium_preview()
        else:
            # ✅ 打开中等窗口
            self._open_medium_preview(file_path)
    
    def _open_medium_preview(self, file_path: str) -> None:
        """
        打开中等预览窗口（和全屏一样大）
        
        参数:
            file_path: 文件路径
        """
        # ✅ P2：Qt Multimedia 缺失时优雅降级，不把异常抛给上层
        if not _MULTIMEDIA_AVAILABLE:
            self._handle_video_backend_missing(file_path, None, _MULTIMEDIA_ERROR)
            return
        
        try:
            # 创建中等预览对话框
            self._medium_preview_dialog = QDialog(self.parent)
            medium_dialog = self._medium_preview_dialog
            filename = os.path.basename(file_path)
            medium_dialog.setWindowTitle(f"{filename} - 点击关闭")
            medium_dialog.setModal(False)
            
            # 设置窗口标志
            medium_dialog.setWindowFlags(
                Qt.WindowType.Window | 
                Qt.WindowType.WindowStaysOnTopHint
            )
            
            # ✅ 计算合适的大小（80% 屏幕，和全屏一样）
            max_width, max_height = self._screen_preview_size(0.8)
            medium_dialog.resize(max_width, max_height)
            
            # 主布局
            main_layout = QVBoxLayout(medium_dialog)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)
            
            # ✅ 创建视频部件
            medium_video_widget = QVideoWidget()
            medium_video_widget.setStyleSheet("background-color: black;")
            main_layout.addWidget(medium_video_widget)
            
            # ✅ 点击窗口任意位置关闭
            def close_on_click(event):
                self._close_medium_preview()
            
            medium_dialog.mousePressEvent = close_on_click
            medium_video_widget.mousePressEvent = close_on_click
            
            # ✅ 复用现有播放器或创建新的
            if self._media_player and self._current_playing_file == file_path:
                # ✅ 复用播放器，无缝切换输出目标
                logger.info(f"中等预览复用播放器: {file_path}")
                
                # ✅ 直接切换视频输出，不调用 setPosition()（避免卡顿）
                # Qt 会自动保持当前播放位置和状态
                self._media_player.setVideoOutput(medium_video_widget)
                
                logger.info(f"已切换到中等预览，播放位置: {self._media_player.position()}ms")
                # ✅ 不需要 setPosition()，也不需要 play()，播放器会自然继续
            else:
                # 创建新播放器
                logger.info(f"中等预览创建新播放器: {file_path}")
                
                # 清理旧播放器（统一释放：停止、卸载媒体源并删除）
                self._release_media_player()
                
                # 创建播放器
                self._media_player = QMediaPlayer()
                self._media_audio_output = QAudioOutput()
                self._media_audio_output.setVolume(1.0)
                
                self._media_player.setAudioOutput(self._media_audio_output)
                self._media_player.setVideoOutput(medium_video_widget)
                self._media_player.setSource(QUrl.fromLocalFile(file_path))
                
                # 自动播放
                self._media_player.play()
            
            self._current_playing_file = file_path
            
            # 显示对话框
            medium_dialog.show()
            logger.info(f"已打开中等预览: {file_path}")
            
        except Exception as e:
            logger.error(f"打开中等预览失败: {e}")
            # ✅ 降级：提示"缺少视频组件"，点击可用系统播放器打开
            self._release_media_player()
            self._handle_video_backend_missing(file_path, None, str(e))
    
    def _close_medium_preview(self) -> None:
        """关闭中等预览窗口，切换回粗预览"""
        if self._medium_preview_dialog is not None:
            try:
                # ✅ 无缝切换回粗预览，不调用 setPosition()（避免卡顿）
                if self._media_player and self._video_widget:
                    logger.info(f"中等预览关闭，切换回粗预览，位置: {self._media_player.position()}ms")
                    
                    # ✅ 直接切换视频输出，Qt 会自动保持播放状态
                    self._media_player.setVideoOutput(self._video_widget)
                    
                    logger.info("已切换回粗预览，播放器自然继续")
                    # ✅ 不需要 setPosition()，也不需要 play()
                
                # ✅ 关闭并销毁中等窗口
                self._medium_preview_dialog.close()
                self._medium_preview_dialog.deleteLater()
                self._medium_preview_dialog = None
                
                logger.info("已关闭中等预览，切换回粗预览")
            except Exception as e:
                logger.debug(f"关闭中等预览失败: {e}")
                # ✅ 即使出错也要确保引用被清理
                self._medium_preview_dialog = None
