"""OCR 服务模块：基于 rapidocr-onnxruntime 实现轻量纯 CPU 推理的前置 OCR 处理。

支持单例模式、线程安全、图片字节/PyMuPDF Pixmap 文本提取与置信度计算。
"""
import logging
import threading
from typing import Any, List, Optional, Tuple, Union

logger = logging.getLogger("rag_qa")


class OCRService:
    """OCR 识别服务单例类。"""

    _instance: Optional["OCRService"] = None
    _init_lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._init_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    @classmethod
    def get_instance(cls) -> "OCRService":
        """获取 OCRService 单例实例。"""
        if cls._instance is None:
            return cls()
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        with self._init_lock:
            if getattr(self, "_initialized", False):
                return
            self._call_lock = threading.Lock()
            self._engine = None
            self._available = False
            self._init_engine()
            self._initialized = True

    def _init_engine(self):
        """初始化 RapidOCR 引擎（纯 Python / ONNX 运行时，支持轻量 CPU 推理）。"""
        try:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
            self._available = True
            logger.info("RapidOCR 引擎初始化成功")
        except Exception as exc:
            self._engine = None
            self._available = False
            logger.warning("RapidOCR 引擎不可用，将回退纯文本提取: %s", exc)

    def is_available(self) -> bool:
        """检测 OCR 引擎是否就绪。"""
        return self._available and self._engine is not None

    def extract_text_from_image(
        self, image_input: Union[bytes, bytearray, str, Any]
    ) -> Tuple[str, float]:
        """从图片字节、文件路径或图像对象提取文本与平均置信度。

        :param image_input: 图片字节 (bytes)、文件路径 (str) 或 NumPy ndarray / PIL Image
        :return: (合并文本, 平均置信度)，若识别为空或引擎不可用则返回 ("", 0.0)
        """
        if not self.is_available():
            return "", 0.0

        if image_input is None:
            return "", 0.0

        # 如果传入 PIL Image，转为 PNG 字节流
        if hasattr(image_input, "save") and not isinstance(image_input, (bytes, bytearray)):
            try:
                import io

                buf = io.BytesIO()
                image_input.save(buf, format="PNG")
                image_input = buf.getvalue()
            except Exception as exc:
                logger.error("PIL Image 转字节流失败: %s", exc)
                return "", 0.0

        try:
            with self._call_lock:
                ocr_res, _ = self._engine(image_input)
        except Exception as exc:
            logger.error("OCR 识别异常: %s", exc, exc_info=True)
            return "", 0.0

        if not ocr_res:
            return "", 0.0

        lines: List[str] = []
        confidences: List[float] = []

        for item in ocr_res:
            # item 格式为 [dt_box, text, score]
            if not item or len(item) < 2:
                continue
            text = str(item[1]).strip()
            if text:
                lines.append(text)
            if len(item) >= 3 and item[2] is not None:
                try:
                    confidences.append(float(item[2]))
                except (ValueError, TypeError):
                    pass

        merged_text = "\n".join(lines).strip()
        avg_conf = (
            round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        )
        return merged_text, avg_conf

    def extract_text_from_pixmap(self, pixmap: Any) -> Tuple[str, float]:
        """从 PyMuPDF pixmap (fitz.Pixmap) 提取文本与平均置信度。

        :param pixmap: PyMuPDF 的 Pixmap 实例
        :return: (合并文本, 平均置信度)
        """
        if not self.is_available() or pixmap is None:
            return "", 0.0

        try:
            png_bytes = pixmap.tobytes("png")
            return self.extract_text_from_image(png_bytes)
        except Exception as exc:
            logger.error("PyMuPDF Pixmap 转换或 OCR 识别失败: %s", exc, exc_info=True)
            return "", 0.0
