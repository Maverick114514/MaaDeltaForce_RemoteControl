from __future__ import annotations

import gc
import re
import unicodedata
from pathlib import Path
from typing import Any, Sequence

from agent.local_game import TextHit


def _normalize_label(text: Any) -> str:
    cleaned = unicodedata.normalize("NFKC", str(text or ""))
    cleaned = re.sub(r"[\s\u200b-\u200f\u202a-\u202e\u2060\ufeff]+", "", cleaned)
    return cleaned


def _box_bounds(box: Any) -> tuple[int, int, int, int] | None:
    if box is None:
        return None
    if hasattr(box, "x") and hasattr(box, "y") and hasattr(box, "w") and hasattr(box, "h"):
        return int(box.x), int(box.y), int(box.w), int(box.h)
    if isinstance(box, (list, tuple)):
        if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            return int(box[0]), int(box[1]), int(box[2]), int(box[3])
        if box and all(isinstance(point, (list, tuple)) and len(point) >= 2 for point in box):
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            return int(min(xs)), int(min(ys)), int(round(max(xs) - min(xs))), int(round(max(ys) - min(ys)))
        if len(box) >= 8 and all(isinstance(v, (int, float)) for v in box[:8]):
            xs = [float(box[0]), float(box[2]), float(box[4]), float(box[6])]
            ys = [float(box[1]), float(box[3]), float(box[5]), float(box[7])]
            return int(min(xs)), int(min(ys)), int(round(max(xs) - min(xs))), int(round(max(ys) - min(ys)))
    return None


def hits_from_ocr(
    results: Sequence[Any],
    labels: Sequence[str],
    image_size: tuple[int, int],
) -> list[TextHit]:
    """只保留规范化文本与某个标签完全相等的 OCR 结果。"""
    normalized_labels = {_normalize_label(label) for label in labels if _normalize_label(label)}
    if not normalized_labels:
        return []
    image_width, image_height = int(image_size[0]), int(image_size[1])
    if image_width <= 0 or image_height <= 0:
        return []
    hits: list[TextHit] = []
    for result in results or []:
        text = _normalize_label(getattr(result, "text", ""))
        if not text or text not in normalized_labels:
            continue
        bounds = _box_bounds(getattr(result, "box", None))
        if bounds is None:
            continue
        x, y, width, height = bounds
        if width <= 0 or height <= 0:
            continue
        try:
            score = float(getattr(result, "score", 0.0) or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        hits.append(
            TextHit(
                text=text,
                x=x,
                y=y,
                width=width,
                height=height,
                image_width=image_width,
                image_height=image_height,
                score=score,
            )
        )
    return hits


def hits_containing_from_ocr(
    results: Sequence[Any],
    keywords: Sequence[str],
    image_size: tuple[int, int],
) -> list[TextHit]:
    """保留规范化文本中包含任一关键词的 OCR 结果，用于识别登录失效等提示。"""
    normalized_keywords = [
        _normalize_label(keyword) for keyword in keywords if _normalize_label(keyword)
    ]
    if not normalized_keywords:
        return []
    image_width, image_height = int(image_size[0]), int(image_size[1])
    if image_width <= 0 or image_height <= 0:
        return []
    hits: list[TextHit] = []
    for result in results or []:
        text = _normalize_label(getattr(result, "text", ""))
        if not text or not any(keyword in text for keyword in normalized_keywords):
            continue
        bounds = _box_bounds(getattr(result, "box", None))
        if bounds is None:
            continue
        x, y, width, height = bounds
        if width <= 0 or height <= 0:
            continue
        try:
            score = float(getattr(result, "score", 0.0) or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        hits.append(
            TextHit(
                text=text,
                x=x,
                y=y,
                width=width,
                height=height,
                image_width=image_width,
                image_height=image_height,
                score=score,
            )
        )
    return hits


class MaaTextLocator:
    """使用主程序同一 resource bundle 的独立 Maa Tasker 做窗口 OCR。"""

    def __init__(self, bundle_root: Path) -> None:
        self._bundle_root = Path(bundle_root)
        self._tasker: Any = None
        self._controller: Any = None
        self._resource: Any = None
        self._hwnd: int | None = None

    def close(self) -> None:
        """释放 MAA 控制器占用的 DXGI 复制资源，便于窗口变化后重建。"""
        self._tasker = None
        self._controller = None
        self._resource = None
        self._hwnd = None
        gc.collect()

    def _init_for_window(self, hwnd: int) -> None:
        self.close()
        from maa.controller import MaaWin32ScreencapMethodEnum, Win32Controller
        from maa.resource import Resource
        from maa.tasker import Tasker

        resource = Resource()
        bundle_job = resource.post_bundle(str(self._bundle_root)).wait()
        if not bundle_job.succeeded:
            raise RuntimeError(f"加载 resource 失败: {self._bundle_root}")

        controller = Win32Controller(
            int(hwnd),
            screencap_method=MaaWin32ScreencapMethodEnum.DXGI_DesktopDup_Window,
        )
        controller.post_connection().wait()
        tasker = Tasker()
        if not tasker.bind(resource, controller):
            raise RuntimeError("绑定 OCR Tasker 失败")
        self._resource = resource
        self._controller = controller
        self._tasker = tasker
        self._hwnd = int(hwnd)

    def locate(self, hwnd: int, labels: Sequence[str]) -> list[TextHit]:
        if not labels:
            return []
        return self._locate(
            hwnd, lambda results, size: hits_from_ocr(results, labels, size)
        )

    def locate_containing(self, hwnd: int, keywords: Sequence[str]) -> list[TextHit]:
        if not keywords:
            return []
        return self._locate(
            hwnd,
            lambda results, size: hits_containing_from_ocr(results, keywords, size),
        )

    def _locate(self, hwnd: int, matcher: Any) -> list[TextHit]:
        if not self._bundle_root.exists():
            return []
        try:
            if self._tasker is None or self._hwnd != int(hwnd):
                self._init_for_window(int(hwnd))
            from maa.pipeline import JOCR, JRecognitionType

            screenshot_job = self._controller.post_screencap()
            screenshot_job.wait()
            image = screenshot_job.get()
            if image is None:
                print("[LocalGame] OCR 截图失败：窗口截图返回空", flush=True)
                return []
            height, width = int(image.shape[0]), int(image.shape[1])
            job = self._tasker.post_recognition(
                JRecognitionType.OCR,
                JOCR(roi=(0, 0, 0, 0), expected=[]),
                image,
            )
            job.wait()
            detail = job.get()
            if detail is None:
                print("[LocalGame] OCR 识别没有返回详情", flush=True)
                return []
            results: list[Any] = []
            for node in getattr(detail, "nodes", []) or []:
                recognition = getattr(node, "recognition", None)
                if recognition is not None:
                    results.extend(getattr(recognition, "all_results", []) or [])
            return matcher(results, (width, height))
        except Exception as exc:  # Maa 失败只影响启动器弹窗识别，不能拖垮任务
            print(f"[LocalGame] 启动器 OCR 识别失败: {exc}", flush=True)
            return []
